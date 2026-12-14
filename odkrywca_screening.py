"""Przesiew offline lokalnego katalogu Odkrywcy (etap 2.9)."""

import json
from collections import Counter, defaultdict

from generate_sector_rotation import _ArgumentParser
from odkrywca_catalogue import EXCEPTIONS, _load_exceptions, _ticker, build_catalogue
from odkrywca_identity import OUTPUT as REGISTRY, _digest_json
from paumotu_integration import WORKING
from paumotu_recovery import _read_optional
from paumotu_universe import UniverseError, _private_path, _save_json
from radar_local import LocalError, _update_lock


DOCUMENT = 'odkrywca_screening'
FIELDS = ('sector', 'industry')
UNKNOWN = {'', 'unknown', 'n/a', 'na', 'none', 'null', 'unclassified', '-'}
STATUSES = {
    'candidate': 'Kandydaci',
    'excluded': 'Niespełniający kryteriów',
    'needs_data': 'Wymagający uzupełnienia danych',
}
REASONS = {
    'in_scope': 'emitent w katalogu użytkowym',
    'match': 'klasyfikacja spełnia kryterium',
    'outside': 'klasyfikacja poza wybranym zakresem',
    'missing': 'brak znanej klasyfikacji',
    'conflict': 'sprzeczne klasyfikacje powiązanych notowań',
}


def _label(value):
    return ' '.join(value.split()).casefold() if isinstance(value, str) else ''


def _criteria(mode, sectors, industries):
    criteria = {field: sorted({_label(value) for value in values})
                for field, values in zip(FIELDS, (sectors, industries))}
    if any(UNKNOWN.intersection(values) for values in criteria.values()):
        raise UniverseError('Podaj znaną, niepustą etykietę sektora lub branży.')
    if mode not in ('broad', 'targeted') or (mode == 'targeted') != any(criteria.values()):
        raise UniverseError('Przesiew ukierunkowany wymaga --sector lub --industry. Przesiew szeroki nie używa tych filtrów.')
    return criteria


def _evaluate(listings, criteria):
    reasons = []
    for field, selected in criteria.items():
        if not selected:
            continue
        observed = [
            {'exchange': row['exchange'], 'listing_symbol': _ticker(row), 'value': row[field]}
            for row in listings if _label(row.get(field)) not in UNKNOWN
        ]
        values = {_label(item['value']) for item in observed}
        if len(values) > 1:
            code = 'conflict'
        elif not values:
            code = 'missing'
        else:
            code = 'match' if values.intersection(selected) else 'outside'
        reasons.append({'code': code, 'field': field, 'observations': observed})
    codes = {reason['code'] for reason in reasons}
    if not codes:
        return 'candidate', [{'code': 'in_scope'}]
    if 'match' in codes:
        return 'candidate', reasons
    if codes.intersection({'missing', 'conflict'}):
        return 'needs_data', reasons
    return 'excluded', reasons


def screen(working, registry, exceptions, *, mode='broad', sectors=(), industries=()):
    """Oceń emitentów z katalogu użytkowego na podstawie lokalnych migawek."""
    criteria = _criteria(mode, sectors, industries)
    catalogue = build_catalogue(working, registry, exceptions)
    groups = defaultdict(list)
    for category, entries in catalogue['categories'].items():
        for group in entries.values():
            if group['issuer_id'] is not None:
                groups[group['issuer_id']].extend(
                    {**listing, 'catalogue_category': category} for listing in group['listings']
                )

    aliases = {issuer['issuer_id']: issuer['identifiers'] for issuer in registry['issuers']}
    coverage = working.get('coverage') or {}
    source = coverage.get('source')
    issuers, candidates = [], []
    for issuer_id, rows in sorted(groups.items()):
        listings = sorted(rows, key=lambda row: (row['exchange'], _ticker(row)))
        status, reasons = _evaluate(listings, criteria)
        issuers.append({
            'issuer_id': issuer_id, 'identifiers': aliases.get(issuer_id, [issuer_id]),
            'listings': listings, 'status': status, 'reasons': reasons,
        })
        if status == 'candidate':
            # Kolejka odsyła do pełnych notowań przez issuer_id. Podpowiedź nie jest zleceniem.
            symbols = [
                {'symbol': row['ticker'], 'exchange': row['exchange'], 'listing_symbol': _ticker(row)}
                for row in listings if source == 'FMP Stable company-screener'
                and row['catalogue_category'] != 'WORLD' and not row.get('recovery_provenance')
            ]
            candidates.append({'issuer_id': issuer_id, 'fmp_symbol_hints': symbols})

    counts = Counter(issuer['status'] for issuer in issuers)
    queue = catalogue['review_queue']
    return {
        'schema_version': 1, 'document_type': DOCUMENT,
        'mode': mode, 'criteria': criteria,
        'coverage_complete': catalogue['coverage_complete'],
        'sources': {
            'working_catalogue': {
                'file': WORKING, 'sha256': registry['catalogue']['sha256'],
                'snapshot_at': working['generated_at'], 'classification_source': source,
                'reference_source': coverage.get('reference_source'),
                'reference_creation_et': coverage.get('reference_creation_et'),
            },
            'issuer_registry': {
                'file': REGISTRY, 'sha256': _digest_json(registry),
                'evidence_sources': registry.get('sources', {}),
            },
            'world_exceptions': {
                'file': EXCEPTIONS, 'sha256': _digest_json(sorted(exceptions, key=lambda row: row['id'])),
                'entries': len(exceptions), 'snapshot_at': None,
            },
        },
        'summary': {
            'checked_issuers': len(issuers),
            **{status: counts[status] for status in STATUSES},
            'unresolved_listings': len(queue),
            'unmatched_manual_links': catalogue['unmatched_manual_links'],
        },
        'issuers': issuers, 'candidate_queue': candidates, 'review_queue': queue,
    }


