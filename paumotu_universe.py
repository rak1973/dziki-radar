"""Lokalny katalog notowań PAUMOTU. Instrukcja: PAUMOTU-UNIVERSE.md."""

import csv
import json
import os
import re
import sys
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from fmp_client import FMPConfigurationError, FMPConnectionError, FMPError, FMPHTTPError, _request
from generate_sector_rotation import _ArgumentParser, _has_git_metadata
from paumotu_probe import EXCHANGES, _number, _stored_key, _text


DIRECTORIES = ('nasdaqlisted.txt', 'otherlisted.txt')
DIRECTORY_HOST = 'www.nasdaqtrader.com'
EXCHANGE_CODES = {'N': 'NYSE', 'A': 'AMEX'}
LIMIT = 10_000
FIRST_RUN_LIMIT = 30
OUTPUT = 'paumotu_universe.json'
ET = ZoneInfo('America/New_York')
CAP_BOUNDS_USD = (0, 50_000_000, 300_000_000, 2_000_000_000, 10_000_000_000)
_UNKNOWN = 'unknown'
_CLASS = re.compile(r'\bclass\s+([A-Z][A-Z0-9-]*)\b', re.IGNORECASE)
_SERIES = re.compile(r'\bser(?:ies|\.)?\s+([A-Z][A-Z0-9-]*)\b', re.IGNORECASE)
_NON_EQUITY = re.compile(
    r'\b(?:warrants?|rights?|units?|notes?|bonds?|debentures?|debt securities|'
    r'(?:american|global)?\s*deposit[ao]ry (?:sh\.?|shares?|receipts?)|ADSs?|ADRs?|'
    r'exchange.traded notes?|ETNs?|closed.end funds?|exchange.traded funds?)\b', re.IGNORECASE
)
_EQUITY = re.compile(
    r'\b(?:common|ordinary|preferred|preference|voting|non.voting|subordinate voting)'
    r'\s+(?:stock|shares?)\b|\bshares? of beneficial interest\b|\bpfd\b', re.IGNORECASE
)
_LEGAL_SUFFIX = re.compile(r'\b(?:incorporated|inc|corp(?:oration)?|plc|limited|ltd|llc)\b\.?', re.I)
_ISSUER_ENDING = re.compile(
    r'\b(?:inc|incorporated|corp|corporation|company|co|plc|limited|ltd|holdings|'
    r'ag|se|n\.v|s\.a|b\.v)\.?$', re.IGNORECASE
)


class UniverseError(RuntimeError):
    """Przewidywalny błąd. Komunikaty zawierają wyłącznie nasze etykiety."""


@dataclass(frozen=True)
class Listing:
    exchange: str
    symbol: str
    aliases: frozenset
    name: str
    share_type: str


@dataclass
class Budget:
    limit: int
    attempts: int = 0

    def call(self, operation, *args):
        if self.attempts >= self.limit:
            raise UniverseError('Wyczerpano wspólny budżet prób HTTP.')
        self.attempts += 1
        return operation(*args)


def _symbol(value):
    if not isinstance(value, str):
        return ''
    value = value.strip().upper()
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9.\-/$+=^ ]{0,19}', value, re.ASCII):
        return ''
    # Zachowaj granicę klasy: ABC.A == ABC-A, ale ABC.A != ABCA.
    return re.sub(r'[./ -]+', '.', value)


def _type(name, etf):
    if etf:
        return 'excluded'
    # Sufiks po separatorze NASDAQ opisuje instrument, także dla jednostek
    # i warrantów, których opis wymienia akcje bazowe.
    parts = name.split(' - ', 1)
    suffix = _LEGAL_SUFFIX.search(name)
    description = parts[1] if len(parts) == 2 else name[suffix.end():] if suffix else name
    if _NON_EQUITY.search(description):
        return 'excluded'
    if _EQUITY.search(description):
        return 'preferred' if re.search(r'\b(?:preferred|preference|pfd)\b', description, re.I) else 'equity'
    if _ISSUER_ENDING.search(name) and not _NON_EQUITY.search(name):
        return 'equity'
    return 'unknown'


