"""Wznawialne, lokalne odzyskiwanie brakujących akcji zwykłych PAUMOTU."""

import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone

from fmp_client import FMPConfigurationError, FMPHTTPError, _request
from generate_sector_rotation import _ArgumentParser
from paumotu_probe import _stored_key
from paumotu_resolution import ABSENT, OUTPUT as RESOLUTION
from paumotu_universe import Budget, EXCHANGES, UniverseError, _private_path, _save_json, _symbol
from paumotu_verify import (
    Candidate, ENDPOINTS, MAX_ATTEMPTS, OUTPUT as VERIFICATION, QUOTAS,
    _live_allowed, _profile, _statement,
)


PROGRESS = 'paumotu_recovery_progress.json'
RECOVERED = 'paumotu_recovered_candidates.json'
PRIOR_MAX_AGE = timedelta(days=7)
PROFILE_FIELDS = ('exchange_match', 'is_fund', 'is_etf', 'is_adr', 'is_active')
STATUSES = {
    'odzyskany': 'Odzyskane',
    'nieaktywny': 'Nieaktywne',
    'niejednoznaczny': 'Niejednoznaczne',
    'niedostepny': 'Niedostępne w tej próbie',
    'oczekuje': 'Oczekujące na sprawdzenie',
}
CHECK_STATUSES = {
    'profile': {'available', 'empty', 'http_error', 'client_error', 'invalid_response',
                'symbol_mismatch', 'ambiguous_symbol'},
    'income-statement': {'available', 'empty', 'http_error', 'client_error', 'invalid_response',
                         'symbol_mismatch', 'ambiguous_symbol', 'invalid_quarter', 'missing_revenue'},
}


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _fresh(stamp, now):
    return stamp is not None and -timedelta(minutes=5) <= now - stamp <= PRIOR_MAX_AGE


def source_candidates(report):
    """Zwróć tożsamość prywatnego źródła i deterministyczną listę akcji zwykłych."""
    if (not isinstance(report, dict) or type(report.get('schema_version')) is not int
            or report['schema_version'] != 1 or not _timestamp(report.get('data_raportu_zrodlowego'))
            or not isinstance(report.get('zdarzenia'), list)):
        raise UniverseError('Prywatna analiza PAUMOTU ma nieobsługiwany format.')
    names = {}
    for event in report['zdarzenia']:
        if not isinstance(event, dict):
            raise UniverseError('Analiza zawiera nieprawidłowy wpis.')
        if event.get('reason') != ABSENT or event.get('typ') != 'akcja_zwykla':
            continue
        exchange = event.get('exchange')
        refs = event.get('nasdaq_trader')
        if exchange not in tuple(EXCHANGES) or not isinstance(refs, list) or len(refs) != 1:
            raise UniverseError('Kandydat nie ma jednoznacznego notowania referencyjnego.')
        ticker = refs[0].get('ticker') if isinstance(refs[0], dict) else None
        symbol = _symbol(ticker)
        if not symbol:
            raise UniverseError('Kandydat ma nieprawidłowy ticker referencyjny.')
        venue_key = f'{exchange}:{symbol}'
        names[venue_key] = min(names.get(venue_key, ticker), ticker).strip().upper()

    date = report['data_raportu_zrodlowego']
    candidates = {key: {'exchange': key.split(':', 1)[0], 'ticker': names[key]}
                  for key in sorted(names)}
    encoded = json.dumps([date, candidates], sort_keys=True).encode('utf-8')
    return {'date': date, 'fingerprint': hashlib.sha256(encoded).hexdigest()}, candidates


def _result(endpoint, value):
    """Wpuść do postępu wyłącznie stan endpointu i niezbędne flagi."""
    if not isinstance(value, dict) or value.get('status') not in tuple(CHECK_STATUSES[endpoint]):
        return None
    status = value['status']
    result = {'status': status}
    if status == 'http_error':
        code = value.get('http_status')
        if type(code) is not int or not 100 <= code <= 599:
            return None
        result['http_status'] = code
    if status == 'available' and endpoint == 'profile':
        if any(field not in value or (value[field] is not None and type(value[field]) is not bool)
               for field in PROFILE_FIELDS):
            return None
        result.update({field: value[field] for field in PROFILE_FIELDS})
    return result


