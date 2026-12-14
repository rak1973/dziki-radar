import unittest
from unittest.mock import Mock, patch

from fmp_client import FMPHTTPError
from odkrywca_online import STATEMENT_PAUSE_SECONDS, rank_candidates, run_online
from test_odkrywca_margin import quarter


def candidate(key, *symbols):
    return {'issuer_id': key, 'fmp_symbol_hints': [{'symbol': symbol} for symbol in symbols]}


class OnlineRankingTests(unittest.TestCase):
    def test_budget_counts_attempts_and_reports_unscreened_candidates(self):
        client = Mock()
        client.income_statement.return_value = [
            quarter('2026-03-31', 'Q1', 2026, 10), quarter('2026-06-30', 'Q2', 2026, 30),
        ]
        result = rank_candidates([candidate('a', 'A'), candidate('b', 'B'), candidate('c', 'C', 'D')], client, 1)
        client.income_statement.assert_called_once_with('A', period='quarter', limit=2)
        self.assertEqual(result['attempted'], 1)
        self.assertEqual(result['ranked'][0]['change_pp'], '20')
        self.assertEqual([row['reason'] for row in result['needs_data']], ['request_limit', 'ambiguous_symbol'])

    def test_pauses_between_actual_statement_attempts_only(self):
        calls = Mock()
        calls.client.income_statement.return_value = []
        queue = [candidate('a', 'A'), candidate('b'), candidate('c', 'C'), candidate('d', 'D')]
        with patch('odkrywca_online.sleep', calls.sleep):
            result = rank_candidates(queue, calls.client, 2)
        self.assertEqual([entry[0] for entry in calls.mock_calls],
                         ['client.income_statement', 'sleep', 'client.income_statement'])
        calls.sleep.assert_called_once_with(STATEMENT_PAUSE_SECONDS)
        self.assertEqual(result['attempted'], 2)

    def test_stops_after_provider_rate_limit(self):
        client = Mock()
        client.income_statement.side_effect = FMPHTTPError(429)
        result = rank_candidates([candidate('a', 'A'), candidate('b', 'B')], client, 2)
        self.assertEqual(client.income_statement.call_count, 1)
        self.assertEqual([row['reason'] for row in result['needs_data']], ['provider_error', 'service_stopped'])

    def test_refresh_builds_matching_registry_and_shares_total_budget(self):
        working = {'fresh': True}
        registry = {'matching': True}
        with (patch('odkrywca_online._private_path'), patch('odkrywca_online._load_exceptions', return_value=[]),
              patch('odkrywca_online.collect_working', return_value=(None, None, {'attempts': 5}, working)) as refresh,
              patch('odkrywca_online._plan', return_value=registry) as identify,
              patch('odkrywca_online.screen', return_value={'candidate_queue': [candidate('a', 'A')]}) as screen,
              patch('odkrywca_online._stored_key', return_value='test-only'),
              patch('odkrywca_online.FMPClient') as client):
            client.return_value.income_statement.return_value = []
            result = run_online({'field': 'industry', 'label': 'Biotechnology', 'limit': 6})
        refresh.assert_called_once_with(6)
        identify.assert_called_once_with(working)
        screen.assert_called_once_with(working, registry, [], mode='targeted', sectors=[], industries=['Biotechnology'])
        client.assert_called_once_with(max_requests=1, max_retries=0)
        self.assertEqual(result['margin_ranking']['catalogue_attempts'], 5)
        self.assertEqual(result['margin_ranking']['attempted'], 1)