def _parse_directory(filename, payload, now):
    nasdaq = filename == DIRECTORIES[0]
    symbol_field = 'Symbol' if nasdaq else 'ACT Symbol'
    symbol_fields = (symbol_field,) if nasdaq else (symbol_field, 'CQS Symbol', 'NASDAQ Symbol')
    required = {'Security Name', 'Test Issue', 'ETF', *symbol_fields}
    required.add('Market Category' if nasdaq else 'Exchange')
    if not isinstance(payload, str):
        raise UniverseError('Nie można odczytać publicznego katalogu Nasdaq Trader.')
    lines = payload.splitlines()
    footer = re.fullmatch(r'File Creation Time:\s*(\d{10}:\d{2})\|*', lines[-1].strip()) if lines else None
    if not footer:
        raise UniverseError('Brak znacznika końca katalogu Nasdaq Trader.')
    try:
        timestamp = datetime.strptime(footer[1], '%m%d%Y%H:%M').replace(tzinfo=ET)
    except ValueError:
        raise UniverseError('Nieprawidłowa data katalogu Nasdaq Trader.') from None
    age = now.astimezone(timezone.utc) - timestamp.astimezone(timezone.utc)
    if not -timedelta(minutes=5) <= age <= timedelta(days=4):
        raise UniverseError('Katalog Nasdaq Trader jest nieaktualny lub ma datę w przyszłości.')

    table = csv.DictReader(lines[:-1], delimiter='|', quoting=csv.QUOTE_NONE)
    if not required.issubset(table.fieldnames or ()) or len(set(table.fieldnames)) != len(table.fieldnames):
        raise UniverseError('Niezgodny schemat katalogu Nasdaq Trader.')
    listings = []
    for row in table:
        if None in row or any(row[field] is None for field in required):
            raise UniverseError('Niekompletny wiersz katalogu Nasdaq Trader.')
        exchange = 'NASDAQ' if nasdaq else EXCHANGE_CODES.get(row.get('Exchange'))
        if exchange is None:
            continue
        if row['Test Issue'] not in ('Y', 'N') or row['ETF'] not in ('Y', 'N'):
            raise UniverseError('Katalog Nasdaq Trader zawiera nieznaną flagę instrumentu.')
        if row['Test Issue'] == 'Y':
            continue
        name = row['Security Name'].strip()
        symbol = row[symbol_field].strip()
        key = _symbol(symbol)
        if not name or not key:
            raise UniverseError('Katalog Nasdaq Trader zawiera pustą nazwę lub ticker.')
        aliases = set(filter(None, (_symbol(row[field]) for field in symbol_fields)))
        if '$' in key:
            # FMP może kodować akcje uprzywilejowane jako BASE-PX.
            base, series = key.split('$', 1)
            aliases.add(f'{base}.P{series}')
        share_type = _type(name, row['ETF'] == 'Y' or row.get('NextShares') == 'Y')
        listings.append(Listing(exchange, symbol, frozenset(aliases), name, share_type))
    return timestamp, listings


def _download_directory(filename):
    try:
        with closing(HTTPSConnection(DIRECTORY_HOST, timeout=15)) as conn:
            conn.set_debuglevel(0)
            conn.request('GET', '/dynamic/SymDir/' + filename, headers={'Cache-Control': 'no-cache'})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise UniverseError('Nasdaq Trader nie zwrócił katalogu HTTP 200.')
                body = response.read(4_000_001)
        if len(body) > 4_000_000:
            raise UniverseError('Katalog Nasdaq Trader przekracza limit rozmiaru.')
        return body.decode('utf-8-sig')
    except (OSError, UnicodeError, HTTPException):
        raise UniverseError('Nie udało się bezpiecznie pobrać katalogu Nasdaq Trader.') from None


def _catalog_reference(budget, now, read_directory, reference_dir):
    listings = {exchange: {} for exchange in EXCHANGES}
    timestamps = {}
    for filename in DIRECTORIES:
        if reference_dir is None:
            payload = budget.call(read_directory, filename)
        else:
            with (reference_dir / filename).open('rb') as handle:
                body = handle.read(4_000_001)
            if len(body) > 4_000_000:
                raise UniverseError('Katalog Nasdaq Trader przekracza limit rozmiaru.')
            payload = body.decode('utf-8-sig')
        timestamp, items = _parse_directory(filename, payload, now)
        timestamps[filename] = timestamp.isoformat()
        for item in items:
            key = _symbol(item.symbol)
            exchange_list = listings[item.exchange]
            if key in exchange_list:
                raise UniverseError('Powtórzony ticker pierwotny w katalogu Nasdaq Trader.')
            exchange_list[key] = item
    if any(not exchange_list for exchange_list in listings.values()):
        raise UniverseError('Katalog Nasdaq Trader pomija giełdę objętą aktualizacją.')
    if len({date[:10] for date in timestamps.values()}) != 1:
        raise UniverseError('Pliki Nasdaq Trader pochodzą z różnych dni.')
    return listings, timestamps