def _receipt(endpoint, check, stamp, origin):
    return {'endpoint': endpoint, 'checked_at': stamp.isoformat(), 'origin': origin, 'result': check}


def prepare_progress(source, candidates, saved):
    if saved is not None and (
        not isinstance(saved, dict) or type(saved.get('schema_version')) is not int
        or saved['schema_version'] != 1 or not isinstance(saved.get('source'), dict)
        or not isinstance(saved.get('items'), dict)
    ):
        raise UniverseError('Istniejący plik postępu ma nieobsługiwany format.')

    initial = {key: {**candidate, 'checks': {}, 'recheck': []} for key, candidate in candidates.items()}
    progress = {'schema_version': 1, 'source': source, 'items': initial}
    if saved is None or saved['source'] != source:
        return progress
    if set(saved['items']) != set(initial):
        raise UniverseError('Plik postępu nie odpowiada liście kandydatów.')
    for key, entry in saved['items'].items():
        if (not isinstance(entry, dict) or any(entry.get(field) != initial[key][field]
                for field in ('ticker', 'exchange')) or not isinstance(entry.get('checks'), dict)
                or not isinstance(entry.get('recheck'), list)
                or any(endpoint not in ENDPOINTS for endpoint in entry['recheck'])):
            raise UniverseError('Plik postępu zawiera nieprawidłowy rekord.')
        checks = {}
        for endpoint, receipt in entry['checks'].items():
            if endpoint not in ENDPOINTS or not isinstance(receipt, dict):
                raise UniverseError('Plik postępu zawiera nieprawidłową próbę.')
            stamp = _timestamp(receipt.get('checked_at'))
            result = _result(endpoint, receipt.get('result'))
            origin = receipt.get('origin')
            if not stamp or result is None or origin not in ('etap_2_3', 'odzyskiwanie_fmp'):
                raise UniverseError('Plik postępu zawiera nieprawidłowy wynik próby.')
            checks[endpoint] = _receipt(endpoint, result, stamp, origin)
        initial[key].update(checks=checks, recheck=[endpoint for endpoint in ENDPOINTS if endpoint in entry['recheck']])
    return progress


def refresh_prior(progress, previous, now):
    """Zaimportuj świeże, jednoznaczne obserwacje etapu 2.3 bez nadpisywania nowszych."""
    for entry in progress['items'].values():
        for endpoint, receipt in entry['checks'].items():
            if receipt['origin'] == 'etap_2_3' and not _fresh(_timestamp(receipt['checked_at']), now):
                if endpoint not in entry['recheck']:
                    entry['recheck'].append(endpoint)

    if (not isinstance(previous, dict) or type(previous.get('schema_version')) is not int
            or previous['schema_version'] != 1 or previous.get('source_report_date') != progress['source']['date']
            or not isinstance(previous.get('results'), list)):
        return 0
    stamp = _timestamp(previous.get('generated_at'))
    if not _fresh(stamp, now) or stamp < _timestamp(progress['source']['date']):
        return 0

    rows = {}
    for row in previous['results']:
        if (not isinstance(row, dict) or row.get('group') != QUOTAS[0][0]
                or row.get('previous_reason') != ABSENT or row.get('previous_type') != 'akcja_zwykla'
                or row.get('exchange') not in tuple(EXCHANGES) or not isinstance(row.get('checks'), dict)):
            continue
        symbol = _symbol(row.get('ticker'))
        if symbol:
            key = f"{row['exchange']}:{symbol}"
            rows.setdefault(key, []).append(row)

    count = 0
    for key, entry in progress['items'].items():
        if len(rows.get(key, ())) != 1:
            continue
        for endpoint in ENDPOINTS:
            if endpoint in entry['checks'] or endpoint in entry['recheck']:
                continue
            check = _result(endpoint, rows[key][0]['checks'].get(endpoint))
            if check is None or check['status'] == 'client_error':
                continue
            if check['status'] == 'http_error' and check['http_status'] not in (402, 403, 404):
                continue
            entry['checks'][endpoint] = _receipt(endpoint, check, stamp, 'etap_2_3')
            count += 1
    return count


