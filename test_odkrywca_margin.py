import unittest

from odkrywca_margin import rank_operating_margins


def quarter(day, period, year, income, revenue=100, currency='USD'):
    return {'date': day, 'period': period, 'fiscalYear': year, 'reportedCurrency': currency,
            'operatingIncome': income, 'revenue': revenue}


class MarginRankingTests(unittest.TestCase):
    def test_orders_by_change_in_points_and_keeps_negative_margins(self):
        statements = {
            'a': [quarter('2026-03-31', 'Q1', 2026, -40), quarter('2026-06-30', 'Q2', 2026, -20)],
            'b': [quarter('2026-06-30', 'Q2', 2026, 20), quarter('2026-03-31', 'Q1', 2026, 5)],
            'c': [quarter('2026-03-31', 'Q1', 2026, 1), quarter('2025-12-31', 'Q4', 2025, 2)],
            'outside': [quarter('2026-06-30', 'Q2', 2026, 100), quarter('2026-03-31', 'Q1', 2026, 0)],
        }
        queue = [{'issuer_id': key} for key in ('c', 'b', 'a')]
        result = rank_operating_margins(queue, statements)
        self.assertEqual([(row['issuer_id'], row['change_pp']) for row in result['ranked']],
                         [('a', '20'), ('b', '15'), ('c', '-1')])
        self.assertEqual(result['needs_data'], [])

    def test_reports_why_quarters_cannot_be_compared(self):
        older = quarter('2026-03-31', 'Q1', 2026, 10)
        newer = quarter('2026-06-30', 'Q2', 2026, 20)
        examples = (
            ([], 'missing_quarters'),
            ([older, dict(newer, revenue=0)], 'nonpositive_revenue'),
            ([older, dict(newer, operatingIncome=None)], 'missing_financials'),
            ([older, dict(newer, reportedCurrency='CAD')], 'inconsistent_currency'),
            ([older, dict(newer, period='Q3')], 'nonconsecutive_quarters'),
        )
        for statements, reason in examples:
            with self.subTest(reason=reason):
                result = rank_operating_margins([{'issuer_id': 'a'}], {'a': statements})
                self.assertEqual(result, {'ranked': [], 'needs_data': [{'issuer_id': 'a', 'reason': reason}]})


if __name__ == '__main__':
    unittest.main()
