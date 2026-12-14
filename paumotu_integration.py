"""Lokalny podgląd i zapis katalogu roboczego PAUMOTU."""

import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from fmp_client import _request

from generate_sector_rotation import _ArgumentParser
from paumotu_recovery import (
    ABSENT, PROGRESS, RECOVERED, RESOLUTION, _fresh, _read_optional, _timestamp,
    classify, prepare_progress, recovered_document, source_candidates,
)
from paumotu_universe import (
    EXCHANGES, FIRST_RUN_LIMIT, OUTPUT, Budget, UniverseError, _collect, _compact,
    _download_directory, _market_cap, _private_path, _stored_key,
    _save_json, _statistics, _symbol,
)
from paumotu_verify import _live_allowed
from radar_local import LocalError, _update_lock


WORKING = 'paumotu_universe_working.json'
BACKUP = 'paumotu_universe_working.previous.json'
METADATA = ('company_name', 'sector', 'industry', 'country')
SHARE_FIELDS = ('share_type', 'share_class', 'share_series')


def _baseline(data, *, allow_partial=False):
    if data is None:
        return []
    if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
            or data['schema_version'] != 1 or type(data.get('coverage_complete')) is not bool
            or (not allow_partial and not data['coverage_complete'])
            or not _timestamp(data.get('generated_at')) or not isinstance(data.get('companies'), list)
            or not data['companies']):
        raise UniverseError('Katalog bazowy ma nieobsługiwany format lub niepełne pokrycie.')
    seen = set()
    for row in data['companies']:
        if (not isinstance(row, dict) or row.get('exchange') not in tuple(EXCHANGES)
                or not all(_symbol(row.get(field)) for field in ('ticker', 'listing_symbol'))
                or row.get('share_type') not in ('equity', 'preferred')
                or 'market_cap_usd' not in row
                or (row['market_cap_usd'] is not None and _market_cap(row['market_cap_usd']) is None)
                or any(field not in row or (row[field] is not None and not isinstance(row[field], str))
                       for field in (*METADATA, 'share_class', 'share_series'))):
            raise UniverseError('Katalog bazowy zawiera błędne notowanie.')
        for symbol in {_symbol(row['ticker']), _symbol(row['listing_symbol'])}:
            key = row['exchange'], symbol
            if key in seen:
                raise UniverseError('Katalog bazowy zawiera powtarzającą się tożsamość notowania.')
            seen.add(key)
    return data['companies']


def _references(report):
    references = defaultdict(set)
    for event in report['zdarzenia']:
        if event.get('reason') != ABSENT or event.get('typ') != 'akcja_zwykla':
            continue
        row = event['nasdaq_trader'][0]
        ticker = _symbol(row['ticker'])
        key = f"{event['exchange']}:{ticker}"
        aliases = row.get('normalized_aliases', [])
        fields = tuple(row.get(field) for field in ('name', 'share_class', 'share_series'))
        if (row.get('exchange', event['exchange']) != event['exchange']
                or row.get('share_type') != 'equity' or not isinstance(aliases, list)
                or any(not _symbol(alias) for alias in aliases)
                or any(value is not None and not isinstance(value, str) for value in fields)):
            references[key].add(None)
            continue
        references[key].add((*fields, frozenset({_symbol(alias) for alias in aliases} | {ticker})))
    return references


def _index_add(index, key, symbols):
    for symbol in symbols:
        index[_compact(symbol)].add(key)


def _matches(index, symbols):
    return {key for symbol in symbols for key in index[_compact(symbol)]}


