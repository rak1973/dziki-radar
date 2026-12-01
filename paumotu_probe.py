"""Lokalny, jednorazowy test FMP Stable dla PAUMOTU.

Na laptopie z zainstalowanym Radarem uruchom z terminala polecenie
opisane w PAUMOTU-FMP-STARTER.md. Raport zawiera statusy i liczniki.
"""

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from fmp_client import FMPConfigurationError, FMPError, FMPHTTPError, _request


MAX_REQUESTS = 15
TIMEOUT = 10
EXCHANGES = {
    'NASDAQ': {'NASDAQ'},
    'NYSE': {'NYSE'},
    'AMEX': {'AMEX', 'NYSE AMERICAN', 'NYSEAMERICAN', 'XASE'},
}
SYMBOLS = ('AAPL', 'KO', 'UEC')
SCREEN = {'isEtf': 'false', 'isFund': 'false', 'isActivelyTrading': 'true', 'limit': 5}
FILTERS = {'sector': 'Technology', 'industry': 'Consumer Electronics', 'marketCapMoreThan': 1_000_000_000}
INCOME_FIELDS = ('revenue', 'grossProfit', 'operatingIncome', 'netIncome',
                 'weightedAverageShsOut', 'weightedAverageShsOutDil')


@dataclass(frozen=True)
class Probe:
    name: str
    endpoint: str
    params: dict
    fields: tuple = ()
    minimum: int = 1


def _statement(name, endpoint, symbol, period, limit, fields, minimum):
    return Probe(name, endpoint, {'symbol': symbol, 'period': period, 'limit': limit}, fields, minimum)


PROBES = (
    Probe('exchange_codes', 'available-exchanges', {}, minimum=3),
    Probe('symbols_list', 'stock-list', {}, minimum=3),
    *(Probe(f'screener_{exchange.lower()}', 'company-screener', {**SCREEN, 'exchange': exchange},
             ('marketCap',)) for exchange in EXCHANGES),
    Probe('screener_filters', 'company-screener', {**SCREEN, **FILTERS, 'exchange': 'NASDAQ'}, ('marketCap',)),
    Probe('batch_market_cap', 'market-capitalization-batch', {'symbols': ','.join(SYMBOLS)}, ('marketCap',), 3),
    _statement('income_annual', 'income-statement', 'AAPL', 'annual', 2, INCOME_FIELDS, 2),
    _statement('income_quarter', 'income-statement', 'AAPL', 'quarter', 5, INCOME_FIELDS, 5),
    _statement('growth_annual', 'income-statement-growth', 'AAPL', 'annual', 2, ('growthRevenue',), 2),
    _statement('growth_quarter', 'income-statement-growth', 'AAPL', 'quarter', 2, ('growthRevenue',), 2),
    _statement('balance_quarter_amex', 'balance-sheet-statement', 'UEC', 'quarter', 1,
               ('totalDebt', 'cashAndCashEquivalents', 'totalAssets'), 1),
    _statement('ratios_annual_nyse', 'ratios', 'KO', 'annual', 1,
               ('grossProfitMargin', 'operatingProfitMargin', 'netProfitMargin', 'debtToEquityRatio'), 1),
    Probe('share_float', 'shares-float', {'symbol': 'AAPL'}, ('outstandingShares', 'floatShares')),
    Probe('splits', 'splits', {'symbol': 'NVDA'}, ('numerator', 'denominator')),
)


def _number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _date(value):
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _in_exchange(row, exchange):
    return any(
        _text(value) and value.strip().upper() in EXCHANGES[exchange]
        for value in (row.get('exchangeShortName'), row.get('exchange'))
    )


