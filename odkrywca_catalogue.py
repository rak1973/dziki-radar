"""Lokalny katalog użytkowy i światowe wyjątki Odkrywcy."""

import re
from collections import defaultdict
from uuid import UUID, uuid4

from dziki_analityk import _v1
from generate_sector_rotation import _ArgumentParser
from odkrywca_identity import DOCUMENT, OUTPUT, _digest_json, _identifier
from paumotu_integration import WORKING
from paumotu_recovery import _read_optional
from paumotu_universe import EXCHANGES, UniverseError, _private_path, _save_json, _symbol
from radar_local import LocalError, _update_lock


CATEGORIES = {'NASDAQ': 'NASDAQ', 'NYSE': 'NYSE', 'AMEX': 'NYSE American', 'WORLD': 'Światowe wyjątki'}
EXCEPTIONS = 'odkrywca_world_exceptions.json'
EXCEPTION_BACKUP = 'odkrywca_world_exceptions.previous.json'


def _text(value, label, maximum):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum
            or not value.isprintable()):
        raise UniverseError(f'Nieprawidłowe pole {label}.')
    return value.strip()


def exception_record(record_id, *, ticker, exchange, name, issuer=None, basis=None):
    try:
        if str(UUID(record_id)) != record_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise UniverseError('Nieprawidłowy identyfikator wpisu.') from None
    ticker = _text(ticker, 'symbol', 20).upper()
    exchange = _text(exchange, 'giełda', 15).upper()
    name = _text(name, 'nazwa', 160)
    if not _symbol(ticker):
        raise UniverseError('Nieprawidłowy symbol notowania.')
    if (not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{1,14}', exchange)
            or exchange == 'WORLD' or any(exchange in values for values in EXCHANGES.values())):
        raise UniverseError('Podaj kod giełdy spoza trzech kategorii katalogowych, np. TSXV.')
    if issuer is not None:
        issuer = _identifier(issuer)
        basis = _text(basis, 'podstawa identyfikacji emitenta', 500)
    elif basis is not None:
        raise UniverseError('Podstawa powiązania wymaga identyfikatora emitenta.')
    return {'id': record_id, 'ticker': ticker, 'exchange': exchange, 'name': name,
            'issuer_identifier': issuer, 'identity_basis': basis}


def _exception_key(row):
    return row['exchange'], _symbol(row['ticker'])


def change_exceptions(rows, action, record_id, **fields):
    """Zwróć nową listę wpisów bez zmiany migawki przekazanej przez wywołującego."""
    existing = {row['id']: row for row in rows}
    previous = existing.get(record_id)
    if action in ('edit', 'remove') and previous is None:
        raise UniverseError('Nie ma światowego wyjątku o podanym identyfikatorze.')
    if action == 'remove':
        del existing[record_id]
        return list(existing.values())
    if action not in ('add', 'edit') or action == 'add' and previous is not None:
        raise UniverseError('Nieprawidłowa operacja na światowym wyjątku.')
    data = {}
    if previous:
        data = {field: previous[field] for field in ('ticker', 'exchange', 'name')}
        data.update(issuer=previous['issuer_identifier'], basis=previous['identity_basis'])
    data.update(fields)
    row = exception_record(record_id, **data)
    if previous and row['issuer_identifier'] and (
        row['issuer_identifier'] != previous['issuer_identifier']
        or _exception_key(row) != _exception_key(previous)
    ) and not {'issuer', 'basis'} <= fields.keys():
        raise UniverseError('Zmiana powiązanego notowania lub emitenta wymaga identyfikatora i nowej podstawy.')
    if any(_exception_key(other) == _exception_key(row) for key, other in existing.items() if key != record_id):
        raise UniverseError('Światowy wyjątek o tym symbolu na tej giełdzie już istnieje.')
    existing[record_id] = row
    return list(existing.values())


def _load_exceptions(path):
    data = _read_optional(path)
    if data is None and not path.exists():
        return []
    if not _v1(data) or data.get('document_type') != 'odkrywca_world_exceptions' or not isinstance(data.get('entries'), list):
        raise UniverseError('Nieobsługiwany format pliku światowych wyjątków.')
    result = []
    identifiers, listings = set(), set()
    for entry in data['entries']:
        row = exception_record(entry['id'], ticker=entry['ticker'], exchange=entry['exchange'],
                               name=entry['name'], issuer=entry['issuer_identifier'], basis=entry['identity_basis'])
        if row['id'] in identifiers or _exception_key(row) in listings:
            raise UniverseError('Plik światowych wyjątków zawiera duplikat.')
        identifiers.add(row['id'])
        listings.add(_exception_key(row))
        result.append(row)
    return result


def build_catalogue(working, registry, exceptions):
    if (not _v1(working) or working.get('document_type') != 'paumotu_working_universe'
            or type(working.get('coverage_complete')) is not bool
            or not _v1(registry) or registry.get('document_type') != DOCUMENT):
        raise UniverseError('Wymagany jest katalog notowań oraz rejestr emitentów z etapu 2.7.')
    if registry['catalogue']['sha256'] != _digest_json(working):
        raise UniverseError('Katalog i rejestr pochodzą z różnych migawek. Najpierw odśwież rejestr etapu 2.7.')

    aliases, categories = {}, {key: {} for key in CATEGORIES}
    queue = list(registry['review_queue'])
    for issuer in registry['issuers']:
        key = issuer['issuer_id']
        for alias in issuer['identifiers']:
            if alias in aliases and aliases[alias] != key:
                raise UniverseError('Rejestr zawiera konflikt identyfikatorów emitenta.')
            aliases[alias] = key
        for record in issuer['listings']:
            listing = record['listing']
            groups = categories[listing['exchange']]
            groups.setdefault(key, {'issuer_id': key, 'listings': []})['listings'].append(listing)

    for entry in registry['review_queue']:
        listing = entry['listing']
        key = _digest_json(listing)
        categories[listing['exchange']][key] = {
            'issuer_id': None, 'listings': [listing], 'review_reasons': entry['reason'],
        }

    for row in exceptions:
        identifier = row['issuer_identifier']
        issuer = aliases.get(identifier, identifier)
        group = categories['WORLD'].setdefault(issuer or row['id'], {'issuer_id': issuer, 'listings': []})
        group['listings'].append(row)
        if issuer is None:
            reason = ['unidentified_world_exception']
            group['review_reasons'] = reason
            queue.append({'listing': row, 'reason': reason, 'evidence': []})
    return {
        'categories': categories, 'review_queue': queue,
        'coverage_complete': working['coverage_complete'],
        'unmatched_manual_links': len(registry.get('unmatched_manual_links', ())),
    }


