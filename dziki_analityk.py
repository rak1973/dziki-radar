"""Lokalny kontrakt i analiza pojedynczego notowania."""

from datetime import date
from fractions import Fraction
from math import isfinite

from finance_calculations import growth_pct
from generate_sector_rotation import _ArgumentParser
from organic_growth import apply_organic_score
from paumotu_integration import WORKING
from paumotu_recovery import _read_optional
from paumotu_universe import EXCHANGES, UniverseError, _private_path, _save_json, _symbol
from radar_local import LocalError, _update_lock
from score_finance import FORMULARZE, METRYKI, _cashflow_ttm, evaluate_financial_health


WEIGHTS = {
    'organic_growth': 28, 'contracts_orders': 26, 'scalability': 15,
    'financial_health': 12, 'valuation': 10, 'net_share_dilution': 9,
}
LABELS = {
    'organic_growth': 'Wzrost organiczny', 'contracts_orders': 'Kontrakty i zamówienia',
    'scalability': 'Skalowalność biznesu', 'financial_health': 'Kondycja finansowa',
    'valuation': 'Wycena', 'net_share_dilution': 'Rozwodnienie akcji netto',
}
IDENTITY = ('exchange', 'listing_symbol', 'share_type', 'share_class', 'share_series')
UNSPECIFIED = object()
OUTPUT = 'dziki_analityk_analysis.json'
EVIDENCE = 'dziki_analityk_evidence.json'


class AnalysisError(ValueError):
    """Przewidywalny błąd danych wejściowych."""


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _date(value):
    if not isinstance(value, str):
        raise AnalysisError('Wymagana data RRRR-MM-DD.')
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise AnalysisError('Wymagana data RRRR-MM-DD.') from None
    if result.isoformat() != value:
        raise AnalysisError('Wymagana data RRRR-MM-DD.')
    return result


def _v1(document):
    return (isinstance(document, dict) and type(document.get('schema_version')) is int
            and document['schema_version'] == 1)


def select_listing(catalogue, symbol, exchange, *, share_class=UNSPECIFIED, share_series=UNSPECIFIED):
    """Wybierz dokładne notowanie z kontraktu PAUMOTU po symbolu lub jego aliasie FMP."""
    if (not _v1(catalogue) or catalogue.get('document_type') != 'paumotu_working_universe'
            or type(catalogue.get('coverage_complete')) is not bool
            or not isinstance(catalogue.get('companies'), list)):
        raise AnalysisError('Nieobsługiwany katalog roboczy PAUMOTU.')
    normalized = _symbol(symbol)
    if not normalized or exchange not in tuple(EXCHANGES):
        raise AnalysisError('Podaj symbol i giełdę NASDAQ, NYSE lub AMEX.')

    matches = []
    for row in catalogue['companies']:
        if not isinstance(row, dict):
            raise AnalysisError('Nieprawidłowy wiersz katalogu PAUMOTU.')
        if row.get('exchange') != exchange or normalized not in (
            _symbol(row.get('listing_symbol')), _symbol(row.get('ticker')),
        ):
            continue
        if (row.get('share_type') not in ('equity', 'preferred')
                or not all(_symbol(row.get(key)) for key in ('ticker', 'listing_symbol'))
                or any(key not in row or (row[key] is not None and not _text(row[key]))
                       for key in ('share_class', 'share_series'))):
            raise AnalysisError('Nieprawidłowe dane identyfikacyjne notowania.')
        matches.append(row)
    if len(matches) != 1:
        raise AnalysisError('Brak jednoznacznego notowania na wskazanej giełdzie.')
    [row] = matches
    for key, expected in (('share_class', share_class), ('share_series', share_series)):
        if expected is not UNSPECIFIED and expected != row[key]:
            raise AnalysisError('Klasa lub seria akcji nie zgadza się z katalogiem.')
    return {key: row.get(key) for key in (*IDENTITY, 'ticker', 'company_name')}


def _reference(entry, as_of):
    if not isinstance(entry, dict) or not _text(entry.get('source')):
        raise AnalysisError('Dowód wymaga wskazania konkretnego źródła.')
    data_date = _date(entry.get('data_date'))
    if data_date > as_of:
        raise AnalysisError('Data danych wykracza poza dzień analizy.')
    return {'source': entry['source'], 'data_date': data_date.isoformat()}


