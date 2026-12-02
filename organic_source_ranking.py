"""Ranking fragmentów do ręcznej weryfikacji, bez interpretacji punktowej."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import re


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
ANNUAL = re.compile(r'\b(?:full[ -]year|fiscal year|year ended|annual|twelve months|12[ -]months?|TTM|FY(?:[ -]?20[0-9]{2})?)\b', re.I)
OTHER_DURATION = re.compile(r'\b(?:six months|nine months|year[ -]to[ -]date|YTD|first half|half[ -]year)\b', re.I)
FORECAST = re.compile(r'\b(?:outlook|guidance|forecasts?|projects?|expects?|target(?:s|ed)?|anticipates?)\b', re.I)
SEGMENT = re.compile(r'\b(?:segments?|regions?|geographic|business unit|division|North America|Latin America|Europe|Asia Pacific)\b', re.I)
COMPANY = re.compile(r'\b(?:consolidated|total company|company[ -]wide|enterprise[ -]wide|group[ -]wide|entire company)\b', re.I)
RECONCILE = re.compile(r'\b(?:reconcil\w*|adjust(?:ed|ments?)|exclud\w*|constant.currency|define[ds]?|defined\s+as|calculated|as reported)\b', re.I)
YOY = re.compile(r'\b(?:year[ -]over[ -]year|year[ -]on[ -]year|prior[ -]year|previous year|year earlier|yoy|versus|compared (?:to|with))\b', re.I)
MONEY = re.compile(r'(?:\$\s*|\b(?:USD|EUR|GBP)\s+)\d[\d,.]*|\b\d[\d,.]*\s+(?:million|billion)\b', re.I)
MONTHS = 'january february march april may june july august september october november december'.split()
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
    quarter, annual, other = (bool(pattern.search(excerpt)) for pattern in (QUARTER, ANNUAL, OTHER_DURATION))
    duration = ('quarter' if quarter else 'annual' if annual else 'other') if sum((quarter, annual, other)) == 1 else 'unknown'
    matches = list(DATE.finditer(excerpt))
    # A date belongs to a result only when the text itself ties it to a period end.
    anchored = [match for match in matches
                if re.search(r'\b(?:quarter|year|months|period)\s+end(?:ed|ing)\s+(?:on\s+)?$',
                             excerpt[max(0, match.start() - 55):match.start()], re.I)]
    dates = [_literal_date(match[0]) for match in matches]
    explicit = None
    if duration in ('quarter', 'annual') and anchored and all(dates):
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


def _features(excerpt, kinds):
    duration, period_end = _period(excerpt)
    forecast = bool(FORECAST.search(excerpt))
    segment = bool(SEGMENT.search(excerpt))
    scope = 'segment' if segment else 'company' if COMPANY.search(excerpt) else 'unknown'
    percentages = _percentages(excerpt)
    organic = 'organic' in kinds
    comparable = 'comparable' in kinds
    reconciliation = bool(RECONCILE.search(excerpt))
    comparison = bool(YOY.search(excerpt))
    ttm = None
    if duration == 'annual' and not forecast and not segment:
        if organic and percentages:
            ttm = 'reported_rate_candidate'
        elif (organic or comparable) and reconciliation and len(MONEY.findall(excerpt)) >= 2:
            ttm = 'comparable_revenue_candidate'
    rank = (35 * organic + 12 * comparable + 20 * (scope == 'company')
            + 13 * bool(percentages) + 9 * comparison + 12 * (period_end is not None)
            + 6 * (duration in ('quarter', 'annual')) + 11 * reconciliation + 18 * bool(ttm)
            + 3 * len(set(kinds) - {'organic', 'comparable'}) - 27 * forecast - 20 * segment)
    category = 'forecast' if forecast else 'segment' if segment else duration
    return {'rank': rank, 'scope': scope, 'category': category, 'duration': duration,
            'period_end': period_end, 'percentages': percentages,
            'reconciliation': reconciliation, 'ttm_candidate': ttm}


def candidate_fragments(passages):
    result = []
    seen = set()
    for block in passages:
        for passage in re.split(r'(?<=[.!?])\s+(?=[A-Z]|\d)', ' '.join(block.split())):
            matches = list(PATTERN.finditer(passage))
            if not matches:
                continue
            if len(passage) <= 900:
                excerpts = [passage]
            else:
                excerpts = [passage[max(0, m.start() - 170):m.end() + 230].strip() for m in matches]
            for excerpt in excerpts:
                if excerpt in seen:
                    continue
                seen.add(excerpt)
                kinds = list(dict.fromkeys(match.lastgroup for match in PATTERN.finditer(excerpt)))
                result.append({'kind': kinds[0], 'kinds': kinds, 'excerpt': excerpt,
                               'status': 'requires_review', **_features(excerpt, kinds)})
    return sorted(result, key=lambda row: -row['rank'])


def rank_documents(documents):
    unique = {}
    for doc in documents:
        source = {'document_id': doc['id'], **{key: doc[key] for key in
                  ('url', 'source', 'publication_date', 'period_end_hint')}}
        for candidate in doc['candidates']:
            row = unique.setdefault(candidate['excerpt'], {**candidate, 'sources': []})
            if source not in row['sources']:
                row['sources'].append(source)

    groups = defaultdict(list)
    for row in unique.values():
        if (row['scope'] == 'company' and row['period_end'] and row['category'] in ('quarter', 'annual')
                and 'organic' in row['kinds'] and len(row['percentages']) == 1):
            # Keep sales and net revenue distinct. A warning is a prompt to compare definitions.
            organic = next(match[0].lower() for match in PATTERN.finditer(row['excerpt'])
                           if match.lastgroup == 'organic')
            groups[row['category'], row['period_end'], ' '.join(organic.split())].append(row)
    for group in groups.values():
        document_ids = {source['document_id'] for row in group for source in row['sources']}
        if len(document_ids) > 1 and len({row['percentages'][0] for row in group}) > 1:
            for row in group:
                row['possible_conflict'] = True
    ranked = sorted(unique.values(), key=lambda row: (
        not row.get('possible_conflict', False), -row['rank'], row['excerpt']))
    return {'ranking_version': 1, 'shortlist': ranked[:20], 'ranked_fragments': ranked}
