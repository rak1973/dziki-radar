"""Analiza offline lokalnego raportu rozbieżności PAUMOTU."""

import json
import re
from collections import Counter, defaultdict

from paumotu_universe import DIAGNOSTICS, EXCHANGES, UniverseError, _private_path, _save_json, _symbol


OUTPUT = 'paumotu_universe_resolution.json'
ABSENT = 'reference_ticker_absent_from_fmp'
UNUSABLE = 'reference_ticker_without_usable_fmp'
DIFFERENCE = 'source_classification_difference'
EXCLUDED_TYPES = {
    'fundusz_zamkniety', 'etf', 'warrant', 'kwit_depozytowy',
    'prawo', 'jednostka_pakietowa', 'dlug_lub_etn',
}
TYPES = (
    ('etf', r'\betfs?\b|\bexchange[ -]traded fund\b'),
    ('warrant', r'\bwarrants?\b'),
    ('prawo', r'\b(?:subscription rights?|rights? to (?:purchase|subscribe)|rights? exercisable)\b|\brights?$'),
    ('jednostka_pakietowa', r'\bunits?\b.*\b(?:consisting of|warrants?|rights?)\b|\bunits?$'),
    ('kwit_depozytowy', r'\b(?:deposit[ao]ry (?:shares?|receipts?)|adrs?|adss?)\b'),
    ('dlug_lub_etn', r'\b(?:etns?|exchange[ -]traded notes?|senior notes?|subordinated notes?|'
                     r'notes? due|bonds? due|debentures?|debt securities)\b'),
    ('fundusz_zamkniety', r'\bclosed[ -]end (?:fund|investment company)\b'),
    ('akcja_uprzywilejowana', r'\b(?:preferred|preference) (?:stock|shares?)\b|\bpfd\b'),
    ('reit', r'\breit\b|\breal estate investment trust\b'),
    ('bdc', r'\bbdc\b|\bbusiness development company\b'),
    ('akcja_zwykla', r'\b(?:common|ordinary|voting|non[ -]voting|subordinate voting) (?:stock|shares?)\b'),
)
RULES = [(kind, re.compile(pattern, re.I)) for kind, pattern in TYPES]
LEGAL_SUFFIX = re.compile(r'\b(?:incorporated|inc|corp(?:oration)?|plc|limited|ltd|llc)\b\.?', re.I)
REFERENCE_FIELDS = ('ticker', 'name', 'exchange', 'normalized_aliases', 'share_type', 'share_class', 'share_series')
FMP_FIELDS = ('ticker', 'company_name', 'security_name', 'exchange', 'exchange_short_name',
              'normalized_ticker', 'share_class', 'share_series', 'is_etf', 'is_fund', 'is_active')
MISSING_LABELS = {
    'konflikt_aliasu': 'niejednoznaczny alias',
    'slad_w_innej_gieldzie': 'ticker widoczny przy innej giełdzie',
    'slad_wariantu_tickera': 'możliwy wariant zapisu tickera',
    'wiersz_bez_prawidlowych_flag': 'wiersz z nieużytecznymi flagami',
    'zaobserwowany_wiersz_bez_dopasowania': 'wiersz bez użytecznego dopasowania',
    'brak_sladu_w_raporcie': 'brak śladu w raporcie',
}


def _reference_type(reference):
    name = reference.get('name') or ''
    # Część po nazwie emitenta opisuje papier, np. warrant na akcję REIT.
    suffix = LEGAL_SUFFIX.search(name)
    description = name.split(' - ', 1)[1] if ' - ' in name else name[suffix.end():] if suffix else name
    # Gdy opis wymienia kilka papierów (np. jednostka zawierająca warrant),
    # pierwsza wzmianka określa przedmiot notowania.
    derivative = []
    for kind, rule in RULES:
        if kind in EXCLUDED_TYPES - {'fundusz_zamkniety'}:
            match = rule.search(description)
            if match:
                derivative.append((match.start(), kind))
    if derivative:
        return min(derivative)[1], 'opis_instrumentu_nasdaq'
    for kind, rule in RULES:
        if kind in EXCLUDED_TYPES - {'fundusz_zamkniety'}:
            continue
        scope = name if kind in ('fundusz_zamkniety', 'reit', 'bdc') else description
        if rule.search(scope):
            return kind, 'opis_instrumentu_nasdaq'
    if reference.get('share_type') == 'preferred':
        return 'akcja_uprzywilejowana', 'typ_nasdaq'
    if reference.get('share_type') == 'equity':
        return 'sygnal_akcji', 'typ_nasdaq'
    if reference.get('share_type') == 'excluded':
        return 'inny_wykluczony', 'typ_nasdaq'
    return 'nieustalony', 'brak_jednoznacznego_opisu'


def _market(row):
    for field in ('exchange_short_name', 'exchange'):
        value = row.get(field)
        if isinstance(value, str):
            canonical = value.strip().upper()
            for code, aliases in EXCHANGES.items():
                if canonical in aliases:
                    return code
    return None


