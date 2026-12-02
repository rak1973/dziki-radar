"""Punktacja udokumentowanego wzrostu organicznego."""

from datetime import date
from fractions import Fraction
from math import isfinite
import re
from sys import float_info


VERSION = 'organic_growth_v1'
QUARTER_POINTS = ((50, 12), (30, 9), (20, 6), (10, 4), (5, 2))
TTM_POINTS = ((50, 10), (30, 8), (20, 6), (10, 4), (5, 2))
ADJUSTMENTS = ('acquisitions', 'divestitures', 'currency')


def _date(value):
    try:
        day = date.fromisoformat(value)
        return day if day.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def _period(record):
    if not isinstance(record, dict):
        return None
    start, end = _date(record.get('start')), _date(record.get('end'))
    return (start, end) if start and end and start <= end else None


def _length(period):
    return (period[1] - period[0]).days + 1


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    if type(value) is int or (type(value) is float and isfinite(value)):
        return Fraction(str(value))
    return None


def _basis(record):
    basis = record.get('basis')
    if not isinstance(basis, dict) or not _text(basis.get('definition')):
        return None
    currency = basis.get('currency')
    if not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency):
        return None
    adjustments = basis.get('adjustments')
    if not isinstance(adjustments, dict):
        return None
    for key in ADJUSTMENTS:
        item = adjustments.get(key)
        if (not isinstance(item, dict) or item.get('treatment') not in ('adjusted', 'confirmed_no_effect')
                or not _text(item.get('explanation'))):
            return None
    return {'definition': basis['definition'], 'currency': currency,
            'adjustments': {key: {field: adjustments[key][field] for field in ('treatment', 'explanation')}
                            for key in ADJUSTMENTS}}


def _observation(record, window, as_of):
    if record is None:
        return None, 'Brak danych.'
    if not isinstance(record, dict) or not _text(record.get('source')):
        return None, 'Brak udokumentowanego źródła.'
    reported = _date(record.get('data_date'))
    if not reported or not window[1] <= reported <= as_of:
        return None, 'Data dostępności danych jest niezgodna z okresem lub dniem analizy.'
    current, previous = _period(record.get('current')), _period(record.get('previous'))
    if (current != window or not previous
            or not all(350 <= (now - before).days <= 380 for now, before in zip(window, previous))
            or abs(_length(window) - _length(previous)) > 7):
        return None, 'Okresy r/r są nieporównywalne.'
    basis = _basis(record)
    if basis is None:
        return None, 'Brak definicji, waluty lub udokumentowanej korekty przejęć, sprzedaży działalności albo kursów.'
    method = record.get('method')
    observation = {'source': record['source'], 'data_date': reported.isoformat(),
                   'period_end': current[1].isoformat(), 'basis': basis, 'method': method,
                   'current': {key: value.isoformat() for key, value in zip(('start', 'end'), current)},
                   'previous': {key: value.isoformat() for key, value in zip(('start', 'end'), previous)}}
    if method == 'reported_organic':
        rate = _number(record.get('percent'))
    elif method == 'comparable_revenue':
        current_amount, previous_amount = [_number(record[key].get('revenue')) for key in ('current', 'previous')]
        if current_amount is None or previous_amount is None or current_amount < 0 or previous_amount <= 0:
            return None, 'Brak porównywalnych przychodów z dodatnią bazą.'
        rate = (current_amount / previous_amount - 1) * 100
        for key in ('current', 'previous'):
            observation[key]['revenue'] = record[key]['revenue']
    else:
        return None, 'Brak obsługiwanej metody pomiaru organicznego.'
    try:
        valid = rate is not None and isfinite(float(rate))
    except OverflowError:
        valid = False
    if not valid:
        return None, 'Brak skończonej wartości wzrostu organicznego.'
    return (rate, {**observation, 'percent': float(rate)}), None


def _acceleration_points(pair):
    rate, delta = pair
    points = 0 if rate <= 0 or delta < -5 else 2 if delta >= 5 else 1
    return points, 'Próg zmiany tempa wzrostu r/r między kolejnymi kwartałami.'


