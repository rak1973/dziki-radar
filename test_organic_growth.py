import unittest

from dziki_analityk import AnalysisError, analyze, select_listing
from test_dziki_analityk import CATALOGUE, DAY, packet


QUARTERS = (
    ('2025-10-01', '2025-12-31', '2024-10-01', '2024-12-31'),
    ('2026-01-01', '2026-03-31', '2025-01-01', '2025-03-31'),
    ('2026-04-01', '2026-06-30', '2025-04-01', '2025-06-30'),
    ('2026-07-01', '2026-09-30', '2025-07-01', '2025-09-30'),
)
TTM = ('2025-10-01', '2026-09-30', '2024-10-01', '2025-09-30')


def observation(period, rate):
    start, end, prior_start, prior_end = period
    return {
        'method': 'reported_organic', 'source': 'Raport syntetyczny, s. 4', 'data_date': DAY,
        'current': {'start': start, 'end': end}, 'previous': {'start': prior_start, 'end': prior_end},
        'percent': rate, 'basis': {'currency': 'USD', 'definition': 'Stały zakres działalności i stałe kursy',
            'adjustments': {
                key: {'treatment': 'adjusted', 'explanation': 'Raport opisuje wyłączenie efektu.'}
                for key in ('acquisitions', 'divestitures', 'currency')
            },
        },
    }


def evidence(rates=(10, 15, 20, 35), ttm=25):
    return {'quarters': [
        {'start': period[0], 'end': period[1], 'observation': observation(period, rate) if rate is not None else None}
        for period, rate in zip(QUARTERS, rates)
    ], 'ttm': observation(TTM, ttm) if ttm is not None else None}


def score(data):
    listing = select_listing(CATALOGUE, 'SYN.A', 'NYSE')
    return analyze(listing, packet(organic_growth={'organic_growth_v1': data}), as_of=DAY)


def component(data):
    return score(data)['components']['organic_growth']


class OrganicGrowthTests(unittest.TestCase):
    def test_reference_case_scores_21_out_of_28(self):
        result = score(evidence())
        growth = result['components']['organic_growth']
        self.assertEqual(growth['methodology'], 'organic_growth_v1')
        self.assertEqual([x['points'] for x in growth['evaluations']], [9, 6, 1, 1, 1, 1, 2])
        self.assertEqual(growth['points'], 21)
        self.assertEqual(result['summary']['points'], 21)
        self.assertEqual(result['summary']['assessed_max'], 28)
        self.assertEqual(result['summary']['completeness_pct'], 28)
        self.assertTrue(all(x['source'] and x['data_date'] and x['reason'] for x in growth['evaluations']))

    def test_quarter_and_ttm_thresholds(self):
        for rate, quarter, ttm in ((-10, 0, 0), (0, 0, 0), (.1, 1, 1), (4.999, 1, 1),
                                     (5, 2, 2), (9.999, 2, 2), (10, 4, 4), (19.999, 4, 4),
                                     (20, 6, 6), (29.999, 6, 6), (30, 9, 8), (49.999, 9, 8), (50, 12, 10)):
            with self.subTest(rate=rate):
                rows = component(evidence(rates=(None, None, None, rate), ttm=rate))['evaluations']
                self.assertEqual([row['points'] for row in rows[:2]], [quarter, ttm])

    def test_acceleration_boundaries_and_negative_growth(self):
        for previous, current, expected in ((10.1, 15.1, 2), (10, 14.999, 1), (15.1, 10.1, 1),
                                             (15, 9.999, 0), (-10, -1, 0), (-5, 0, 0), (None, 5, None)):
            with self.subTest(previous=previous, current=current):
                rows = component(evidence(rates=(10, 15, previous, current)))['evaluations']
                self.assertEqual(rows[-1]['points'], expected)

    def test_missing_and_nonpositive_quarters_contribute_differently(self):
        result = component(evidence(rates=(None, -1, None, 5), ttm=None))
        self.assertEqual([x['points'] for x in result['evaluations']], [2, None, None, 0, None, 1, None])
        self.assertEqual((result['points'], result['assessed_max']), (3, 14))
        empty = component(evidence(rates=(None,) * 4, ttm=None))
        self.assertEqual((empty['points'], empty['assessed_max']), (None, 0))

    def test_missing_acquisition_divestiture_or_fx_confirmation_blocks_score(self):
        for key in ('acquisitions', 'divestitures', 'currency'):
            with self.subTest(key=key):
                data = evidence()
                latest = data['quarters'][-1]['observation']
                latest['basis']['adjustments'][key]['treatment'] = 'unknown'
                item = component(data)['evaluations'][0]
                self.assertIsNone(item['points'])
                latest['basis']['adjustments'][key]['treatment'] = 'confirmed_no_effect'
                self.assertEqual(component(data)['evaluations'][0]['points'], 9)

    def test_incomparable_dates_currency_and_definition(self):
        data = evidence()
        data['quarters'][-1]['observation']['previous']['start'] = '2025-08-01'
        self.assertIsNone(component(data)['evaluations'][0]['points'])
        for key, value in (('currency', 'EUR'), ('definition', 'Inny zakres')):
            data = evidence()
            data['quarters'][-2]['observation']['basis'][key] = value
            self.assertIsNone(component(data)['evaluations'][-1]['points'])
        data = evidence()
        data['quarters'][-1]['observation']['data_date'] = '2026-12-02'
        self.assertIsNone(component(data)['evaluations'][0]['points'])
        data = evidence()
        data['quarters'][1]['start'] = '2026-01-03'
        with self.assertRaises(AnalysisError):
            component(data)

    def test_ttm_uses_full_comparable_revenues_and_requires_positive_base(self):
        data = evidence(rates=(90, 90, 90, 90))
        ttm = data['ttm']
        ttm.update(method='comparable_revenue')
        ttm['current']['revenue'] = 125
        ttm['previous']['revenue'] = 100
        growth = component(data)
        self.assertEqual(growth['evaluations'][1]['points'], 6)
        self.assertEqual(growth['calculations'][0]['percent'], 25)
        ttm['previous']['revenue'] = 0
        self.assertIsNone(component(data)['evaluations'][1]['points'])


if __name__ == '__main__':
    unittest.main()
