"""Kontrolowana weryfikacja próbki rozbieżności PAUMOTU przez FMP Stable."""

import json
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from fmp_client import FMPConfigurationError, FMPError, FMPHTTPError, _iso_date, _request
from generate_sector_rotation import _ArgumentParser
from paumotu_probe import _number, _stored_key
from paumotu_resolution import ABSENT, DIFFERENCE, OUTPUT as RESOLUTION
from paumotu_universe import Budget, EXCHANGES, UniverseError, _private_path, _save_json, _symbol


OUTPUT = 'paumotu_universe_verification.json'
MAX_ATTEMPTS = 30
ENDPOINTS = ('profile', 'income-statement')
QUOTAS = (('brakujaca_akcja_zwykla', 2), ('akcja_z_flaga_funduszu', 2),
          ('brakujaca_akcja_uprzywilejowana', 1))
CAUSE_LABELS = {
    'roznica_pokrycia_screenera': 'Ślad różnicy pokrycia screenera i profilu',
    'flaga_funduszu_rozni_endpointy': 'Rozbieżna flaga funduszu w profilu i poprzednim screenerze',
    'flaga_funduszu_w_obu_odpowiedziach': 'Flaga funduszu w screenerze i profilu',
    'mozliwe_ograniczenie_dostepu': 'Odmowa dostępu; możliwe ograniczenie uprawnień',
    'rozbieznosc_symbolu': 'Rozbieżność symbolu',
    'rozbieznosc_gieldy': 'Rozbieżność giełdy',
    'profil_nieaktywnego_notowania': 'Profil wskazuje nieaktywne notowanie',
    'profil_z_flaga_etf_lub_adr': 'Profil wskazuje ETF lub ADR',
    'profil_z_flaga_funduszu': 'Profil wskazuje fundusz',
    'profil_bez_rozstrzygniecia': 'Profil dostępny, przyczyna nierozstrzygnięta',
    'brak_potwierdzenia_z_profilu': 'Brak użytecznego profilu',
    'pominieto': 'Weryfikacja pominięta',
}
PROFILE_MARKETS = {
    'NASDAQ': {'NASDAQ GLOBAL SELECT', 'NASDAQ GLOBAL MARKET', 'NASDAQ CAPITAL MARKET'},
    'NYSE': {'NEW YORK STOCK EXCHANGE'},
    'AMEX': {'NYSE MKT', 'AMERICAN STOCK EXCHANGE'},
}


@dataclass(frozen=True)
class Candidate:
    exchange: str
    ticker: str
    group: str
    previous_reason: str
    previous_type: str
    previous_symbol_hint: str | None


def _candidate(event):
    if not isinstance(event, dict):
        raise UniverseError('Prywatna analiza zawiera nieprawidłowe zdarzenie.')
    exchange = event.get('exchange')
    if exchange not in tuple(EXCHANGES):
        raise UniverseError('Nie rozpoznano giełdy w prywatnej analizie.')
    references = event.get('nasdaq_trader')
    observations = event.get('fmp')
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
               for rows in (references, observations)):
        raise UniverseError('Prywatna analiza zawiera nieprawidłowe źródła zdarzenia.')
    if len(references) != 1:
        return None

    reference = references[0]
    ticker = reference.get('ticker')
    if not _symbol(ticker):
        return None
    kind = event.get('typ')
    reason = event.get('reason')
    fund = (reason == DIFFERENCE and event.get('excluded_by') == 'fmp_flags'
            and reference.get('share_type') == 'equity'
            and any(row.get('is_fund') is True and row.get('is_etf') is False for row in observations))
    if reason == ABSENT and kind == 'akcja_zwykla':
        group = QUOTAS[0][0]
    elif fund:
        group = QUOTAS[1][0]
        # Dla konfliktu użyj symbolu zwróconego przez screener, jeżeli jest jednoznaczny.
        observed = {row['ticker'].strip().upper() for row in observations if _symbol(row.get('ticker'))}
        if len(observed) == 1:
            ticker = next(iter(observed))
    elif reason == ABSENT and kind == 'akcja_uprzywilejowana':
        group = QUOTAS[2][0]
    elif (reason in (ABSENT, DIFFERENCE, 'reference_ticker_without_usable_fmp')
            and reference.get('share_type') in ('equity', 'preferred', 'unknown')
            and event.get('status_analizy') == 'wymaga_weryfikacji'):
        group = 'rezerwowa'
    else:
        return None
    hint = event.get('slad_braku')
    return Candidate(exchange, ticker.strip().upper(), group, reason,
                     kind if isinstance(kind, str) else 'nieustalony',
                     hint if isinstance(hint, str) else None)


