"""Ranking fragmentów do ręcznej weryfikacji, bez interpretacji punktowej."""

from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from decimal import Decimal
import re

from document_context import COMPANY as DOCUMENT_COMPANY, REGION as DOCUMENT_REGION, SEGMENT as DOCUMENT_SEGMENT, scope_at


TERMS = {
    'organic': r'\b(?:organic\s+(?:(?:net\s+)?revenues?|sales|growth)|(?:revenues?|sales)\s+growth\s+on\s+an\s+organic\s+basis)\b',
    'comparable': r'\b(?:like.for.like|comparable\s+(?:net\s+)?(?:sales|revenues?)|constant.currency)\b',
    'acquisitions': r'\b(?:acquisitions?|acquired (?:business|companies)|mergers?)\b',
    'divestitures': r'\b(?:divestitures?|disposals?|sale of (?:a |the )?business)\b',
    'currency': r'\b(?:foreign exchange|exchange rates?|currency|fx)\b',
}
PATTERN = re.compile('|'.join(f'(?P<{key}>{pattern})' for key, pattern in TERMS.items()), re.I)
PERCENT = re.compile(r'(?<![\w.,])[+−-]?[0-9]+(?:[.,][0-9]+)?(?=\s*%)')
QUARTER = re.compile(r'\b(?:Q[1-4]|(?:first|second|third|fourth) quarter|quarter(?:ly)?|three months)\b', re.I)
ANNUAL = re.compile(r'\b(?:full[ -]year|fiscal year|year ended|annual|FY(?:[ -]?20[0-9]{2})?)\b', re.I)
TTM = re.compile(r'\b(?:(?:(?:trailing|last|rolling)[ -]+)?(?:twelve|12)[ -]+months?|TTM)\b', re.I)
HALF = re.compile(r'\b(?:six|6)[ -]+months?|\b(?:first half|half[ -]year)\b', re.I)
NINE = re.compile(r'\b(?:nine|9)[ -]+months?\b', re.I)
YTD = re.compile(r'\b(?:year[ -]to[ -]date|YTD)\b', re.I)
FORECAST = re.compile(r'\b(?:outlook|guidance|forecast\w*|project(?:s|ed|ing|ion[s]?)?|reaffirm\w*|expects?|target(?:s|ed)?|anticipates?)\b', re.I)
SEGMENT = re.compile(r'\b(?:segments?|regions?|geographic|business unit|division|North America|Latin America|Europe|Asia Pacific|Argentina)\b', re.I)
COMPANY = re.compile(r'\b(?:consolidated|total company|company[ -]wide|enterprise[ -]wide|group[ -]wide|entire company)\b', re.I)
RECONCILE = re.compile(r'\b(?:reconcil\w*|adjust(?:ed|ments?)|exclud\w*|constant.currency|define[ds]?|defined\s+as|calculated|as reported)\b', re.I)
YOY = re.compile(r'\b(?:year[ -]over[ -]year|year[ -]on[ -]year|prior[ -]year|previous year|year earlier|yoy|versus|compared (?:to|with))\b', re.I)
MONEY = re.compile(r'(?:\$\s*|\b(?:USD|EUR|GBP)\s+)\d[\d,.]*|\b\d[\d,.]*\s+(?:million|billion)\b', re.I)
MONTHS = 'january february march april may june july august september october november december'.split()
QUARTER_LABEL = re.compile(
    r'\b(?:Q([1-4])|((?:first|second|third|fourth))\s+quarter)\s*(?:(?:of|FY)\s*)?(20[0-9]{2})\b'
    r'|\b(20[0-9]{2})\s+Q([1-4])\b', re.I)
DEFINITION = re.compile(r'\b(?:defined as|defines?|refers to|represents|is calculated|means|we calculate|definition)\b', re.I)
SIDE_THRESHOLD = re.compile(r'\b(?:pricing|price increases?|price adjustments?)\b[^;.!?]{0,80}?'
                            r'\b(?:exceed\w*|above|more than|threshold(?: of)?|greater than)\b'
                            r'\s*([0-9]+(?:[.,][0-9]+)?)\s*%', re.I)