def _identity(probe, row):
    """Zwróć klucz rekordu używany wyłącznie do zliczania unikalnego pokrycia."""
    params = probe.params
    symbol = row.get('symbol')
    if probe.endpoint == 'available-exchanges':
        return next((code for code in EXCHANGES if _in_exchange(row, code)), None)
    if not _text(symbol):
        return None
    if probe.endpoint in ('stock-list', 'market-capitalization-batch'):
        return symbol if symbol in SYMBOLS else None
    if probe.endpoint == 'company-screener':
        if (not _in_exchange(row, params['exchange']) or not _text(row.get('sector'))
                or not _text(row.get('industry')) or row.get('isEtf') is not False
                or row.get('isFund') is not False or row.get('isActivelyTrading') is not True):
            return None
        if probe.name == 'screener_filters':
            if row['sector'] != FILTERS['sector'] or row['industry'] != FILTERS['industry']:
                return None
            if row['marketCap'] <= FILTERS['marketCapMoreThan']:
                return None
        return symbol
    if symbol != params.get('symbol'):
        return None
    if 'period' in params:
        expected = ('FY',) if params['period'] == 'annual' else ('Q1', 'Q2', 'Q3', 'Q4')
        if row.get('period') not in expected or not _text(row.get('reportedCurrency')):
            return None
    if 'period' in params or probe.endpoint == 'splits':
        value = row.get('date')
        return value if _date(value) else None
    return symbol


def _summary(probe, payload):
    if isinstance(payload, FMPHTTPError):
        return {'status': 'http_error', 'http_status': payload.status_code}
    if isinstance(payload, FMPError):
        return {'status': 'client_error', 'error_type': type(payload).__name__}
    if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
        return {'status': 'invalid_response'}

    accepted = set()
    present_fields = {field: 0 for field in probe.fields}
    for row in payload:
        available = [field for field in probe.fields if _number(row.get(field))]
        for field in available:
            present_fields[field] += 1
        if len(available) == len(probe.fields):
            identity = _identity(probe, row)
            if identity is not None:
                accepted.add(identity)
    enough = len(accepted) >= probe.minimum
    if probe.endpoint == 'company-screener':
        enough = enough and len(accepted) == len(payload) <= probe.params['limit']
    status = 'available' if enough else 'partial' if payload else 'empty'
    return {'status': status, 'row_count': len(payload), 'usable_count': len(accepted),
            'required_count': probe.minimum, 'numeric_field_counts': present_fields}


def _run_probe(request):
    """Pojedyncza próba na pozycję. Wstrzyknięcie transportu służy testom offline."""
    checks = []
    attempts = 0
    stopped = False
    for probe in PROBES:
        if stopped or attempts >= MAX_REQUESTS:
            result = {'status': 'skipped'}
        else:
            attempts += 1
            payload = request(probe.endpoint, dict(probe.params), TIMEOUT)
            result = _summary(probe, payload)
            stopped = isinstance(payload, FMPConfigurationError) or (
                isinstance(payload, FMPHTTPError) and payload.status_code in (401, 429)
            )
        checks.append({'check': probe.name, 'endpoint': probe.endpoint, 'parameters': probe.params, **result})
    return {'request_attempts': attempts, 'request_limit': MAX_REQUESTS, 'checks': checks}


def _stored_key():
    # Użycie istniejącego mechanizmu DPAPI, bez ścieżki zapisu lub zapasowego promptu.
    from radar_local import _dpapi

    path = Path(os.environ['LOCALAPPDATA']) / 'DzikiRadar' / 'fmp-key.dpapi'
    with path.open('rb') as handle:
        ciphertext = handle.read(65537)
    if not 0 < len(ciphertext) <= 65536:
        raise ValueError
    key = _dpapi(ciphertext, decrypt=True).decode('utf-8').strip()
    if not key:
        raise ValueError
    return key


def main(argv=None):
    parser = argparse.ArgumentParser(description='Jednorazowy test dostępu do danych PAUMOTU.')
    parser.add_argument('--live', action='store_true', help='Świadomie uruchom do 15 zapytań FMP.')
    args = parser.parse_args(argv)
    if not args.live:
        print('Brak --live. Nie wykonano zapytań.')
        return 2
    if os.name != 'nt' or not sys.stdin.isatty() or os.environ.get('GITHUB_ACTIONS') or os.environ.get('CI'):
        print('Tryb rzeczywisty wymaga interaktywnego terminala na lokalnym Windows. Nie wykonano zapytań.')
        return 2

    try:
        os.environ['FMP_API_KEY'] = _stored_key()
    except (OSError, ValueError, RuntimeError, KeyError):
        print('Nie można odczytać zapisanego klucza DPAPI dla tego konta. Nie wykonano zapytań.')
        return 2
    try:
        report = _run_probe(_request)
    finally:
        os.environ.pop('FMP_API_KEY', None)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if all(check['status'] == 'available' for check in report['checks']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