def _points(rate, thresholds):
    if rate <= 0:
        return 0
    return next((points for cutoff, points in thresholds if rate >= cutoff), 1)


def apply_organic_score(component, evidence, as_of):
    component['methodology'] = VERSION
    component['reason'] = 'Brak porównywalnych danych do punktacji organicznej.'
    if evidence is None:
        return
    if not isinstance(evidence, dict):
        raise ValueError('Nieprawidłowy pakiet punktacji wzrostu organicznego.')
    raw = evidence.get('quarters')
    if not isinstance(raw, list) or len(raw) != 4:
        raise ValueError('Wymagany kalendarz czterech kwartałów, także przy brakujących pomiarach.')
    windows = [_period(slot) for slot in raw]
    if (any(not window or not 75 <= _length(window) <= 105 for window in windows)
            or any((later[0] - earlier[1]).days != 1 for earlier, later in zip(windows, windows[1:]))
            or windows[-1][1] > as_of):
        raise ValueError('Kwartały muszą być pełne, datowane i następować kolejno po sobie.')
    quarterly = [_observation(slot.get('observation'), window, as_of) for slot, window in zip(raw, windows)]
    year = windows[0][0], windows[-1][1]
    ttm = (_observation(evidence.get('ttm'), year, as_of) if 350 <= _length(year) <= 380
           else (None, 'Cztery kwartały nie tworzą porównywalnego okresu 12 miesięcy.'))

    def evaluate(key, maximum, result, rule, period_end):
        measurement, problem = result
        item = {'criterion': key, 'period_end': period_end.isoformat(), 'max_points': maximum,
                'points': None, 'source': None, 'data_date': None, 'reason': problem}
        if measurement is not None:
            value, provenance = measurement
            points, reason = rule(value)
            item.update(points=points, reason=reason, source=provenance['source'],
                        data_date=provenance['data_date'], evidence=provenance)
        component['evaluations'].append(item)

    for result in (*quarterly, ttm):
        measurement, _ = result
        if measurement:
            _, provenance = measurement
            destination = 'facts' if provenance['method'] == 'reported_organic' else 'calculations'
            component[destination].append({'metric': 'organic_growth_yoy_pct', **provenance})

    evaluate('A', 12, quarterly[-1], lambda rate: (_points(rate, QUARTER_POINTS),
             'Próg wzrostu organicznego r/r w ostatnim kwartale.'), windows[-1][1])
    evaluate('B', 10, ttm, lambda rate: (_points(rate, TTM_POINTS),
             'Próg wzrostu organicznego r/r za pełne 12 miesięcy.'), windows[-1][1])
    for result, window in zip(quarterly, windows):
        evaluate('C', 1, result, lambda rate: (int(rate > 0),
                 'Punkt za potwierdzony dodatni wzrost organiczny w kwartale.'), window[1])

    prev, latest = (observation[0] for observation in quarterly[-2:])
    acceleration = None, 'Brak dwóch kolejnych, porównywalnych pomiarów organicznych.'
    if prev and latest:
        earlier, old_fact = prev
        current, new_fact = latest
        comparability = ('definition', 'currency')
        old_basis, new_basis = old_fact['basis'], new_fact['basis']
        old_period = _period(old_fact['previous'])
        new_period = _period(new_fact['previous'])
        if (all(old_basis[key] == new_basis[key] for key in comparability)
                and (new_period[0] - old_period[1]).days == 1):
            delta = current - earlier
            if abs(delta) <= float_info.max:
                provenance = {**new_fact, 'previous_quarter': old_fact, 'method': 'difference_pp',
                              'change_pp': float(delta)}
                acceleration = ((current, delta), provenance), None
                component['calculations'].append({'metric': 'organic_growth_acceleration_pp', **provenance})

    evaluate('D', 2, acceleration, _acceleration_points, windows[-1][1])
    scored = [item for item in component['evaluations'] if item['points'] is not None]
    if scored:
        component['points'] = sum(item['points'] for item in scored)
        component['assessed_max'] = sum(item['max_points'] for item in scored)
        component['reason'] = 'Wynik według organic_growth_v1 dla ocenionych kryteriów.'