REGION = re.compile(r'\b(?:Argentina|North America|Latin America|Europe|Asia Pacific)\b', re.I)
RATE_VALUE = r'(?P<value>[+−-]?[0-9]+(?:[.,][0-9]+)?)\s*%'
RATE_LINK = re.compile(r"^\s*(?:growth\s*)?(?:\(growth\)\s*)?"
                       r"(?:(?:increased|grew|rose|advanced|declined|decreased|fell|was|were|up|down|of)\s*)?"
                       r"(?:by\s*)?(?:[:=]\s*)?" + RATE_VALUE, re.I)
REVERSE_RATE = re.compile(RATE_VALUE + r"\s+(?:increase|growth|decrease|decline)\s+in\s*$", re.I)
DATE = re.compile(r'\b(?:\d{4}-\d{2}-\d{2}|(?:' + '|'.join(MONTHS) + r') \d{1,2},? \d{4})\b', re.I)


def _literal_date(text):
    try:
        if '-' in text:
            return date.fromisoformat(text)
        month, day, year = text.lower().replace(',', '').split()
        return date(int(year), MONTHS.index(month) + 1, int(day))
    except ValueError:
        return None


def _period(excerpt):
    durations = [key for key, pattern in (
        ('quarter', QUARTER), ('annual', ANNUAL), ('ttm', TTM), ('six_months', HALF),
        ('nine_months', NINE), ('ytd', YTD),
    ) if pattern.search(excerpt)]
    if 'ttm' in durations and re.search(r'\byear ended\b', excerpt, re.I):
        durations.remove('annual')
    duration = durations[0] if len(durations) == 1 else 'unknown'
    matches = list(DATE.finditer(excerpt))
    # A date belongs to a result only when the text itself ties it to a period end.
    anchored = [match for match in matches
                if re.search(r'\b(?:quarter|year|months|period)\s+end(?:ed|ing)\s+(?:on\s+)?$',
                             excerpt[max(0, match.start() - 55):match.start()], re.I)]
    dates = [_literal_date(match[0]) for match in matches]
    explicit = None
    if duration != 'unknown' and anchored and all(dates):
        if len(dates) == 1:
            explicit = dates[0].isoformat()
        elif (len(dates) == 2 and anchored[0] == matches[0]
              and YOY.search(excerpt[matches[0].end():matches[1].start()])
              and 350 <= (dates[0] - dates[1]).days <= 380):
            explicit = dates[0].isoformat()
    return duration, explicit


def _percentages(excerpt):
    values = (Decimal(value.replace('−', '-').replace(',', '.')) for value in PERCENT.findall(excerpt))
    return list(dict.fromkeys(format(value, 'f').rstrip('0').rstrip('.') if value.as_tuple().exponent < 0
                              else format(value, 'f') for value in values))


def _quarter_label(text):
    labels = set()
    for digit, ordinal, year, reverse_year, reverse_digit in QUARTER_LABEL.findall(text):
        quarter = digit or reverse_digit or ('first', 'second', 'third', 'fourth').index(ordinal.lower()) + 1
        labels.add(f'{year or reverse_year}-Q{quarter}')
    return next(iter(labels)) if len(labels) == 1 else None


def _linked_rates(excerpt):
    rates = []
    for metric in PATTERN.finditer(excerpt):
        if metric.lastgroup != 'organic':
            continue
        after = RATE_LINK.match(excerpt[metric.end():])
        before = REVERSE_RATE.search(excerpt[:metric.start()])
        for match in (after, before):
            if match:
                value = _percentages(match[0])[0]
                if not value.startswith('-') and re.search(r'\b(?:declined|decreased|fell|down|decline|decrease)\b', match[0], re.I):
                    value = '-' + value if Decimal(value) else value
                rates.append(value)
    return list(dict.fromkeys(rates))


