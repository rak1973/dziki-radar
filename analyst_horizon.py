"""Kwartalny horyzont fiskalny i porównania zweryfikowanych obserwacji."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from fractions import Fraction
import re

from organic_growth import _observation, _period as _organic_period


MEMORY_KINDS = {
    'organic_growth': {'acquisition', 'divestiture', 'structure_change', 'segment_change',
                       'revenue_impact', 'organic_methodology', 'scope_comparability'},
    'contracts_orders': {'acquisition', 'divestiture', 'structure_change', 'segment_change', 'scope_comparability'},
    'scalability': {'acquisition', 'divestiture', 'structure_change', 'segment_change',
                    'revenue_impact', 'scope_comparability'},
    'financial_health': {'acquisition', 'divestiture', 'structure_change', 'revenue_impact', 'scope_comparability'},
    'valuation': {'acquisition', 'divestiture', 'structure_change', 'segment_change',
                  'revenue_impact', 'scope_comparability'},
    'net_share_dilution': {'acquisition', 'divestiture', 'structure_change'},
}


def _day(value):
    try:
        result = date.fromisoformat(value)
        return result if result.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def fiscal_index(label):
    match = re.fullmatch(r'([1-9][0-9]{3})-Q([1-4])', label or '')
    return int(match[1]) * 4 + int(match[2]) - 1 if match else None


def _label(index):
    year, slot = divmod(index, 4)
    return f'{year}-Q{slot + 1}'


def fiscal_horizon(periods, sources, financials, as_of):
    published = defaultdict(set)
    fiscal_numbers = defaultdict(set)
    labels = set()
    for source in sources:
        available = _day(source.get('publication_date'))
        if source.get('forecast') or not available or available > as_of:
            continue
        period = periods.get(source.get('period_id'), {})
        if period.get('duration') != 'quarter':
            continue
        end, index = _day(period.get('period_end')), fiscal_index(period.get('fiscal_quarter'))
        if index is not None and not end:
            labels.add(index)
            hint = _day(source.get('period_end_hint'))
            if (source.get('form') == '10-Q' and source.get('period_source') in ('heading', 'shared_heading')
                    and hint and 0 <= (available - hint).days <= 95):
                published[hint].add(index)
        if end and end <= available:
            published.setdefault(end, set())
            if index is not None:
                published[end].add(index)
    for row in financials:
        end = _day(row.get('date'))
        available = _day(row.get('publication_date') or row.get('retrieved_date'))
        quarter = row.get('period')
        if not available or not end or not end <= available <= as_of or quarter not in ('Q1', 'Q2', 'Q3', 'Q4'):
            continue
        published.setdefault(end, set())
        fiscal_numbers[end].add(int(quarter[-1]))
        index = fiscal_index(f"{row.get('fiscalYear')}-{quarter}")
        if index is not None:
            published[end].add(index)

    anchor = max(published, default=None)
    dates = defaultdict(list)
    estimates = set()
    if anchor:
        for end, indexes in published.items():
            days = (anchor - end).days
            offset = round(days / 91.3125)
            if abs(days - offset * 91.3125) > 25 or not 0 <= offset < 8:
                continue
            if (len(fiscal_numbers[anchor]) == len(fiscal_numbers[end]) == 1
                    and (next(iter(fiscal_numbers[anchor])) - next(iter(fiscal_numbers[end]))) % 4 != offset % 4):
                continue
            dates[offset].append(end)
            estimates.update(index + offset for index in indexes)
    latest = next(iter(estimates)) if len(estimates) == 1 else max(labels, default=None) if not anchor else None
    if latest is not None and fiscal_numbers.get(anchor) and latest % 4 + 1 not in fiscal_numbers[anchor]:
        latest = None

    # Jeśli znamy oba rodzaje dowodów, nowszy, datowany w publikacji kwartał
    # może być opisany wyłącznie etykietą fiskalną. Nie zgadujemy jego daty.
    shift = max(0, max(labels, default=latest or 0) - latest) if latest is not None else 0
    if latest is not None:
        latest += shift
    if shift:
        dates = {offset + shift: ends for offset, ends in dates.items()}
    slots = []
    for offset in range(8):
        choices = dates.get(offset, [])
        end = choices[0].isoformat() if len(choices) == 1 else None
        index = latest - offset if latest is not None else None
        slots.append({'offset': offset, 'window': 'current' if offset < 4 else 'comparison',
                      'fiscal_quarter': _label(index) if index is not None else None,
                      'period_end': end, 'published': bool(end or index in labels), 'period_ids': []})

    def locate(hint):
        duration, end, label = (hint.get(key) for key in ('duration', 'period_end', 'fiscal_quarter'))
        for slot in slots:
            if duration == 'quarter' and label and slot['fiscal_quarter'] and label != slot['fiscal_quarter']:
                continue
            if end and slot['period_end'] and end == slot['period_end']:
                return slot['offset']
            if (duration == 'quarter' and label and label == slot['fiscal_quarter']
                    and (not end or not slot['period_end'])):
                return slot['offset']
        return None

    for key, hint in periods.items():
        offset = locate(hint)
        if offset is not None:
            slots[offset]['period_ids'].append(key)
    return {'quarters': slots}, locate


def select_memory(entries, criterion, horizon, references, limit):
    dates = [_day(slot['period_end']) for slot in horizon['quarters']]
    start = min((day for day in dates if day), default=None)
    if start:
        comparison = horizon['quarters'][7]
        # Przy luce najstarsza zaobserwowana data może należeć do środka okna.
        start = _day(comparison['period_end']) or start
    text = ' '.join(source['text'] for source in references).casefold()
    linked = {entry['details']['transaction_subject'].casefold() for entry in entries
              if entry['kind'] == 'revenue_impact' and entry['details'].get('transaction_subject')
              and _day(entry['details'].get('period', {}).get('end'))
              and (start is None or _day(entry['details']['period']['end']) >= start)}
    relevant = []
    for entry in entries:
        if entry['status'] == 'rejected' or entry['kind'] not in MEMORY_KINDS[criterion]:
            continue
        details = entry['details']
        name = details.get('counterparty_or_business') or entry['subject']
        mentioned = (len(name) >= 3 and name.casefold() in text
                     or entry['subject'].casefold() in linked or name.casefold() in linked)
        extent = (details.get('period', {}).get('end') or details.get('current', {}).get('end')
                  or details.get('effective_until') or details.get('deconsolidation_on')
                  or details.get('consolidation_on') or details.get('closed_on')
                  or details.get('announced_on') or details.get('effective_from'))
        ongoing = entry['kind'] in ('organic_methodology', 'structure_change', 'segment_change') and not details.get('effective_until')
        if mentioned or ongoing or not start or not extent or (_day(extent) and _day(extent) >= start):
            relevant.append((mentioned, entry))
    cap = 12 if limit is None else limit
    ordered = sorted(relevant, key=lambda pair: (pair[0], pair[1]['knowledge_date'], pair[1]['id']), reverse=True)
    return [entry for _, entry in ordered[:cap]]


RATE = re.compile(r'[+−-]?[0-9]+(?:[.,][0-9]+)?\s*%')


def percentage(literal):
    if not isinstance(literal, str) or not RATE.fullmatch(literal):
        return None
    return Fraction(Decimal(literal[:-1].strip().replace('−', '-').replace(',', '.')))


def direction(values):
    changes = {int(later > earlier) - int(later < earlier) for earlier, later in zip(values, values[1:])}
    return (
        'increasing' if changes == {1} else 'decreasing' if changes == {-1} else
        'flat' if changes == {0} else 'mixed' if changes else 'undetermined'
    )


def compare_verified_growth(packet, horizon, as_of):
    """Porównaj sąsiadujące kwartały z ręcznie zweryfikowanego pakietu organicznego."""
    slots = {row['period_end']: row['offset'] for row in horizon['quarters']
             if row['period_end'] and row['window'] == 'current'}
    values = {}
    disputed = set()
    for entry in packet.get('quarters', ()):
        observation = entry.get('observation') or {}
        date_end = entry.get('end')
        window = _organic_period(entry)
        review = observation.get('verification', {})
        if (date_end not in slots or not window or observation.get('scope') != 'company'
                or review.get('status') != 'user_verified' or not review.get('scope_excerpt')):
            continue
        parsed, _ = _observation(observation, window, as_of)
        if parsed:
            value, metadata = parsed
            # Wyjaśnienia opisują poszczególne transakcje. Podstawę określa
            # wspólna definicja, waluta i sposób traktowania korekt.
            basis = metadata['basis']
            signature = (metadata['method'], basis['definition'], basis['currency'],
                         tuple((key, item['treatment']) for key, item in basis['adjustments'].items()))
            slot = slots[date_end]
            row = (date_end, value, signature, window, review.get('document_sha256'),
                   _organic_period(metadata['previous']))
            if slot in values and values[slot] != row:
                disputed.add(slot)
            values[slot] = row
    comparisons = []
    for old in (3, 2, 1):
        if old not in values or old - 1 not in values or {old, old - 1} & disputed:
            continue
        earlier, later = values[old], values[old - 1]
        if (earlier[2] != later[2] or (later[3][0] - earlier[3][1]).days != 1
                or (later[5][0] - earlier[5][1]).days != 1):
            continue
        comparisons.append({'from': earlier[0], 'to': later[0], 'unit': 'percentage_points',
                            'change_pp': float(later[1] - earlier[1]), 'direction': direction([earlier[1], later[1]]),
                            'from_document_sha256': earlier[4], 'to_document_sha256': later[4]})
    return comparisons