def _fetch_exchange(budget, request, exchange):
    params = {'exchange': exchange, 'isActivelyTrading': 'true', 'limit': LIMIT}
    result = budget.call(request, 'company-screener', params, 15)
    retryable = isinstance(result, FMPConnectionError) and result.retryable
    retryable = retryable or (
        isinstance(result, FMPHTTPError) and result.status_code in (500, 502, 503, 504)
        and (result.retry_after is None or 0 <= result.retry_after <= 2)
    )
    if retryable and budget.attempts < budget.limit:
        time.sleep(getattr(result, 'retry_after', None) or 1)
        result = budget.call(request, 'company-screener', params, 15)
    return result


def _market_cap(value):
    return value if _number(value) and value >= 0 else None


def _optional_text(value):
    return value.strip() if _text(value) else None


def _classification(text, expression):
    match = expression.search(text)
    return match[1].upper() if match else None


def _company(row, item):
    return {
        'ticker': row['symbol'].strip().upper(),
        'listing_symbol': item.symbol,
        'security_name': item.name,
        'company_name': _optional_text(row.get('companyName')),
        'exchange': item.exchange,
        'market_cap_usd': _market_cap(row.get('marketCap')),
        'sector': _optional_text(row.get('sector')),
        'industry': _optional_text(row.get('industry')),
        'country': _optional_text(row.get('country')),
        'share_type': item.share_type,
        'share_class': _classification(item.name, _CLASS),
        'share_series': _classification(item.name, _SERIES),
    }


def _reconcile(exchange, reference, payload):
    """Nie uznawaj liczby rekordów ani odpowiedzi HTTP 200 za dowód pokrycia."""
    index = {}
    for key, listing in reference.items():
        for alias in listing.aliases:
            index.setdefault(alias, set()).add(key)
    counts = Counter({
        'matched': 0, 'excluded': 0, 'missing': 0, 'unknown_type': 0,
        'duplicates': 0, 'conflicts': 0, 'unmatched': 0, 'invalid': 0,
    })
    companies = {}
    accounted = set()
    for row in payload:
        key = _symbol(row.get('symbol')) if isinstance(row, dict) else ''
        if not key:
            counts['invalid'] += 1
            continue
        market_code = row.get('exchangeShortName') or row.get('exchange')
        if not isinstance(market_code, str) or market_code.strip().upper() not in EXCHANGES[exchange]:
            counts['invalid'] += 1
            continue
        matches = index.get(key, set())
        if len(matches) > 1:
            counts['conflicts'] += 1
            continue
        excluded = row.get('isEtf') is True or row.get('isFund') is True
        if not matches:
            counts['excluded' if excluded else 'unmatched'] += 1
            continue
        [identifier] = matches
        item = reference[identifier]
        if excluded or item.share_type == 'excluded':
            if identifier in companies:
                counts['conflicts'] += 1
            accounted.add(identifier)
            counts['excluded'] += 1
            continue
        if item.share_type == 'unknown':
            continue
        if (row.get('isEtf') is not False or row.get('isFund') is not False
                or row.get('isActivelyTrading') is not True):
            counts['invalid'] += 1
            continue
        company = _company(row, item)
        if identifier in accounted:
            previous = companies.get(identifier)
            same = previous is not None and (previous | {'ticker': company['ticker']}) == company
            counts['duplicates' if same else 'conflicts'] += 1
            continue
        companies[identifier] = company
        accounted.add(identifier)

    for identifier, item in reference.items():
        if identifier in accounted or item.share_type == 'excluded':
            continue
        counts['unknown_type' if item.share_type == 'unknown' else 'missing'] += 1
    counts['matched'] = len(companies)
    blocked = ('missing', 'unknown_type', 'conflicts', 'unmatched', 'invalid')
    complete = bool(companies) and len(payload) < LIMIT and not any(counts[key] for key in blocked)
    return companies.values(), {
        'status': 'complete' if complete else 'incomplete', 'returned': len(payload),
        'record_limit': LIMIT, 'limit_reached': len(payload) >= LIMIT, **counts,
    }


def _statistics(companies):
    bins = [{'from_usd': low, 'to_usd_exclusive': high, 'count': 0}
            for low, high in zip(CAP_BOUNDS_USD, (*CAP_BOUNDS_USD[1:], None))]
    missing_cap = 0
    for company in companies:
        value = company['market_cap_usd']
        if value is None:
            missing_cap += 1
            continue
        bucket = next(item for item in reversed(bins) if value >= item['from_usd'])
        bucket['count'] += 1
    return {
        'listing_count': len(companies),
        'by_exchange': dict(sorted(Counter(row['exchange'] for row in companies).items())),
        'by_sector': dict(sorted(Counter(row['sector'] or _UNKNOWN for row in companies).items())),
        'by_industry': dict(sorted(Counter(row['industry'] or _UNKNOWN for row in companies).items())),
        'market_cap_usd': bins, 'missing_market_cap': missing_cap,
        'missing_fields': {field: sum(row[field] is None for row in companies)
                           for field in ('company_name', 'market_cap_usd', 'sector', 'industry', 'country')},
    }