def _features(excerpt, kinds, headings, neighbors, table_value, prior_statement):
    context = ' '.join(headings)
    duration, period_end = _period(excerpt)
    label = _quarter_label(excerpt) if duration == 'quarter' else None
    period_source = 'quote' if period_end or label else None
    if not any(pattern.search(excerpt) for pattern in (QUARTER, ANNUAL, TTM, HALF, NINE, YTD)):
        for heading in reversed(headings):
            other_duration, end = _period(heading)
            if other_duration != 'unknown':
                duration, period_end = other_duration, end
                label = _quarter_label(heading) if duration == 'quarter' else None
                period_source = 'heading' if period_end or label else None
                break
        if duration == 'unknown' and prior_statement and not (FORECAST.search(prior_statement)
                                                               or SEGMENT.search(prior_statement)):
            preceding_duration, preceding_end = _period(prior_statement)
            preceding_label = _quarter_label(prior_statement) if preceding_duration == 'quarter' else None
            if preceding_end or preceding_label:
                duration, period_end, label = preceding_duration, preceding_end, preceding_label
                period_source = 'previous_sentence'
    forecast = bool(FORECAST.search(excerpt) or FORECAST.search(context))
    segment = bool(SEGMENT.search(excerpt) or SEGMENT.search(context))
    scope = 'segment' if segment else 'company' if COMPANY.search(excerpt + ' ' + context) else 'unknown'
    organic = 'organic' in kinds
    comparable = 'comparable' in kinds
    reconciliation = bool(RECONCILE.search(excerpt) or RECONCILE.search(context))
    definition = bool(DEFINITION.search(excerpt) or DEFINITION.search(context))
    threshold = SIDE_THRESHOLD.search(excerpt)
    rates = _linked_rates(table_value if table_value is not None else excerpt)
    if forecast:
        content = 'forecast'
    elif definition or threshold:
        content = 'methodology'
    elif rates:
        content = 'actual_result'
    elif reconciliation:
        content = 'reconciliation'
    else:
        content = 'peripheral'
    ttm = None
    if duration in ('annual', 'ttm') and not forecast and not segment and not threshold and not definition:
        if (organic or comparable) and reconciliation and len(MONEY.findall(excerpt)) >= 2:
            ttm = 'comparable_revenue_candidate'
        elif rates:
            ttm = 'reported_rate_candidate'
    comparison = bool(YOY.search(excerpt))
    rank = ({'actual_result': 85, 'reconciliation': 24, 'methodology': 12, 'forecast': -10, 'peripheral': 0}[content]
            + 22 * (scope == 'company') - 25 * segment + 7 * comparison + 8 * bool(period_end or label)
            + 9 * bool(ttm) + 2 * len(set(kinds) - {'organic', 'comparable'}))
    category = 'forecast' if forecast else 'segment' if segment else duration
    return {'rank': rank, 'scope': scope, 'category': category, 'duration': duration,
            'period_end': period_end, 'fiscal_quarter': label, 'period_source': period_source, 'percentages': rates,
            'context_percentages': _percentages(excerpt), 'content_type': content, 'threshold': threshold[1].replace(',', '.') if threshold else None,
            'context': {'headings': headings, **neighbors}, 'reconciliation': reconciliation, 'ttm_candidate': ttm,
            'ttm_comparability': 'requires_review' if ttm else None}



def _period_evidence(text):
    duration, end = _period(text)
    label = _quarter_label(text) if duration == 'quarter' else None
    return {'duration': duration, **({'period_end': end} if end else {}),
            **({'fiscal_quarter': label} if label else {})}


def _located(text, block, offset=0, *, column=None):
    locator = {**block['locator'], 'start': offset, 'end': offset + len(text)}
    direct = {'text': text, **locator}
    headings = block.get('heading_basis', [])
    label = block.get('label', '') if column is not None else ''
    scope_origin = None
    for basis in [({'text': label, **block['locator'], 'column': 1} if label else direct), *reversed(headings)]:
        scope = scope_at(basis['text'])
        if scope != 'unknown' or any(pattern.search(basis['text']) for pattern in (
            DOCUMENT_COMPANY, DOCUMENT_REGION, DOCUMENT_SEGMENT,
        )):
            scope_origin = basis
            break
    scope = scope_at(scope_origin['text']) if scope_origin else 'unknown'
    period, period_basis, period_source = {'duration': 'unknown'}, [], None
    if column is not None:
        locator.update(column=column + 2, coordinate='cell_text', start=0, end=len(text))
        inputs = block['column_basis'][column]
        period = _period_evidence(' '.join(dict.fromkeys(item['text'] for item in inputs)))
        period_basis, period_source = inputs, 'column_header'
    elif not block.get('unmapped_table'):
        period = _period_evidence(text)
        if period.get('period_end') or period.get('fiscal_quarter'):
            period_basis, period_source = [direct], 'quote'
        elif not any(regex.search(text) for regex in (DATE, QUARTER, ANNUAL, TTM, HALF, NINE, YTD)):
            supported = [(hint, heading) for heading in headings if (
                (hint := _period_evidence(heading['text'])).get('period_end') or hint.get('fiscal_quarter')
            )]
            if supported and all(hint == supported[-1][0] for hint, _ in supported):
                period, basis = supported[-1]
                period_basis, period_source = [basis], 'heading'
    forecast_basis = next((basis for basis in [direct, *reversed(headings)] if FORECAST.search(basis['text'])), None)
    if not (period.get('period_end') or period.get('fiscal_quarter')):
        period_basis, period_source = [], None
    return {'text': text, 'locator': locator, 'period': period, 'period_basis': period_basis,
            'row_label': label or None, 'period_source': period_source,
            'scope': scope, 'scope_basis': scope_origin, 'forecast': bool(forecast_basis),
            'forecast_basis': forecast_basis}