def _strings(row, fields):
    return {field: row[field] for field in fields if isinstance(row.get(field), str)}


def _project(rows, fields):
    projected = []
    for row in rows:
        item = _strings(row, fields)
        if 'normalized_aliases' in fields:
            item['normalized_aliases'] = [alias for alias in row.get('normalized_aliases', [])
                                          if isinstance(alias, str)]
        for flag in ('is_etf', 'is_fund', 'is_active'):
            if flag in fields and isinstance(row.get(flag), bool):
                item[flag] = row[flag]
        projected.append(item)
    return projected


def _read_events(report):
    if (not isinstance(report, dict) or type(report.get('schema_version')) is not int
            or report['schema_version'] != 1 or type(report.get('coverage_complete')) is not bool
            or not isinstance(report.get('generated_at'), str) or not isinstance(report.get('discrepancies'), list)):
        raise UniverseError('Raport diagnostyczny PAUMOTU ma nieobsługiwany format.')
    for raw in report['discrepancies']:
        if (not isinstance(raw, dict) or raw.get('exchange') not in tuple(EXCHANGES)
                or not isinstance(raw.get('reason'), str)):
            raise UniverseError('Raport zawiera nieprawidłowy wpis rozbieżności.')
        for name in ('nasdaq_trader', 'fmp', 'ticker_hints'):
            rows = raw.get(name, [])
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise UniverseError('Raport zawiera nieprawidłowy wykaz źródeł.')
            if name != 'fmp' and any(not isinstance(row.get('normalized_aliases', []), list) for row in rows):
                raise UniverseError('Raport zawiera nieprawidłowy wykaz aliasów.')
        differing = raw.get('differing_fields', [])
        if not isinstance(differing, list):
            raise UniverseError('Raport zawiera nieprawidłowy wykaz różniących się pól.')
        yield {
            'exchange': raw['exchange'], 'reason': raw['reason'],
            'nasdaq_trader': _project(raw.get('nasdaq_trader', []), REFERENCE_FIELDS),
            'fmp': _project(raw.get('fmp', []), FMP_FIELDS),
            'ticker_hints': _project(raw.get('ticker_hints', []),
                                     FMP_FIELDS if raw['reason'] in (ABSENT, UNUSABLE, 'unclassified_reference_instrument')
                                     else REFERENCE_FIELDS),
            'differing_fields': [field for field in differing if isinstance(field, str)],
            **_strings(raw, ('excluded_by', 'normalized_ticker')),
        }


def _ticker_keys(reference):
    return {_symbol(value) for value in [reference.get('ticker'), *reference.get('normalized_aliases', [])]
            if _symbol(value)}


def _missing_signal(event, cross_market, ambiguous):
    keys = set().union(*(_ticker_keys(row) for row in event['nasdaq_trader']))
    other = sorted({market for key in keys for market in cross_market.get(key, set())
                    if market != event['exchange']})
    if any((event['exchange'], key) in ambiguous for key in keys):
        return 'konflikt_aliasu', other
    if other:
        return 'slad_w_innej_gieldzie', other
    if event['ticker_hints']:
        return 'slad_wariantu_tickera', other
    if event['fmp']:
        if any(row.get('is_active') is not True or row.get('is_etf') is not False
               or row.get('is_fund') is not False for row in event['fmp']):
            return 'wiersz_bez_prawidlowych_flag', other
        return 'zaobserwowany_wiersz_bez_dopasowania', other
    return 'brak_sladu_w_raporcie', other