def _component(key, evidence, as_of):
    groups = {}
    for kind in ('facts', 'interpretations', 'hypotheses'):
        entries = evidence.get(kind, [])
        if not isinstance(entries, list):
            raise AnalysisError('Dowody muszą być listą wpisów.')
        groups[kind] = []
        for entry in entries:
            reference = _reference(entry, as_of)
            if not _text(entry.get('text')):
                raise AnalysisError('Dowód wymaga opisu.')
            groups[kind].append({**reference, 'text': entry['text']})
    return {
        'max_points': WEIGHTS[key], 'points': None, 'assessed_max': 0,
        'reason': 'Kryteria punktowe oczekują na zatwierdzenie.',
        'evaluations': [], 'calculations': [], **groups,
    }


def _numeric(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _organic_growth(component, evidence, as_of):
    try:
        apply_organic_score(component, evidence.get('organic_growth_v1'), as_of)
    except ValueError as error:
        raise AnalysisError(str(error)) from None
    disclosed = evidence.get('reported_organic_growth')
    if disclosed is not None:
        reference = _reference(disclosed, as_of)
        if not _numeric(disclosed.get('percent')) or not _text(disclosed.get('definition')):
            raise AnalysisError('Wzrost organiczny wymaga wartości i definicji użytej w źródle.')
        component['facts'].append({
            **reference, 'metric': 'reported_organic_growth_pct',
            'value': disclosed['percent'], 'definition': disclosed['definition'],
        })
    revenue = evidence.get('consolidated_revenue')
    if revenue is not None:
        reference = _reference(revenue, as_of)
        previous_date = _date(revenue.get('previous_data_date'))
        if (previous_date >= _date(reference['data_date'])
                or not all(_numeric(revenue.get(key)) and revenue[key] >= 0
                           for key in ('current', 'previous'))
                or not _text(revenue.get('currency'))):
            raise AnalysisError('Nieprawidłowe porównanie przychodów skonsolidowanych.')
        component['facts'].append({
            **reference, 'metric': 'consolidated_revenue', 'current': revenue['current'],
            'previous': revenue['previous'], 'previous_data_date': previous_date.isoformat(),
            'currency': revenue['currency'],
        })
        try:
            change = growth_pct(revenue['current'], revenue['previous'])
        except OverflowError:
            change = None
        if _numeric(change):
            component['calculations'].append({
                **reference, 'metric': 'consolidated_revenue_growth_pct', 'value': change,
                'method': 'Zmiana przychodów skonsolidowanych w porównywalnych okresach wskazanych w źródle.',
            })


def _financial_health(component, evidence, as_of):
    snapshot = evidence.get('sec_company_facts')
    if snapshot is None:
        component['reason'] = 'Brak lokalnych danych SEC Company Facts dla wskazanego okresu.'
        return
    reference = _reference(snapshot, as_of)
    target = _date(reference['data_date'])
    document = snapshot.get('document')
    cik = snapshot.get('cik')
    if (type(cik) is not int or cik < 1 or not isinstance(document, dict)
            or type(document.get('cik')) is not int or document['cik'] != cik):
        raise AnalysisError('Pakiet SEC wymaga zgodnego numeru CIK dokumentu.')
    facts = document.get('facts')
    gaap = facts.get('us-gaap') if isinstance(facts, dict) else None
    if not isinstance(gaap, dict):
        raise AnalysisError('Nieprawidłowy lokalny dokument SEC Company Facts.')

    selected = {}
    for (tag,) in METRYKI.values():
        metric = gaap.get(tag, {})
        units = metric.get('units', {}) if isinstance(metric, dict) else None
        rows = units.get('USD', []) if isinstance(units, dict) else None
        if not isinstance(rows, list):
            raise AnalysisError('Nieprawidłowe rekordy USD w dokumencie SEC.')
        eligible = []
        for row in rows:
            if not isinstance(row, dict):
                raise AnalysisError('Nieprawidłowy rekord SEC.')
            if row.get('form') not in tuple(FORMULARZE) or not _numeric(row.get('val')) or not row.get('filed'):
                continue
            end, filed = _date(row.get('end')), _date(row['filed'])
            start = _date(row['start']) if row.get('start') else None
            if end <= target and end <= filed <= as_of and (start is None or start <= end):
                clean = {key: row[key] for key in ('start', 'end', 'filed', 'form', 'val') if key in row}
                if isinstance(row.get('accn'), str):
                    clean['accn'] = row['accn']
                eligible.append(clean)
                component['facts'].append({'source': reference['source'], 'data_date': row['end'],
                                           'metric': tag, 'currency': 'USD', **clean})
        selected[tag] = {'units': {'USD': eligible}}
    try:
        sec_facts = {'facts': {'us-gaap': selected}}
        cashflow = _cashflow_ttm(sec_facts, target)
        if cashflow is not None and not _numeric(cashflow['wartosc']):
            del selected[METRYKI['przeplywy_operacyjne'][0]]
        result = evaluate_financial_health(sec_facts, reference['data_date'])
    except (OverflowError, ZeroDivisionError):
        component['reason'] = 'Dane poza zakresem obliczeń istniejącej oceny finansowej.'
        return
    component['reason'] = result['metoda']
    for item in result['skladniki']:
        value = item['wartosc']
        valid = value is None or _numeric(value)
        component['evaluations'].append({
            **reference, 'cik': cik, 'name': item['nazwa'],
            'points': item['punkty'] if valid else None, 'max_points': item['maks'],
            'reason': item['uzasadnienie'] if valid else 'Wskaźnik poza zakresem obliczeń.',
            'tags': item['tagi'],
        })
        if value is not None and valid:
            component['calculations'].append({
                **reference, 'metric': item['nazwa'], 'value': item['wartosc'],
                'unit': item['jednostka'], 'tags': item['tagi'],
            })
    scored = [item for item in component['evaluations'] if item['points'] is not None]
    if scored:
        component['points'] = sum(item['points'] for item in scored)
        component['assessed_max'] = sum(item['max_points'] for item in scored)


def _dilution(component, evidence, as_of):
    share_data = evidence.get('outstanding_shares')
    if share_data is None:
        return
    if (not isinstance(share_data, dict) or share_data.get('basis') != 'unadjusted_listing_class'
            or share_data.get('metric') != 'actual_shares_outstanding'):
        raise AnalysisError('Wymagana rzeczywista liczba akcji wybranej klasy na dzień pomiaru, przed korektą splitów.')
    previous, current = share_data.get('previous'), share_data.get('current')
    for observation in (previous, current):
        reference = _reference(observation, as_of)
        count = observation.get('shares')
        if type(count) is not int or count < 1:
            raise AnalysisError('Liczba akcji w obiegu musi być dodatnią liczbą całkowitą.')
        component['facts'].append({**reference, 'metric': share_data['metric'], 'value': count})
    start, end = _date(previous['data_date']), _date(current['data_date'])
    if start >= end:
        raise AnalysisError('Okres zmiany liczby akcji musi mieć rosnące daty.')
    splits = share_data.get('splits')
    if splits is None:
        component['reason'] = 'Brak potwierdzonej historii splitów dla porównywanego okresu.'
        return
    reference = _reference(splits, as_of)
    coverage_start = _date(splits.get('coverage_from'))
    coverage_end = _date(reference['data_date'])
    if (coverage_start > start or coverage_end < end
            or splits.get('complete') is not True):
        component['reason'] = 'Historia splitów nie pokrywa porównywanego okresu.'
        return
    events = splits.get('events')
    if not isinstance(events, list):
        raise AnalysisError('Historia splitów wymaga listy zdarzeń.')
    factor = Fraction(1)
    dates = set()
    for event in events:
        if not isinstance(event, dict):
            raise AnalysisError('Nieprawidłowe zdarzenie splitu.')
        effective = _date(event.get('effective_date'))
        after, before = event.get('new_shares'), event.get('old_shares')
        if (not coverage_start <= effective <= coverage_end
                or effective in dates or any(type(n) is not int or n < 1 for n in (after, before))):
            raise AnalysisError('Nieprawidłowa lub powtórzona proporcja splitu.')
        dates.add(effective)
        if start < effective <= end:
            factor *= Fraction(after, before)
            component['facts'].append({'source': reference['source'], 'data_date': effective.isoformat(),
                                       'metric': 'split', 'new_shares': after, 'old_shares': before})
    component['facts'].append({
        **reference, 'metric': 'split_history_coverage', 'coverage_from': coverage_start.isoformat(),
    })
    adjusted = previous['shares'] * factor
    change = (current['shares'] / adjusted - 1) * 100
    try:
        percent = float(change)
    except OverflowError:
        raise AnalysisError('Zmiana liczby akcji wykracza poza zakres obliczeń.') from None
    component['calculations'].append({
        'data_date': end.isoformat(), 'source': current['source'],
        'metric': 'net_share_change_pct', 'value': percent,
        'start_date': start.isoformat(), 'start_source': previous['source'],
        'split_source': reference['source'], 'split_data_date': reference['data_date'],
        'split_factor': {'numerator': factor.numerator, 'denominator': factor.denominator},
        'method': '(końcowa liczba akcji / początkowa liczba akcji po korekcie o splity − 1) × 100',
    })


CALCULATORS = {
    'organic_growth': _organic_growth, 'financial_health': _financial_health,
    'net_share_dilution': _dilution,
}


def analyze(listing, evidence=None, *, as_of):
    """Zwróć wersjonowany dokument dla notowania zwróconego przez select_listing."""
    day = _date(as_of)
    if evidence is not None and (
        not _v1(evidence) or evidence.get('listing') != {key: listing[key] for key in IDENTITY}
        or not isinstance(evidence.get('components'), dict)
        or set(evidence['components']) - WEIGHTS.keys()
    ):
        raise AnalysisError('Pakiet dowodów ma niewłaściwy format lub dotyczy innego notowania.')
    provided = evidence['components'] if evidence is not None else {}
    components = {}
    for key in WEIGHTS:
        payload = provided.get(key, {})
        if not isinstance(payload, dict):
            raise AnalysisError('Komponent dowodów musi być obiektem.')
        component = _component(key, payload, day)
        if key in CALCULATORS:
            CALCULATORS[key](component, payload, day)
        components[key] = component
    scored = [component for component in components.values() if component['points'] is not None]
    assessed = sum(component['assessed_max'] for component in scored)
    maximum = sum(WEIGHTS.values())
    return {
        'document_type': 'dziki_analityk_company_analysis', 'schema_version': 1,
        'as_of': as_of, 'listing': listing, 'components': components,
        'summary': {
            'points': sum(component['points'] for component in scored) if scored else None,
            'assessed_max': assessed, 'max_points': maximum,
            'completeness_pct': 100 * assessed / maximum, 'complete': assessed == maximum,
        },
    }


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('symbol')
    parser.add_argument('--exchange', required=True, choices=tuple(EXCHANGES))
    parser.add_argument('--share-class', default=UNSPECIFIED)
    parser.add_argument('--share-series', default=UNSPECIFIED)
    parser.add_argument('--as-of', default=date.today().isoformat())
    parser.add_argument('--use-evidence', action='store_true', help=f'Wczytaj lokalny plik {EVIDENCE}.')
    parser.add_argument('--save', action='store_true', help=f'Zapisz atomowo do lokalnego pliku {OUTPUT}.')
    args = parser.parse_args(argv)
    try:
        catalogue = _read_optional(_private_path(WORKING))
        listing = select_listing(catalogue, args.symbol, args.exchange,
                                 share_class=args.share_class, share_series=args.share_series)
        evidence = _read_optional(_private_path(EVIDENCE)) if args.use_evidence else None
        if args.use_evidence and evidence is None:
            raise AnalysisError('Nie znaleziono pakietu dowodów.')
        result = analyze(listing, evidence, as_of=args.as_of)
        summary = result['summary']
        points = 'brak oceny' if summary['points'] is None else summary['points']
        print(f"Wynik: {points}. Oceniono maks. {summary['assessed_max']}/{summary['max_points']} pkt. "
              f"Kompletność oceny: {summary['completeness_pct']:g}%.")
        for key, component in result['components'].items():
            earned = 'brak oceny' if component['points'] is None else component['points']
            print(f"{LABELS[key]} — wynik: {earned}, oceniono maks. "
                  f"{component['assessed_max']}/{component['max_points']} pkt. {component['reason']}")
        if args.save:
            with _update_lock(_private_path('dziki_analityk.lock')):
                _save_json(_private_path(OUTPUT), result)
            print(f'Zapisano lokalnie {OUTPUT}.')
        return 0
    except (AnalysisError, LocalError, UniverseError) as error:
        print(error)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        print('Nie udało się odczytać danych, obliczyć analizy lub zapisać wyniku.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