def _pending(entry):
    return [endpoint for endpoint in ENDPOINTS
            if endpoint not in entry['checks'] or endpoint in entry['recheck']]


def _usable_profile(check):
    return (check['status'] == 'available' and check['exchange_match'] is True
            and check['is_active'] is True
            and all(check[flag] is False for flag in ('is_fund', 'is_etf', 'is_adr')))


def classify(entry):
    if _pending(entry):
        return 'oczekuje'
    profile = entry['checks']['profile']['result']
    statement = entry['checks']['income-statement']['result']
    if (profile['status'] == 'available' and profile['exchange_match'] is True
            and profile['is_active'] is False):
        return 'nieaktywny'
    if any(check['status'] in ('symbol_mismatch', 'ambiguous_symbol') for check in (profile, statement)):
        return 'niejednoznaczny'
    if profile['status'] == 'available' and not _usable_profile(profile):
        return 'niejednoznaczny'
    if profile['status'] != 'available' or statement['status'] != 'available':
        return 'niedostepny'
    return 'odzyskany'


def queue_unresolved(progress):
    for entry in progress['items'].values():
        if classify(entry) not in ('niejednoznaczny', 'niedostepny'):
            continue
        receipt = entry['checks']
        if not _usable_profile(receipt['profile']['result']):
            entry['recheck'].append('profile')
        if receipt['income-statement']['result']['status'] != 'available':
            entry['recheck'].append('income-statement')


def run_batch(progress, budget, request, checkpoint, clock):
    """Zapisuj wynik każdego endpointu przed następną próbą."""
    entries = sorted(progress['items'].values(), key=lambda entry: (bool(entry['recheck']), entry['exchange'], entry['ticker']))
    for entry in entries:
        for endpoint in _pending(entry):
            if budget.attempts >= budget.limit:
                return None
            candidate = Candidate(entry['exchange'], entry['ticker'], QUOTAS[0][0], ABSENT, 'akcja_zwykla', None)
            params = {'symbol': candidate.ticker}
            if endpoint == 'income-statement':
                params.update(period='quarter', limit=1)
            raw = budget.call(request, endpoint, params, 10)
            if isinstance(raw, FMPConfigurationError) or (
                isinstance(raw, FMPHTTPError) and raw.status_code in (401, 429)
            ):
                # Zablokowany endpoint nadal oczekuje. Wznowienie może go sprawdzić ponownie.
                return raw.status_code if isinstance(raw, FMPHTTPError) else 'configuration_error'
            parsed = (_profile if endpoint == 'profile' else _statement)(raw, candidate)
            check = _result(endpoint, parsed)
            if check is None:
                raise UniverseError('Nie rozpoznano wyniku sprawdzenia.')
            entry['checks'][endpoint] = _receipt(endpoint, check, clock(), 'odzyskiwanie_fmp')
            if endpoint in entry['recheck']:
                entry['recheck'].remove(endpoint)
            checkpoint(progress)
    return None


def recovered_document(progress):
    candidates = []
    for entry in progress['items'].values():
        if classify(entry) != 'odzyskany':
            continue
        receipts = [entry['checks'][endpoint] for endpoint in ENDPOINTS]
        candidates.append({
            'ticker': entry['ticker'], 'exchange': entry['exchange'], 'instrument_type': 'akcja_zwykla',
            'verified_at': max(receipt['checked_at'] for receipt in receipts),
            'checks': receipts,
        })
    return {'schema_version': 1, 'source': progress['source'],
            'data_provider': 'FMP Stable', 'candidates': candidates}