def select_sample(report):
    """Próba celowa, deterministyczna po giełdzie i tickerze, bez losowania."""
    if (not isinstance(report, dict) or type(report.get('schema_version')) is not int
            or report['schema_version'] != 1 or not isinstance(report.get('zdarzenia'), list)
            or not isinstance(report.get('data_raportu_zrodlowego'), str)):
        raise UniverseError('Prywatna analiza PAUMOTU ma nieobsługiwany format.')

    candidates = [candidate for event in report['zdarzenia'] if (candidate := _candidate(event))]
    candidates.sort(key=lambda item: (item.exchange, _symbol(item.ticker), item.ticker,
                                      item.previous_reason, item.previous_type, item.previous_symbol_hint or ''))
    selected = []
    used_symbols = set()

    def take(venue, group, limit):
        picked = 0
        for item in candidates:
            key = item.exchange, _symbol(item.ticker)
            if item.exchange != venue or item.group != group or key in used_symbols:
                continue
            used_symbols.add(key)
            selected.append(item)
            picked += 1
            if picked == limit:
                break

    for group, limit in QUOTAS:
        for venue in EXCHANGES:
            take(venue, group, limit)
    for venue in EXCHANGES:
        if not any(item.exchange == venue for item in selected):
            take(venue, 'rezerwowa', 1)
    return selected


def _payload_status(payload):
    if isinstance(payload, FMPHTTPError):
        return {'status': 'http_error', 'http_status': payload.status_code}
    if isinstance(payload, FMPError):
        return {'status': 'client_error'}
    if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
        return {'status': 'invalid_response'}
    return None if payload else {'status': 'empty'}


def _matching_row(payload, ticker):
    matches = [row for row in payload if _symbol(row.get('symbol')) == _symbol(ticker)]
    if not matches:
        return None, 'symbol_mismatch'
    if len(matches) != 1:
        return None, 'ambiguous_symbol'
    return matches[0], 'available'


def _exchange_match(row, expected):
    # Krótki kod jest zwykle w polu exchange. Nie mapuj dowolnego opisu
    # zawierającego NYSE na NYSE, bo może oznaczać NYSE American lub Arca.
    recognized = set()
    for field in ('exchangeShortName', 'exchange', 'exchangeFullName'):
        value = row.get(field)
        if isinstance(value, str):
            value = value.strip().upper()
            for code, aliases in EXCHANGES.items():
                if value in aliases or value in PROFILE_MARKETS[code]:
                    recognized.add(code)
    if len(recognized) == 1:
        return expected in recognized
    if len(recognized) > 1:
        return None
    code = row.get('exchangeShortName') or row.get('exchange')
    if isinstance(code, str) and code.strip():
        return False
    return None


def _flags(row):
    return {key: row.get(field) if type(row.get(field)) is bool else None
            for key, field in (('is_fund', 'isFund'), ('is_etf', 'isEtf'),
                               ('is_adr', 'isAdr'), ('is_active', 'isActivelyTrading'))}