def candidate_fragments(passages):
    result = []
    seen = set()
    blocks = [block if isinstance(block, dict) else {'text': block} for block in passages]
    for block_index, block in enumerate(blocks):
        text = ' '.join(block['text'].split())
        statements = ([text] if block.get('columns') else re.split(r'(?<=[.!?])\s+(?=[A-Z]|\d)|;\s+', text))
        positions = []
        cursor = 0
        for statement in statements:
            position = text.find(statement, cursor)
            positions.append(position)
            cursor = position + len(statement)
        for index, passage in enumerate(statements):
            matches = list(PATTERN.finditer(passage))
            if not matches:
                continue
            excerpts = [passage] if len(passage) <= 900 else [
                passage[max(0, m.start() - 170):m.end() + 230].strip() for m in matches
            ]
            neighbors = {key: statements[pos] for key, pos in (('before', index - 1), ('after', index + 1))
                         if 0 <= pos < len(statements) and len(statements[pos]) <= 900}
            positions_of_neighbors = {key: (block, positions[index - 1 if key == 'before' else index + 1])
                                      for key in neighbors}
            prior_statement = neighbors.get('before')
            for key, adjacent in (('before', block_index - 1), ('after', block_index + 1)):
                if key not in neighbors and 0 <= adjacent < len(blocks):
                    other = blocks[adjacent]
                    other_text = ' '.join(other['text'].split())
                    if (other_text and len(other_text) <= 900 and not block.get('columns') and not other.get('columns')
                            and block.get('headings') == other.get('headings')):
                        neighbors[key] = other_text
                        positions_of_neighbors[key] = (other, 0)
            for excerpt in excerpts:
                columns = block.get('columns') or [(None, None)]
                for column, (heading, value) in enumerate(columns):
                    headings = [*block.get('headings', ()), *([heading] if heading else [])]
                    key = excerpt, tuple(headings), value, block.get('locator', {}).get('block'), positions[index]
                    if key in seen:
                        continue
                    seen.add(key)
                    kinds = list(dict.fromkeys(match.lastgroup for match in PATTERN.finditer(excerpt)))
                    focus = f"{block['label']} {value}" if value else None
                    features = _features(excerpt, kinds, headings, neighbors, focus, prior_statement)
                    if block.get('locator'):
                        cell = column if block.get('column_basis') and value else None
                        quote = value if cell is not None else excerpt
                        offset = positions[index] + passage.find(excerpt)
                        located = _located(quote, block, offset, column=cell)
                        contexts = {role: _located(neighbor, other, start)
                                    for role, neighbor in neighbors.items()
                                    for other, start in [positions_of_neighbors[role]]
                                    if other.get('locator')}
                        features['source_map'] = {'excerpt': located, **contexts}
                        period = located['period']
                        scope = 'segment' if located['scope'] == 'region' else located['scope']
                        category = ('forecast' if located['forecast'] else 'segment' if scope == 'segment'
                                    else period['duration'])
                        features.update(period_end=period.get('period_end'), fiscal_quarter=period.get('fiscal_quarter'),
                                        duration=period['duration'], scope=scope, category=category)
                        if located['forecast']:
                            features.update(content_type='forecast', ttm_candidate=None, ttm_comparability=None)
                    result.append({'kind': kinds[0], 'kinds': kinds, 'excerpt': excerpt,
                                   'status': 'requires_review', **features})

    return sorted(result, key=lambda row: -row['rank'])