def _print_report(report, details):
    print('Przesiew offline — kandydaci do dalszej analizy.')
    print('Tryb:', {'broad': 'szeroki', 'targeted': 'ukierunkowany'}[report['mode']])
    for field, title in (('sector', 'Sektory'), ('industry', 'Branże')):
        print(f'{title}: {", ".join(report["criteria"][field]) or "bez filtra"}')
    print('Pokrycie katalogu bazowego:', 'pełne' if report['coverage_complete'] else 'niepełne')
    summary = report['summary']
    print(f'Sprawdzeni emitenci: {summary["checked_issuers"]}')
    for status, label in STATUSES.items():
        print(f'{label}: {summary[status]}')
    print(f'Nierozstrzygnięte notowania: {summary["unresolved_listings"]}')
    print(f'Powiązania ręczne bez notowania: {summary["unmatched_manual_links"]}')
    print('Źródła i daty migawek (null oznacza brak informacji):')
    for item in report['sources'].values():
        print(json.dumps(item, ensure_ascii=False))
    if details:
        for issuer in report['issuers']:
            listings = ', '.join(f'{row["exchange"]}:{_ticker(row)}' for row in issuer['listings'])
            print(f'{issuer["issuer_id"]} • {listings} • {STATUSES[issuer["status"]]}')
            for reason in issuer['reasons']:
                observations = ', '.join(
                    f'{row["exchange"]}:{row["listing_symbol"]}={row["value"]}'
                    for row in reason.get('observations', [])
                )
                field = {'sector': 'sektor', 'industry': 'branża'}.get(reason.get('field'))
                prefix = f'{field}: ' if field else ''
                suffix = f' ({observations})' if observations else ''
                print(f'  {prefix}{REASONS[reason["code"]]}{suffix}')
    else:
        print('Przyczyny dla poszczególnych emitentów: --details.')


def _save_report(report):
    with _update_lock(_private_path('odkrywca_screening.lock')):
        path = _private_path(f'odkrywca_screening-{_digest_json(report)}.json')
        if path.exists():
            if _read_optional(path) != report:
                raise UniverseError('Plik o tej nazwie ma inną zawartość. Zapis przerwany.')
        else:
            _save_json(path, report)
    return path


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('broad', 'targeted'), default='broad')
    parser.add_argument('--sector', action='append', default=[],
                        help='Etykieta sektora z katalogu. Opcję można powtórzyć.')
    parser.add_argument('--industry', action='append', default=[],
                        help='Etykieta branży z katalogu, np. Biotechnology. Opcję można powtórzyć.')
    parser.add_argument('--details', action='store_true', help='Pokaż przyczyny dla wszystkich emitentów.')
    parser.add_argument('--apply', action='store_true', help='Po potwierdzeniu zapisz osobny raport JSON.')
    args = parser.parse_args(argv)
    try:
        report = screen(
            _read_optional(_private_path(WORKING)), _read_optional(_private_path(REGISTRY)),
            _load_exceptions(_private_path(EXCEPTIONS)),
            mode=args.mode, sectors=args.sector, industries=args.industry,
        )
        _print_report(report, args.details)
        if args.apply:
            if input('Zapisać raport przesiewu? Wpisz TAK: ').strip().upper() != 'TAK':
                print('Zapis anulowany.')
                return 1
            print(f'Raport dostępny w pliku {_save_report(report)}.')
        return 0
    except (UniverseError, LocalError) as error:
        print(error)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        print('Nie udało się odczytać lokalnych danych lub bezpiecznie zapisać raportu.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