def _profile(payload, candidate):
    status = _payload_status(payload)
    if status is not None:
        return status
    row, status = _matching_row(payload, candidate.ticker)
    if row is None:
        return {'status': status}
    flags = _flags(row)
    if flags['is_etf'] is True:
        kind = 'flaga_etf'
    elif flags['is_adr'] is True:
        kind = 'flaga_adr'
    elif flags['is_fund'] is True:
        kind = 'flaga_funduszu'
    elif all(flags[key] is False for key in ('is_etf', 'is_fund', 'is_adr')):
        kind = 'brak_flag_funduszu_etf_adr'
    else:
        kind = 'nieustalony'
    return {'status': status, 'exchange_match': _exchange_match(row, candidate.exchange),
            'instrument_signal': kind, **flags}


def _statement(payload, candidate):
    status = _payload_status(payload)
    if status is not None:
        return status
    row, status = _matching_row(payload, candidate.ticker)
    if row is None:
        return {'status': status}
    if row.get('period') not in ('Q1', 'Q2', 'Q3', 'Q4') or not _iso_date(row.get('date')):
        return {'status': 'invalid_quarter'}
    return {'status': 'available' if _number(row.get('revenue')) else 'missing_revenue'}


def _signals(candidate, profile, statement):
    # Sygnały są obserwacjami, np. 402/403 nie potwierdza konkretnego planu.
    signals = []
    if any(item.get('http_status') in (402, 403) for item in (profile, statement)):
        signals.append('mozliwe_ograniczenie_dostepu')
    if any(item['status'] in ('symbol_mismatch', 'ambiguous_symbol') for item in (profile, statement)):
        signals.append('rozbieznosc_symbolu')
    if profile['status'] == 'skipped':
        signals.append('pominieto')
        return signals
    if profile['status'] != 'available':
        return signals or ['brak_potwierdzenia_z_profilu']
    if profile['exchange_match'] is False:
        signals.append('rozbieznosc_gieldy')
    if profile['is_active'] is False:
        signals.append('profil_nieaktywnego_notowania')
    if profile['instrument_signal'] in ('flaga_etf', 'flaga_adr'):
        signals.append('profil_z_flaga_etf_lub_adr')
    if profile['exchange_match'] is True and candidate.group == QUOTAS[1][0]:
        if profile['is_fund'] is False:
            signals.append('flaga_funduszu_rozni_endpointy')
        elif profile['is_fund'] is True:
            signals.append('flaga_funduszu_w_obu_odpowiedziach')
    elif profile['is_fund'] is True:
        signals.append('profil_z_flaga_funduszu')
    elif (candidate.previous_reason == ABSENT and profile['exchange_match'] is True
          and profile['is_active'] is True and profile['instrument_signal'] == 'brak_flag_funduszu_etf_adr'):
        signals.append('roznica_pokrycia_screenera')
    return signals or ['profil_bez_rozstrzygniecia']


def _sample_summary(sample):
    return {
        venue: {group: sum(item.exchange == venue and item.group == group for item in sample)
                for group in (*[name for name, _ in QUOTAS], 'rezerwowa')}
        for venue in EXCHANGES
    }


def verify(sample, request):
    budget = Budget(MAX_ATTEMPTS)
    stopped = False
    results = []
    for candidate in sample:
        checks = {}
        for endpoint in ENDPOINTS:
            if stopped or budget.attempts >= budget.limit:
                checks[endpoint] = {'status': 'skipped'}
                continue
            params = {'symbol': candidate.ticker}
            if endpoint == 'income-statement':
                params.update(period='quarter', limit=1)
            raw = budget.call(request, endpoint, params, 10)
            checks[endpoint] = (_profile if endpoint == 'profile' else _statement)(raw, candidate)
            stopped = isinstance(raw, FMPConfigurationError) or (
                isinstance(raw, FMPHTTPError) and raw.status_code in (401, 429)
            )
        results.append({
            'ticker': candidate.ticker, 'exchange': candidate.exchange, 'group': candidate.group,
            'previous_reason': candidate.previous_reason, 'previous_type': candidate.previous_type,
            'previous_symbol_hint': candidate.previous_symbol_hint,
            'checks': checks, 'signals': _signals(candidate, checks['profile'], checks['income-statement']),
        })
    return {
        'request_attempts': budget.attempts, 'request_limit': budget.limit, 'stopped_early': stopped,
        'sample_by_exchange': _sample_summary(sample),
        'profile_status_counts': dict(Counter(item['checks']['profile']['status'] for item in results)),
        'http_error_counts': dict(Counter(
            check['http_status'] for item in results for check in item['checks'].values() if 'http_status' in check
        )),
        'income_statement_status_counts': dict(Counter(item['checks']['income-statement']['status'] for item in results)),
        'signal_counts': dict(Counter(signal for item in results for signal in item['signals'])),
        'results': results,
    }