def _collect(budget, now, request, read_directory, reference_dir=None):
    references, timestamps = _catalog_reference(budget, now, read_directory, reference_dir)
    companies = []
    exchanges = {}
    stopped = False
    for exchange, reference in references.items():
        if stopped or budget.attempts == budget.limit:
            exchanges[exchange] = {'status': 'skipped'}
            continue
        payload = _fetch_exchange(budget, request, exchange)
        if isinstance(payload, FMPHTTPError):
            exchanges[exchange] = {'status': 'http_error', 'http_status': payload.status_code}
            stopped = payload.status_code in (401, 429)
        elif isinstance(payload, FMPError):
            exchanges[exchange] = {'status': 'client_error'}
            stopped = isinstance(payload, FMPConfigurationError)
        elif not isinstance(payload, list):
            exchanges[exchange] = {'status': 'invalid_response'}
        else:
            rows, summary = _reconcile(exchange, reference, payload)
            companies.extend(rows)
            exchanges[exchange] = summary
    companies.sort(key=lambda row: (row['exchange'], row['ticker']))
    complete = all(item['status'] == 'complete' for item in exchanges.values())
    stats = _statistics(companies)
    report = {
        'coverage_complete': complete, 'metadata_complete': complete and not any(stats['missing_fields'].values()),
        'exchanges': exchanges, 'listing_count': len(companies), 'missing_fields': stats['missing_fields'],
    }
    snapshot = {
        'schema_version': 1, 'generated_at': now.astimezone(timezone.utc).isoformat(),
        'source': 'FMP Stable company-screener', 'reference_source': 'Nasdaq Trader Symbol Directory',
        'reference_creation_et': timestamps, **report, 'statistics': stats, 'companies': companies,
    }
    return report, snapshot


def _private_path():
    directory = Path(os.environ['LOCALAPPDATA']) / 'DzikiRadar' / 'dane'
    resolved = directory.resolve(strict=True)
    file = resolved / OUTPUT
    if (resolved != directory.absolute() or not resolved.is_dir() or file.is_symlink()
            or any(_has_git_metadata(parent) for parent in (resolved, *resolved.parents))):
        raise UniverseError('Katalog danych musi być lokalny, poza repozytorium i bez dowiązań.')
    return file


def _save(path, snapshot):
    if not snapshot['coverage_complete']:
        return False
    temp = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            json.dump(snapshot, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return True


def main(argv=None):
    parser = _ArgumentParser(description='Utwórz prywatny katalog spółek PAUMOTU.')
    parser.add_argument('--live', action='store_true', help='Jawnie uruchom zapytania z laptopa.')
    parser.add_argument('--max-attempts', type=int, default=FIRST_RUN_LIMIT)
    parser.add_argument('--reference-dir', type=Path, help='Katalog ręcznie pobranych plików Nasdaq Trader.')
    args = parser.parse_args(argv)
    if not 1 <= args.max_attempts <= FIRST_RUN_LIMIT:
        parser.error('Budżet musi wynosić od 1 do 30 prób.')
    if (not args.live or os.name != 'nt' or not sys.stdin.isatty()
            or os.environ.get('CI') or os.environ.get('GITHUB_ACTIONS')):
        print('Wymagany jest tryb --live w interaktywnym terminalu Windows. Nie wykonano zapytań.')
        return 2

    from radar_local import _update_lock

    budget = Budget(args.max_attempts)
    report = {}
    written = False
    try:
        path = _private_path()
        with _update_lock(path.parent / 'paumotu_universe.lock'):
            try:
                os.environ['FMP_API_KEY'] = _stored_key()
            except (OSError, ValueError, RuntimeError, KeyError):
                raise UniverseError('Nie można odczytać istniejącego klucza DPAPI dla tego konta.') from None
            try:
                report, snapshot = _collect(
                    budget, datetime.now(timezone.utc), _request, _download_directory, args.reference_dir
                )
            finally:
                os.environ.pop('FMP_API_KEY', None)
            written = _save(path, snapshot)
    except UniverseError as error:
        report['error'] = str(error)
    except (OSError, UnicodeError, ValueError, RuntimeError, KeyError):
        report['error'] = 'Nie można zakończyć aktualizacji. Dotychczasowy plik został zachowany.'
    print(json.dumps({**report, 'attempts': budget.attempts, 'attempt_limit': budget.limit,
                      'catalogue_written': written}, ensure_ascii=False, allow_nan=False))
    return 0 if written else 1


if __name__ == '__main__':
    raise SystemExit(main())
