"""Odświeżanie katalogu i ranking marży na żądanie z lokalnego Radaru."""

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from time import sleep

from fmp_client import FMPClient, FMPConfigurationError, FMPError, FMPHTTPError
from odkrywca_catalogue import EXCEPTIONS, _load_exceptions
from odkrywca_identity import _plan
from odkrywca_margin import rank_operating_margins
from odkrywca_screening import FIELDS, UNKNOWN, _criteria, _label, screen
from paumotu_integration import FIRST_RUN_LIMIT, WORKING, collect_working
from paumotu_probe import _stored_key
from paumotu_recovery import _read_optional
from paumotu_universe import UniverseError, _private_path


STATEMENT_PAUSE_SECONDS = 0.3


@contextmanager
def _fmp_key(key):
    previous = os.environ.get('FMP_API_KEY')
    os.environ['FMP_API_KEY'] = key
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('FMP_API_KEY', None)
        else:
            os.environ['FMP_API_KEY'] = previous


def rank_candidates(queue, client, limit):
    statements, unavailable = {}, {}
    attempted = 0
    stopped = False
    for candidate in queue:
        issuer = candidate['issuer_id']
        symbols = {hint['symbol'] for hint in candidate['fmp_symbol_hints']}
        if len(symbols) != 1:
            unavailable[issuer] = 'ambiguous_symbol' if symbols else 'missing_symbol'
        elif stopped or attempted >= limit:
            unavailable[issuer] = 'service_stopped' if stopped else 'request_limit'
        else:
            if attempted:
                sleep(STATEMENT_PAUSE_SECONDS)
            attempted += 1
            try:
                statements[issuer] = client.income_statement(next(iter(symbols)), period='quarter', limit=2)
            except FMPError as error:
                unavailable[issuer] = 'provider_error'
                stopped = isinstance(error, FMPConfigurationError) or (
                    isinstance(error, FMPHTTPError) and error.status_code in (401, 403, 429)
                )
    result = rank_operating_margins(queue, statements)
    for row in result['needs_data']:
        row['reason'] = unavailable.get(row['issuer_id'], row['reason'])
    return {**result, 'attempted': attempted}


def saved_classifications():
    working = _read_optional(_private_path(WORKING)) or {}
    return {
        field: sorted({row[field].strip() for row in working.get('companies', ())
                       if _label(row.get(field)) not in UNKNOWN}, key=str.casefold)
        for field in FIELDS
    }


def run_online(options):
    if not isinstance(options, dict):
        raise UniverseError('Nieprawidłowe parametry przesiewu.')
    limit = options.get('limit')
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise UniverseError('Podaj limit od 1 do 10000 prób HTTP.')
    field, label = options.get('field'), options.get('label')
    if field not in ('sector', 'industry') or not isinstance(label, str) or len(label) > 160:
        raise UniverseError('Podaj etykietę sektora lub branży.')
    sectors, industries = ([label], []) if field == 'sector' else ([], [label])
    _criteria('targeted', sectors, industries)
    exceptions = _load_exceptions(_private_path(EXCEPTIONS))
    _, _, collection, working = collect_working(min(limit, FIRST_RUN_LIMIT))
    registry = _plan(working)
    report = screen(working, registry, exceptions, mode='targeted', sectors=sectors, industries=industries)
    remaining = limit - collection['attempts']
    if remaining and report['candidate_queue']:
        key = _stored_key()
        with _fmp_key(key):
            client = FMPClient(max_requests=remaining, max_retries=0)
            ranking = rank_candidates(report['candidate_queue'], client, remaining)
    else:
        ranking = rank_candidates(report['candidate_queue'], None, 0)
    report['margin_ranking'] = {
        **ranking,
        'source': 'FMP Stable income-statement',
        'retrieved_at': datetime.now(timezone.utc).isoformat(),
        'catalogue_attempts': collection['attempts'],
        'request_limit': limit,
    }
    return report