def _cluster_key(row):
    if row['threshold'] and (region := REGION.search(row['excerpt'])):
        return 'threshold', region[0].lower(), Decimal(row['threshold'])
    return None


def rank_documents(documents):
    unique = {}
    similar = defaultdict(list)
    for doc in documents:
        for candidate in doc['candidates']:
            source = {'document_id': doc['id'], **{key: doc[key] for key in
                      ('url', 'source', 'publication_date', 'period_end_hint')},
                      'excerpt': candidate['excerpt'], 'context': candidate['context']}
            if 'source_map' in candidate:
                source['source_map'] = candidate['source_map']
            signature = (candidate['excerpt'], candidate['scope'], candidate['content_type'],
                         candidate['category'], candidate['period_end'],
                         candidate['fiscal_quarter'], tuple(candidate['percentages']))
            group_key = _cluster_key(candidate)
            row = unique.get(signature)
            if row is None and group_key and similar[group_key]:
                row = similar[group_key][0]
            if row is None and candidate['content_type'] in ('methodology', 'reconciliation'):
                comparison_key = (candidate['content_type'], candidate['category'], tuple(candidate['kinds']),
                                  tuple(candidate['context_percentages']))
                peers = similar[comparison_key]
                row = next((existing for existing in peers
                            if SequenceMatcher(None, candidate['excerpt'].lower(),
                                               existing['excerpt'].lower()).ratio() >= .88), None)
                if row is None:
                    peers.append(candidate | {'sources': []})
                    row = peers[-1]
            if row is None:
                row = candidate | {'sources': []}
            unique[signature] = row
            if group_key and not similar[group_key]:
                similar[group_key].append(row)
            if source not in row['sources']:
                row['sources'].append(source)

    representative = {id(row): row for row in unique.values()}.values()
    groups = defaultdict(list)
    for row in representative:
        if (row['scope'] == 'company' and (row['period_end'] or row['fiscal_quarter'])
                and row['content_type'] == 'actual_result' and len(row['percentages']) == 1):
            organic = next(match[0].lower() for match in PATTERN.finditer(row['excerpt'])
                           if match.lastgroup == 'organic')
            groups[row['category'], row['period_end'] or row['fiscal_quarter'], ' '.join(organic.split())].append(row)
    for group in groups.values():
        document_ids = {source['document_id'] for row in group for source in row['sources']}
        if len(document_ids) > 1 and len({row['percentages'][0] for row in group}) > 1:
            for row in group:
                row['possible_conflict'] = True
    ranked = sorted(representative, key=lambda row: (-row['rank'], row['excerpt']))
    return {'ranking_version': 3, 'shortlist': _shortlist(ranked), 'ranked_fragments': ranked}


def _shortlist(ranked):
    quarters = {}
    labeled_dates = {row['period_end']: row['fiscal_quarter'] for row in ranked
                     if row['period_end'] and row['fiscal_quarter']}
    for row in ranked:
        if row['category'] == 'quarter' and row['content_type'] == 'actual_result':
            label = row['fiscal_quarter'] or labeled_dates.get(row['period_end'])
            end = row['period_end']
            if label or end:
                order = (label[:4], int(label[-1]) * 3) if label else (end[:4], int(end[5:7]))
                quarters.setdefault(label or end, (order, row))
    ordered = sorted(quarters.values(), key=lambda item: item[0], reverse=True)
    latest = _quarter_index(ordered[0][0]) if ordered else 0
    selected = [row for order, row in ordered if latest - _quarter_index(order) <= 3][:4]
    for kind in ('reported_rate_candidate', 'comparable_revenue_candidate'):
        item = next((row for row in ranked if row['ttm_candidate'] == kind), None)
        if item:
            selected.append(item)
    selected.extend(row for row in ranked if row.get('possible_conflict') and row not in selected)
    selected.extend(row for row in ranked if row not in selected)
    return selected[:20]


def _quarter_index(order):
    year, month = order
    return int(year) * 4 + (month - 1) // 3