def _show(progress, attempts, imported, limit):
    counts = Counter(classify(entry) for entry in progress['items'].values())
    print(f"Kandydaci: {len(progress['items'])}. Próby HTTP w tym uruchomieniu: {attempts}/{limit}. "
          f"Wykorzystane nowe wyniki endpointów etapu 2.3: {imported}.")
    for status, label in STATUSES.items():
        print(f'{label}: {counts[status]}')


def _read_optional(path):
    try:
        with path.open('r', encoding='utf-8') as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None


def _run(args, budget):
    from radar_local import _update_lock

    progress_path = _private_path(PROGRESS)
    recovered_path = _private_path(RECOVERED)
    with _update_lock(progress_path.parent / 'paumotu_recovery.lock'):
        source, candidates = source_candidates(_read_optional(_private_path(RESOLUTION)))
        progress = prepare_progress(source, candidates, _read_optional(progress_path))
        previous = _read_optional(_private_path(VERIFICATION))
        imported = refresh_prior(progress, previous, datetime.now(timezone.utc))

        def checkpoint(state):
            _save_json(progress_path, state)

        checkpoint(progress)
        stop = None
        unresolved = any(classify(entry) in ('niejednoznaczny', 'niedostepny')
                         for entry in progress['items'].values())
        has_pending = any(_pending(entry) for entry in progress['items'].values())
        if args.live and (has_pending or (args.retry_unresolved and unresolved)):
            if input('Aby uruchomić tę partię zapytań FMP, wpisz TAK: ').strip().upper() == 'TAK':
                try:
                    os.environ['FMP_API_KEY'] = _stored_key()
                except (OSError, ValueError, RuntimeError, KeyError):
                    raise UniverseError('Nie można odczytać istniejącego zapisu DPAPI.') from None
                try:
                    if args.retry_unresolved:
                        queue_unresolved(progress)
                        checkpoint(progress)
                    stop = run_batch(progress, budget, _request, checkpoint, lambda: datetime.now(timezone.utc))
                finally:
                    os.environ.pop('FMP_API_KEY', None)
            else:
                print('Nie potwierdzono partii. Nie wykonano zapytań.')
        _save_json(recovered_path, recovered_document(progress))
        _show(progress, budget.attempts, imported, budget.limit)
        if stop:
            print(f'Przerwano pobieranie ({stop}). Zapisane wyniki są dostępne przy wznowieniu.')
        return 1 if stop else 0


def main(argv=None):
    parser = _ArgumentParser(description='Wznawialne odzyskiwanie akcji zwykłych PAUMOTU.')
    parser.add_argument('--live', action='store_true', help='Zaproponuj wykonanie rzeczywistych zapytań.')
    parser.add_argument('--max-attempts', type=int, default=MAX_ATTEMPTS)
    parser.add_argument('--retry-unresolved', action='store_true')
    args = parser.parse_args(argv)
    if not 1 <= args.max_attempts <= MAX_ATTEMPTS:
        parser.error('Budżet musi wynosić od 1 do 30 prób.')
    if args.retry_unresolved and not args.live:
        parser.error('Ponowne sprawdzenie wymaga --live.')
    if args.live and not _live_allowed():
        print('Zapytania wymagają interaktywnego terminala Windows poza CI. Nie wykonano zapytań.')
        return 2

    budget = Budget(args.max_attempts)
    try:
        return _run(args, budget)
    except KeyboardInterrupt:
        print(f'Przerwano po {budget.attempts} próbach. Zapisany postęp zostanie wznowiony.')
        return 1
    except EOFError:
        print('Brak potwierdzenia. Nie wykonano zapytań w tej partii.')
        return 2
    except (OSError, ValueError, RuntimeError, KeyError):
        print('Nie ukończono analizy. Sprawdź prywatne raporty, zapis DPAPI i dostęp do katalogu danych.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