def build_working(base, report, saved, recovered, *, current=None, now=None):
    companies = list(_baseline(base, allow_partial=current is not None))
    fresh_absences = _current_absences(current) if current is not None else None
    source, candidates = source_candidates(report)
    if not isinstance(saved, dict) or saved.get('source') != source:
        raise UniverseError('Plik postępu nie odpowiada prywatnej analizie rozbieżności.')
    progress = prepare_progress(source, candidates, saved)
    expected = recovered_document(progress)
    if recovered != expected:
        raise UniverseError('Plik odzyskanych pozycji nie odpowiada zapisanemu postępowi.')

    base_index, candidate_index = defaultdict(set), defaultdict(set)
    for index, row in enumerate(companies):
        _index_add(base_index, index, {_symbol(row[field]) for field in ('ticker', 'listing_symbol')})

    references = _references(report)
    receipts = {f"{row['exchange']}:{_symbol(row['ticker'])}": row for row in expected['candidates']}
    for key in candidates:
        # Uwzględnij też nierozstrzygnięte pozycje i wszystkie ich znane aliasy.
        symbols = {key.split(':', 1)[1]}
        for reference in references[key] - {None}:
            symbols.update(reference[3])
        _index_add(candidate_index, key, symbols)

    decisions = []
    for key, entry in progress['items'].items():
        status = classify(entry)
        decision = {**candidates[key], 'recovery_status': status, 'decision': status,
                    'checks': list(entry['checks'].values())}
        decisions.append(decision)
        if status != 'odzyskany':
            continue
        provenance = {'provider': expected['data_provider'],
                      'reference': 'Nasdaq Trader Symbol Directory',
                      'source_report': source, 'verification': receipts[key]}
        decision['provenance'] = provenance
        ref = references[key]
        if len(ref) != 1 or None in ref:
            decision['decision'] = 'konflikt_danych_referencyjnych'
            continue
        name, share_class, series, symbols = next(iter(ref))
        row = {**candidates[key], 'listing_symbol': candidates[key]['ticker'], 'security_name': name,
               **dict.fromkeys((*METADATA, 'market_cap_usd')), 'share_type': 'equity',
               'share_class': share_class, 'share_series': series, 'recovery_provenance': provenance}
        matches = _matches(base_index, symbols)
        if _matches(candidate_index, symbols) - {key}:
            decision['decision'] = 'konflikt_kandydatow'
        elif not matches:
            if current is not None and not all(
                _fresh(_timestamp(check['checked_at']), now) for check in receipts[key]['checks']
            ):
                decision['decision'] = 'nieaktualne_sprawdzenie'
            elif current is not None and fresh_absences.get(key) != ref:
                decision['decision'] = 'brak_potwierdzenia_w_biezacym_katalogu'
            else:
                companies.append(row)
                decision['decision'] = 'dodany'
        elif len(matches) == 1 and _same_listing(row, companies[next(iter(matches))], symbols):
            decision['decision'] = 'obecny_w_bazie'
        else:
            decision['decision'] = 'konflikt_z_baza'

    companies.sort(key=lambda row: (row['exchange'], _symbol(row['listing_symbol'])))
    result = {
        'schema_version': 1, 'coverage_complete': False, 'metadata_complete': False,
        'base': {'generated_at': base['generated_at'], 'listing_count': len(base['companies'])}
        if base is not None else None,
        'recovery_source': source, 'counts': dict(sorted(Counter(row['decision'] for row in decisions).items())),
        'statistics': _statistics(companies), 'companies': companies, 'decisions': decisions,
    }

    if current is not None:
        result.update(
            document_type='paumotu_working_universe',
            generated_at=base['generated_at'],
            coverage={
                'source': base['source'], 'reference_source': base['reference_source'],
                'reference_creation_et': base['reference_creation_et'],
                'exchanges': base['exchanges'], 'attempts': current['attempts'],
                'attempt_limit': current['attempt_limit'], 'discrepancies': current['discrepancies'],
            },
        )
    return result


def _current_absences(current):
    events = []
    disputed = set()
    for event in current['discrepancies']:
        if event['reason'] == ABSENT and len(event['nasdaq_trader']) == 1:
            events.append({**event, 'typ': 'akcja_zwykla'})
        else:
            for row in (*event['nasdaq_trader'], *event.get('ticker_hints', ())):
                disputed.add(f"{event['exchange']}:{_symbol(row['ticker'])}")
    return {key: values for key, values in _references({'zdarzenia': events}).items()
            if key not in disputed}