def _ticker(item):
    return item.get('listing_symbol') or item['ticker']


def _name(item):
    return item.get('name') or item.get('company_name') or item.get('security_name') or _ticker(item)


def browse(catalogue, category, *, page=1, page_size=20, query='', review_only=False):
    if category not in CATEGORIES or page < 1 or not 1 <= page_size <= 100:
        raise UniverseError('Wybierz prawidłową kategorię, stronę i od 1 do 100 pozycji na stronę.')
    query = query.strip().casefold()

    def visible(group):
        return (not review_only or group.get('review_reasons')) and any(
            query in _ticker(item).casefold() or query in item['ticker'].casefold()
            or query in _name(item).casefold() for item in group['listings']
        )

    rows = sorted((group for group in catalogue['categories'][category].values() if visible(group)),
                  key=lambda group: min((_name(row).casefold(), _ticker(row)) for row in group['listings']))
    start = (page - 1) * page_size
    return rows[start:start + page_size], len(rows)


def _save_exceptions(path, previous, rows):
    if previous == rows:
        return
    if path.exists():
        _save_json(_private_path(EXCEPTION_BACKUP), _read_optional(path))
    _save_json(path, {'schema_version': 1, 'document_type': 'odkrywca_world_exceptions', 'entries': rows})


def _main_parser():
    parser = _ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command')
    view = commands.add_parser('list', help='Przeglądaj wybraną kategorię.')
    view.add_argument('category', choices=tuple(CATEGORIES))
    view.add_argument('--page', type=int, default=1)
    view.add_argument('--page-size', type=int, default=20)
    view.add_argument('--search', default='')
    view.add_argument('--review', action='store_true')
    for command in ('add', 'edit'):
        subparser = commands.add_parser(command)
        if command == 'edit':
            subparser.add_argument('id')
            subparser.add_argument('--clear-issuer', action='store_true')
        for field in ('ticker', 'exchange', 'name', 'issuer', 'basis'):
            subparser.add_argument('--' + field, required=command == 'add' and field in ('ticker', 'exchange', 'name'))
    commands.add_parser('remove').add_argument('id')
    return parser


def _mutate(args, path):
    with _update_lock(_private_path('odkrywca_catalogue.lock')):
        rows = _load_exceptions(path)
        fields = {key: value for key, value in vars(args).items()
                  if key in ('ticker', 'exchange', 'name', 'issuer', 'basis') and value is not None}
        if getattr(args, 'clear_issuer', False):
            if 'issuer' in fields or 'basis' in fields:
                raise UniverseError('Usuwanie powiązania nie może jednocześnie przypisywać nowego.')
            fields.update(issuer=None, basis=None)
        record_id = str(uuid4()) if args.command == 'add' else args.id
        changed = change_exceptions(rows, args.command, record_id, **fields)
        if args.command == 'remove' and input(f'Usunąć światowy wyjątek {record_id}? Wpisz TAK: ').strip().upper() != 'TAK':
            print('Usuwanie anulowane.')
            return 1
        _save_exceptions(path, rows, changed)
        print(f'Zapisano światowe wyjątki. Identyfikator wpisu: {record_id}.')
        return 0


def main(argv=None):
    args = _main_parser().parse_args(argv)
    try:
        path = _private_path(EXCEPTIONS)
        if args.command in ('add', 'edit', 'remove'):
            return _mutate(args, path)
        catalogue = build_catalogue(_read_optional(_private_path(WORKING)), _read_optional(_private_path(OUTPUT)),
                                    _load_exceptions(path))
        coverage = 'kompletne' if catalogue['coverage_complete'] else 'niepełne'
        print(f'Pokrycie katalogu bazowego: {coverage}. Do weryfikacji: {len(catalogue["review_queue"])}.')
        if catalogue['unmatched_manual_links']:
            print(f'Powiązania ręczne bez notowania: {catalogue["unmatched_manual_links"]}.')
        if args.command is None:
            for key, title in CATEGORIES.items():
                print(f'{title} ({key}) — {len(catalogue["categories"][key])} pozycji')
            return 0
        rows, total = browse(catalogue, args.category, page=args.page, page_size=args.page_size,
                             query=args.search, review_only=args.review)
        print(f'{CATEGORIES[args.category]} — strona {args.page}, wyników {total}.')
        for group in rows:
            status = group['issuer_id'] or 'do weryfikacji'
            for item in group['listings']:
                identifier = f' • wpis {item["id"]}' if 'id' in item else ''
                print(f'{_ticker(item)} • {_name(item)} • {item["exchange"]} • {status}{identifier}')
        return 0
    except (UniverseError, LocalError) as error:
        print(error)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        print('Nie udało się odczytać katalogu lub zapisać światowych wyjątków.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
