"""Porównanie marży operacyjnej kandydatów Odkrywcy."""

from datetime import date
from decimal import Decimal
from math import isfinite


QUARTERS = ('Q1', 'Q2', 'Q3', 'Q4')


def _number(value):
    if type(value) is int or (type(value) is float and isfinite(value)):
        return Decimal(str(value))
    return None


def _quarter(row):
    period = row.get('period')
    year = str(row.get('fiscalYear', ''))
    if period not in QUARTERS or len(year) != 4 or not year.isascii() or not year.isdecimal():
        return None
    return int(year) * 4 + QUARTERS.index(period)


def _date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _compare(rows):
    if len(rows) < 2:
        return None, 'missing_quarters'
    dated = [(_date(row.get('date')), row) for row in rows]
    if any(day is None for day, _ in dated):
        return None, 'invalid_quarter_date'
    latest, previous = sorted(dated, key=lambda pair: pair[0], reverse=True)[:2]
    latest_quarter, previous_quarter = _quarter(latest[1]), _quarter(previous[1])
    if (latest_quarter is None or previous_quarter is None
            or latest_quarter != previous_quarter + 1 or latest[0] == previous[0]):
        return None, 'nonconsecutive_quarters'
    currency = latest[1].get('reportedCurrency')
    if not currency or currency != previous[1].get('reportedCurrency'):
        return None, 'inconsistent_currency'

    quarters, margins = [], []
    for day, row in (latest, previous):
        revenue = _number(row.get('revenue'))
        operating_income = _number(row.get('operatingIncome'))
        if revenue is None or operating_income is None:
            return None, 'missing_financials'
        if revenue <= 0:
            return None, 'nonpositive_revenue'
        margin = operating_income * 100 / revenue
        margins.append(margin)
        quarters.append({
            'date': day.isoformat(),
            'period': row['period'],
            'fiscal_year': int(row['fiscalYear']),
            'revenue': row['revenue'],
            'operating_income': row['operatingIncome'],
            'operating_margin_pct': str(margin),
            'filing_url': row.get('finalLink') or row.get('link'),
        })
    return (currency, quarters, margins[0] - margins[1]), None


def rank_operating_margins(candidate_queue, statements_by_issuer):
    """Oceń tylko kandydatów. Dane kwartalne są indeksowane identyfikatorem emitenta."""
    ranked, needs_data = [], []
    for candidate in candidate_queue:
        issuer_id = candidate['issuer_id']
        comparison, reason = _compare(statements_by_issuer.get(issuer_id, ()))
        if comparison is None:
            needs_data.append({'issuer_id': issuer_id, 'reason': reason})
            continue
        currency, quarters, change = comparison
        ranked.append((change, {
            'issuer_id': issuer_id,
            'currency': currency,
            'quarters': quarters,
            'change_pp': str(change),
        }))
    ranked.sort(key=lambda item: (-item[0], item[1]['issuer_id']))
    return {'ranked': [row for _, row in ranked], 'needs_data': needs_data}