def _show_sample(sample):
    print(f'Próba PAUMOTU: {len(sample)} instrumentów, do {min(MAX_ATTEMPTS, len(sample) * 2)} prób HTTP.')
    for venue, counts in _sample_summary(sample).items():
        print(f"{venue}: brakujące zwykłe {counts[QUOTAS[0][0]]}, spór o flagę funduszu {counts[QUOTAS[1][0]]}, "
              f"brakujące uprzywilejowane {counts[QUOTAS[2][0]]}, rezerwowe {counts['rezerwowa']}.")


def _show_result(result):
    print(f"Próby HTTP: {result['request_attempts']}/{result['request_limit']}. "
          f"Dostępne profile: {result['profile_status_counts'].get('available', 0)}, "
          f"kwartały z przychodem: {result['income_statement_status_counts'].get('available', 0)}.")
    for status, count in sorted(result['http_error_counts'].items()):
        print(f'HTTP {status}: {count}')
    if result['stopped_early']:
        print('Dalsze próby wstrzymano po błędzie autoryzacji lub ograniczeniu dostępu.')
    for signal, count in sorted(result['signal_counts'].items()):
        print(f'{CAUSE_LABELS[signal]}: {count}')
    print('Wyniki odnoszą się do próbki. Szczegóły zapisano lokalnie.')


def _live_allowed():
    return (os.name == 'nt' and sys.stdin.isatty() and not os.environ.get('CI')
            and not os.environ.get('GITHUB_ACTIONS'))


def main(argv=None):
    parser = _ArgumentParser(description='Zaplanuj lub lokalnie zweryfikuj próbkę PAUMOTU.')
    parser.add_argument('--live', action='store_true', help='Zaproponuj wykonanie rzeczywistych zapytań.')
    args = parser.parse_args(argv)
    if args.live and not _live_allowed():
        print('Zapytania wymagają interaktywnego terminala Windows poza CI. Nie wykonano zapytań.')
        return 2

    try:
        with _private_path(RESOLUTION).open('r', encoding='utf-8') as handle:
            report = json.load(handle)
        sample = select_sample(report)
        _show_sample(sample)
        if not args.live or not sample:
            print('Nie wykonano zapytań.')
            return 0
        output = _private_path(OUTPUT)
        if input('Aby uruchomić jednokrotny test FMP, wpisz TAK: ').strip().upper() != 'TAK':
            print('Nie wykonano zapytań.')
            return 2
        try:
            os.environ['FMP_API_KEY'] = _stored_key()
        except (OSError, ValueError, RuntimeError, KeyError):
            print('Nie można odczytać istniejącego zapisu DPAPI. Nie wykonano zapytań.')
            return 2
        try:
            result = verify(sample, _request)
        finally:
            os.environ.pop('FMP_API_KEY', None)
        _save_json(output, {'schema_version': 1, 'generated_at': datetime.now(timezone.utc).isoformat(),
                            'source_report_date': report['data_raportu_zrodlowego'], **result})
    except (OSError, ValueError, RuntimeError, KeyError, EOFError):
        print('Nie zapisano weryfikacji. Sprawdź obecność i format prywatnej analizy PAUMOTU.')
        return 1
    _show_result(result)
    return 1 if result['stopped_early'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