def _same_listing(recovered, existing, aliases):
    symbols = {_symbol(existing[field]) for field in ('ticker', 'listing_symbol')}
    return (recovered['exchange'] == existing['exchange'] and bool(aliases & symbols)
            and all((recovered[field] or '').upper() == (existing[field] or '').upper()
                    for field in SHARE_FIELDS))


def _recovery_inputs():
    return tuple(_read_optional(_private_path(name)) for name in (RESOLUTION, PROGRESS, RECOVERED))


def _plan():
    base_path = _private_path(OUTPUT)
    base = _read_optional(base_path)
    if base is None and base_path.exists():
        raise UniverseError('Katalog bazowy zawiera pustą wartość JSON.')
    return build_working(base, *_recovery_inputs())


def _publish(plan, allow_recovered_only):
    working = _private_path(WORKING)
    previous = _read_optional(working)
    if working.exists() and (not isinstance(previous, dict)
                             or type(previous.get('schema_version')) is not int
                             or previous['schema_version'] != 1
                             or 'base' not in previous or not isinstance(previous.get('companies'), list)
                             or previous.get('coverage_complete') is not False):
        raise UniverseError('Istniejący katalog roboczy ma nieobsługiwany format.')
    if previous is not None and previous.get('document_type') == 'paumotu_working_universe' and (
        plan.get('document_type') != 'paumotu_working_universe'
        or _timestamp(previous.get('generated_at')) is None
        or _timestamp(plan.get('generated_at')) < _timestamp(previous['generated_at'])
    ):
        raise UniverseError('Istniejący katalog roboczy wymaga aktualizacji z bieżącego pobrania.')
    if plan['base'] is None:
        if not allow_recovered_only or not plan['companies']:
            raise UniverseError('Brak bazy. Flaga --allow-recovered-only pozwala zapisać same odzyskane akcje.')
        if previous is not None and previous['base'] is not None:
            raise UniverseError('Istniejący katalog roboczy zawiera bazę. Przywróć plik bazowy.')
    if previous == plan:
        return False
    if previous is not None:
        _save_json(_private_path(BACKUP), previous)
    _save_json(working, plan)
    return True


def _show_plan(plan):
    labels = {
        'dodany': 'Do dodania', 'obecny_w_bazie': 'Już w bazie',
        'konflikt_z_baza': 'Konflikty z bazą', 'konflikt_kandydatow': 'Konflikty kandydatów',
        'konflikt_danych_referencyjnych': 'Konflikty danych referencyjnych',
        'nieaktualne_sprawdzenie': 'Nieaktualne sprawdzenie',
        'brak_potwierdzenia_w_biezacym_katalogu': 'Brak potwierdzenia w bieżącym katalogu',
        'nieaktywny': 'Nieaktywne', 'niedostepny': 'Niedostępne',
        'niejednoznaczny': 'Niejednoznaczne', 'oczekuje': 'Oczekujące',
    }
    for status, label in labels.items():
        print(f"{label}: {plan['counts'].get(status, 0)}")
    print(f"Liczba pozycji w katalogu roboczym: {len(plan['companies'])}. Pokrycie niepełne.")


def collect_working(max_attempts, reference_dir=None):
    """Pobierz i uzgodnij katalog roboczy w pamięci, z zachowaniem limitu prób."""
    recovery = _recovery_inputs()
    build_working(None, *recovery)
    try:
        key = _stored_key()
    except (OSError, ValueError, RuntimeError, KeyError):
        raise UniverseError('Nie można odczytać istniejącego klucza DPAPI dla tego konta.') from None
    budget = Budget(max_attempts)
    details = []
    previous_key = os.environ.get('FMP_API_KEY')
    os.environ['FMP_API_KEY'] = key
    try:
        report, snapshot = _collect(
            budget, datetime.now(timezone.utc), _request, _download_directory, reference_dir,
            details=details, verified_only=True,
        )
    finally:
        if previous_key is None:
            os.environ.pop('FMP_API_KEY', None)
        else:
            os.environ['FMP_API_KEY'] = previous_key
    if any(summary['status'] not in ('complete', 'incomplete') or not summary['matched']
           for summary in report['exchanges'].values()):
        raise UniverseError('Nie uzyskano użytecznej odpowiedzi dla każdej giełdy.')
    current = {'discrepancies': details, 'attempts': budget.attempts, 'attempt_limit': budget.limit}
    plan = build_working(snapshot, *recovery, current=current, now=datetime.now(timezone.utc))
    return snapshot, recovery, current, plan