def analyze(report):
    events = list(_read_events(report))
    venues = defaultdict(set)
    ambiguous = set()
    for event in events:
        for record in event['fmp']:
            key = _symbol(record.get('ticker'))
            venue = _market(record)
            if key and venue:
                venues[key].add(venue)
        if event['reason'] == 'ambiguous_normalized_alias':
            for record in event['nasdaq_trader']:
                ambiguous.update((event['exchange'], key) for key in _ticker_keys(record))

    totals = Counter()
    types = Counter()
    causes = Counter()
    missing_types = Counter()
    missing_causes = Counter()
    unusable_causes = Counter()
    classification_sides = Counter()
    fmp_exclusions = Counter()
    per_venue = defaultdict(Counter)
    results = []
    for event in events:
        reason = event['reason']
        references = event['nasdaq_trader']
        fmp = event['fmp']
        kind, basis = _reference_type(references[0]) if len(references) == 1 else (
            'nieustalony', 'brak_jednoznacznego_rekordu_nasdaq'
        )
        disposition = 'wymaga_weryfikacji'
        next_step = 'Sprawdź dane identyfikacyjne i dokumenty emitenta.'
        extra = {}
        if reason in (ABSENT, UNUSABLE):
            signal, other = _missing_signal(event, venues, ambiguous)
            (missing_causes if reason == ABSENT else unusable_causes)[signal] += 1
            if reason == ABSENT:
                missing_types[kind] += 1
            extra = {'slad_braku': signal, 'inne_gieldy_w_raporcie': other,
                     'przyczyna_niepotwierdzona': True}
            next_step = 'Sprawdź symbol, klasę, status notowania i pokrycie screenera. Ślad nie potwierdza przyczyny braku.'
        elif reason == 'duplicate_fmp_listing':
            disposition = 'rozstrzygniety'
            next_step = 'Zarejestrowano zgodny duplikat; zachowaj odrębne klasy akcji.'
        elif reason in (DIFFERENCE, 'unclassified_reference_instrument'):
            if kind in EXCLUDED_TYPES:
                disposition = 'rozstrzygniety'
                next_step = 'Opis giełdowy wskazuje rodzaj instrumentu poza zakresem katalogu.'
            elif kind in ('reit', 'bdc') and not any(row.get('is_etf') is True for row in fmp):
                disposition = 'rozstrzygniety'
                next_step = 'Opis giełdowy wskazuje REIT lub BDC. Zachowaj jako kandydata do oceny katalogowej.'
            elif any(row.get('is_fund') is True for row in fmp):
                next_step = 'Zweryfikuj formę prawną i typ instrumentu. Sama flaga isFund nie rozstrzyga wykluczenia.'
            if reason == DIFFERENCE:
                side = event.get('excluded_by')
                classification_sides[side if side in ('fmp_flags', 'nasdaq_trader_type') else 'nieznane'] += 1
                if side == 'fmp_flags':
                    original = references[0].get('share_type') if len(references) == 1 else None
                    fmp_exclusions[original if original in ('equity', 'preferred', 'unknown', 'excluded') else 'nieznany'] += 1
                    if original == 'equity' and any(row.get('is_fund') is True and row.get('is_etf') is False for row in fmp):
                        totals['equity_fmp_fund_bez_etf'] += 1
        totals['zdarzenia'] += 1
        totals[disposition] += 1
        types[kind] += 1
        causes[reason] += 1
        per_venue[event['exchange']][disposition] += 1
        results.append({**event, 'typ': kind, 'podstawa_typu': basis, 'status_analizy': disposition,
                        'zalecana_weryfikacja': next_step, **extra})

    return {
        'schema_version': 1, 'data_raportu_zrodlowego': report['generated_at'],
        'coverage_complete_z_raportu': report['coverage_complete'],
        'uzgodnione_notowania_z_raportu': report.get('listing_count')
        if type(report.get('listing_count')) is int and report['listing_count'] >= 0 else None,
        'podsumowanie': {
            'zdarzenia': totals['zdarzenia'], 'rozstrzygniete': totals['rozstrzygniety'],
            'wymagaja_weryfikacji': totals['wymaga_weryfikacji'],
            'wedlug_gieldy': dict(per_venue), 'wedlug_typu': dict(types), 'wedlug_przyczyny': dict(causes),
            'roznice_wedlug_zrodla_wykluczenia': dict(classification_sides),
            'wykluczenia_fmp_wedlug_pierwotnego_typu': dict(fmp_exclusions),
            'equity_oznaczone_przez_fmp_jako_fundusz_bez_etf': totals['equity_fmp_fund_bez_etf'],
            'brak_tickera_wedlug_sladu': dict(missing_causes), 'brak_tickera_wedlug_typu': dict(missing_types),
            'nieuzyteczne_dopasowanie_wedlug_sladu': dict(unusable_causes),
        },
        'zdarzenia': results,
    }


def _show(result):
    stats = result['podsumowanie']
    print(f"Zdarzenia: {stats['zdarzenia']}. Rozstrzygnięte analitycznie: {stats['rozstrzygniete']}. "
          f"Do weryfikacji: {stats['wymagaja_weryfikacji']}.")
    differences = stats['roznice_wedlug_zrodla_wykluczenia']
    print(f"Różnice klasyfikacji według źródła wykluczenia: FMP {differences.get('fmp_flags', 0)}, "
          f"Nasdaq Trader {differences.get('nasdaq_trader_type', 0)}.")
    print("Zdarzenia equity z isFund=true i isEtf=false:",
          stats['equity_oznaczone_przez_fmp_jako_fundusz_bez_etf'])
    print("Braki tickerów w FMP według dostępnych śladów:")
    for reason, count in sorted(stats['brak_tickera_wedlug_sladu'].items()):
        print(f"  {MISSING_LABELS[reason]}: {count}")
    print("Kontrola kompletności zachowana. Szczegóły zapisano w prywatnym pliku analizy.")


def main():
    try:
        source = _private_path(DIAGNOSTICS)
        output = _private_path(OUTPUT)
        with source.open('r', encoding='utf-8') as handle:
            report = json.load(handle)
        result = analyze(report)
        _save_json(output, result)
    except (OSError, ValueError, UnicodeError, KeyError, UniverseError):
        print('Nie zapisano analizy. Sprawdź obecność i format prywatnego raportu diagnostycznego PAUMOTU.')
        return 1
    _show(result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