def _refresh(args):
    with _update_lock(_private_path('paumotu_recovery.lock')):
        with _update_lock(_private_path('paumotu_universe.lock')):
            snapshot, recovery, current, plan = collect_working(args.max_attempts, args.reference_dir)
            print(f"Próby HTTP: {current['attempts']}/{current['attempt_limit']}")
            for exchange, summary in snapshot['exchanges'].items():
                print(f"{exchange} — uzgodnione: {summary.get('matched', 0)}, stan: {summary['status']}")
            print(f"Rozbieżności w bieżącym pobraniu: {len(current['discrepancies'])}")
            _show_plan(plan)
            if input('Aby zapisać ten plan lokalnie, wpisz TAK: ').strip().upper() != 'TAK':
                print('Zapis anulowany.')
                return 1
            if build_working(snapshot, *recovery, current=current, now=datetime.now(timezone.utc)) != plan:
                raise UniverseError('Weryfikacja odzyskanych pozycji straciła aktualność podczas podglądu.')
            _publish(plan, False)
            print('Zapisano katalog roboczy.')
            return 0


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Zapis po potwierdzeniu słowem TAK.')
    parser.add_argument('--allow-recovered-only', action='store_true',
                        help='Zezwól na zapis samych odzyskanych akcji przy braku bazy.')
    parser.add_argument('--refresh-working', action='store_true',
                        help='Pobierz lokalnie bieżące notowania i pokaż podgląd przed zapisem.')
    parser.add_argument('--max-attempts', type=int, default=FIRST_RUN_LIMIT)
    parser.add_argument('--reference-dir', type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.max_attempts <= FIRST_RUN_LIMIT:
        parser.error('Budżet musi wynosić od 1 do 30 prób.')
    if args.refresh_working and (args.apply or args.allow_recovered_only):
        parser.error('Użyj --refresh-working bez opcji trybu offline.')
    if args.refresh_working and not _live_allowed():
        print('Pobranie wymaga interaktywnego terminala Windows poza CI. Nie wykonano zapytań.')
        return 2
    try:
        if args.refresh_working:
            if input('Aby rozpocząć pobieranie, wpisz TAK: ').strip().upper() != 'TAK':
                print('Pobieranie anulowane.')
                return 1
            return _refresh(args)
        plan = _plan()
        if plan['base'] is None:
            print('Brak katalogu bazowego. Podgląd obejmuje wyłącznie wyniki odzyskiwania.')
        _show_plan(plan)
        if not args.apply:
            return 0
        if input('Aby zapisać ten plan lokalnie, wpisz TAK: ').strip().upper() != 'TAK':
            print('Zapis anulowany.')
            return 1
        with _update_lock(_private_path('paumotu_recovery.lock')):
            with _update_lock(_private_path('paumotu_universe.lock')):
                if _plan() != plan:
                    raise UniverseError('Dane zmieniły się podczas podglądu. Uruchom integrację ponownie.')
                written = _publish(plan, args.allow_recovered_only)
        print('Zapisano katalog roboczy.' if written else 'Katalog roboczy jest aktualny.')
        return 0
    except (UniverseError, LocalError) as error:
        print(error)
    except (OSError, ValueError, KeyError, EOFError):
        print('Nie udało się odczytać danych, potwierdzić operacji lub zapisać katalogu roboczego.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
