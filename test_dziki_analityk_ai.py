import copy
import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import MagicMock, Mock, patch

import dziki_analityk_ai as ai
from ai_cost_ledger import CostLedger, LedgerError, Pricing, STOP, WARNING
from paumotu_universe import _save_json
from test_dziki_analityk import CATALOGUE, ROW


QUOTE = 'Total company organic net revenue grew 8% in the third quarter of 2026.'
RATES = {'input': '2', 'cached_input': '0.5', 'output': '4', 'write_30m': '3', 'write_12h': '5'}
PRICING = Pricing('synthetic-rates', RATES)
SETTINGS = 'demo', 'demo', PRICING, 1000, 1000
REPORT = {
    'schema_version': 1, 'listing': ai._identity(ROW), 'cik': 123,
    'documents': [{'id': 'doc', 'sha256': 'a' * 64, 'source': 'SEC',
                   'publication_date': '2026-11-01', 'url': 'https://example.org/doc'}],
    'shortlist': [{'period_end': '2026-09-30', 'duration': 'quarter', 'scope': 'company',
                   'sources': [{'document_id': 'doc', 'url': 'https://example.org/doc',
                                'excerpt': QUOTE, 'context': {'headings': ['Quarterly Results']}}]}],
}
SNAPSHOT = {'schema_version': 1, 'cik': 123, 'entries': []}


def fixture():
    return ai.build_input(REPORT, SNAPSHOT, 123, 'organic_growth')


def claim(data):
    return {'kind': 'reported_fact', 'metric': 'organic_growth', 'scope': 'company', 'horizon': 'historical',
            'duration': 'quarter', 'period_id': next(iter(data['periods'])), 'statement': 'Organiczny wzrost wyniósł 8%.',
            'value': '8%', 'citations': [{'source_id': data['sources'][0]['id'], 'quote': QUOTE}]}


def envelope(response, **changes):
    return {'model': 'demo', 'status': 'completed', 'id': 'resp_synthetic',
            'output': [{'role': 'assistant', 'type': 'message',
                        'content': [{'type': 'output_text', 'text': json.dumps(response)}]}],
            'usage': {'input_tokens': 100, 'output_tokens': 10, 'input_tokens_details': {
                'cached_tokens': 20, 'cache_write_tokens': 30,
                'cache_write_tokens_details': {'ttl_30m_tokens': 10, 'ttl_12h_tokens': 20},
            }}, **changes}


class InterpretationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.ledger = CostLedger(self.directory / 'ai.sqlite3')
        self.data = fixture()
        self.response = {'cik': 123, 'claims': [claim(self.data)]}
        self.adapter = Mock()
        self.adapter.count.return_value = 100
        self.adapter.complete.return_value = envelope(self.response)

    def test_valid_response_is_pending_and_cache_skips_adapter(self):
        state, result = ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual((state, result['status']), ('new', 'requires_review'))
        self.assertEqual(result['response'], self.response)
        self.assertEqual(result['sources'][0]['url'], 'https://example.org/doc')
        second = CostLedger(self.ledger.path)
        self.assertEqual(ai.interpret(self.data, SETTINGS, second, Mock(side_effect=AssertionError)), ('cache', result))
        self.adapter.complete.assert_called_once()
        self.assertEqual(second.status()['settled'], 280)
        self.assertEqual(second.status()['reserved'], 0)

    def test_invalid_claims_and_duplicates_are_rejected(self):
        original = self.response['claims'][0]
        bad = [
            {'cik': 456, 'claims': [original]},
            {'cik': 123, 'claims': [original, original]},
            {'cik': 123, 'claims': [original | {'value': '9%'}]},
            {'cik': 123, 'claims': [original | {'statement': 'Udział wyniósł 99%.'}]},
            {'cik': 123, 'claims': [original | {'period_id': 'nonexistent'}]},
            {'cik': 123, 'claims': [original | {'duration': 'annual'}]},
            {'cik': 123, 'claims': [original | {'citations': [{'source_id': 'ghost', 'quote': QUOTE}]}]},
            {'cik': 123, 'claims': [original | {'citations': [original['citations'][0] | {'quote': 'invented'}]}]},
            {'cik': 123, 'claims': [original | {'kind': 'conflict'}]},
            {'cik': 123, 'claims': [original | {'kind': 'missing'}]},
            {'cik': 123, 'claims': [original | {'points': 28}]},
        ]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(ai.InterpretationError):
                ai.validate_response(item, self.data)

    def test_invalid_paid_response_is_charged_and_not_cached(self):
        self.adapter.complete.return_value = envelope({'cik': 456, 'claims': [claim(self.data)]})
        with self.assertRaises(ai.InterpretationError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual(self.ledger.status()['settled'], 280)
        self.assertIsNone(self.ledger.lookup(ai.cache_key(self.data, 'demo')))

    def test_missing_data_is_valid_and_does_not_invent_a_value(self):
        _, result = ai.interpret(self.data, ai.SIMULATION_SETTINGS, self.ledger,
                                 lambda: ai.SimulatedAdapter(123))
        [item] = result['response']['claims']
        self.assertEqual(item['kind'], 'missing')
        self.assertIsNone(item['value'])

    def test_timeout_unknown_usage_and_crash_keep_reservation(self):
        self.adapter.complete.side_effect = ai.ProviderError()
        with self.assertRaises(ai.ProviderError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        [held] = self.ledger.status()['unresolved']
        self.assertEqual(held['state'], 'uncertain')
        with self.assertRaises(LedgerError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.adapter.complete.assert_called_once()
        self.ledger.settle(held['id'], 0, 'manual_reconciliation', reference='synthetic statement')
        self.adapter.complete.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual(self.ledger.status()['unresolved'][0]['state'], 'reserved')

    def test_missing_usage_is_held_and_auth_rejection_costs_zero(self):
        self.adapter.complete.side_effect = ai.ProviderError(rejected=True)
        with self.assertRaises(ai.ProviderError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual(self.ledger.status()['reserved'], 0)
        self.adapter.complete.side_effect = None
        self.adapter.complete.return_value = envelope(self.response, usage=None)
        with self.assertRaises(LedgerError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual(self.ledger.status()['unresolved'][0]['outcome'], 'usage_unverified')

    def test_over_limit_input_count_does_not_reserve_or_complete(self):
        self.adapter.count.return_value = 1001
        with self.assertRaises(ai.InterpretationError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.adapter.complete.assert_not_called()
        self.assertFalse(self.ledger.path.exists())

    def test_actual_cost_above_reservation_is_recorded(self):
        self.adapter.complete.return_value = envelope(self.response, usage={
            'input_tokens': 100, 'output_tokens': 3000,
        })
        with self.assertRaises(LedgerError):
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: self.adapter)
        self.assertEqual(self.ledger.status()['settled'], 12200)
        self.assertEqual(self.ledger.status()['unresolved'], [])

    def test_document_and_memory_changes_invalidate_cache(self):
        other = copy.deepcopy(REPORT)
        other['documents'][0]['sha256'] = 'b' * 64
        self.assertNotEqual(ai.cache_key(self.data, 'demo'),
                            ai.cache_key(ai.build_input(other, SNAPSHOT, 123, 'organic_growth'), 'demo'))
        snapshot = SNAPSHOT | {'entries': [{'id': 'history', 'status': 'pending', 'assertion': 'candidate',
                                           'kind': 'acquisition', 'subject': 'Synthetic', 'knowledge_date': '2026-11-15',
                                           'details': {'closed_on': None},
                                           'sources': []}]}
        with_memory = ai.build_input(REPORT, snapshot, 123, 'organic_growth')
        self.assertEqual(with_memory['memory'][0]['status'], 'pending')
        self.assertNotEqual(ai.cache_key(self.data, 'demo'), ai.cache_key(with_memory, 'demo'))
        with self.assertRaises(ai.InterpretationError):
            ai.build_input(REPORT, SNAPSHOT | {'cik': 456}, 123, 'organic_growth')

    def test_transport_uses_public_contract_and_redacts_reflected_key(self):
        connection = MagicMock()
        reply = connection.return_value.getresponse.return_value.__enter__.return_value
        reply.status = 200
        reply.read.return_value = b'{"input_tokens":100}'
        token = 'sk-synthetic-secret'
        adapter = ai.OpenAIAdapter(token, connection=connection)
        body = ai.request_body(self.data, 'demo')
        self.assertEqual(adapter.count(body), 100)
        self.assertEqual(connection.return_value.request.call_args.args[1], '/v1/responses/input_tokens')
        reply.read.return_value = b'{"status":"completed"}'
        adapter.complete(body, 200, 'local-request')
        request = connection.return_value.request.call_args
        self.assertEqual(request.args[1], '/v1/responses')
        sent = json.loads(request.kwargs['body'])
        self.assertEqual(sent['service_tier'], 'default')
        self.assertFalse(sent['store'])
        self.assertTrue(sent['text']['format']['strict'])
        self.assertNotIn(token, request.kwargs['body'].decode())
        reply.read.return_value = json.dumps({'echo': token}).encode()
        with self.assertRaises(ai.ProviderError) as error:
            adapter.complete(body, 200, 'local-request')
        self.assertNotIn(token, str(error.exception))

    def test_cli_dry_run_and_simulation_do_not_touch_paid_data(self):
        directory = self.directory / 'DzikiRadar' / 'dane'
        directory.mkdir(parents=True)
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.directory)}):
            _save_json(directory / ai.WORKING, CATALOGUE)
            _save_json(ai._report_path(ROW), REPORT)
            args = ['SYN.A', '--exchange', 'NYSE']
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch.object(ai, '_openai', side_effect=AssertionError)):
                self.assertEqual(ai.main(args + ['--dry-run']), 0)
                self.assertEqual(ai.main(args + ['--simulate']), 0)
                self.assertIn('0 USD rzeczywistego kosztu', output.getvalue())
            self.assertFalse((directory / ai.DATABASE).exists())
            self.assertFalse((directory / ai.RESULT).exists())


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.now = datetime(2026, 12, 31, 23, tzinfo=timezone.utc)
        self.ledger = CostLedger(Path(temporary.name) / 'cost.sqlite3', clock=lambda: self.now)

    def test_warning_and_exact_block_with_forecast(self):
        req, _, warning = self.ledger.reserve('one', 'demo', PRICING, WARNING)
        self.assertTrue(warning)
        self.ledger.settle(req, WARNING, 'completed')
        with self.assertRaises(LedgerError):
            self.ledger.reserve('two', 'demo', PRICING, STOP - WARNING)
        self.ledger.reserve('three', 'demo', PRICING, STOP - WARNING - 1)
        self.assertEqual(self.ledger.status()['reserved'], STOP - WARNING - 1)

    def test_parallel_reservations_cannot_cross_the_threshold(self):
        barrier = Barrier(8)
        def reserve(index):
            barrier.wait(timeout=5)
            try:
                request, _, _ = self.ledger.reserve(str(index), 'demo', PRICING, 2_400_000)
                return request
            except LedgerError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(reserve, range(8)))
        self.assertEqual(sum(bool(request) for request in result), 3)
        self.assertEqual(self.ledger.status()['reserved'], 7_200_000)

    def test_in_flight_cache_key_cannot_be_charged_twice(self):
        request, _, _ = self.ledger.reserve('same', 'demo', PRICING, 1000)
        second = CostLedger(self.ledger.path, clock=lambda: self.now)
        with self.assertRaises(LedgerError):
            second.reserve('same', 'demo', PRICING, 1000)
        self.ledger.settle(request, 50, 'completed', analysis={'result': 'synthetic'})
        self.assertEqual(second.reserve('same', 'demo', PRICING, STOP), (None, {'result': 'synthetic'}, False))

    def test_month_rollover_carries_uncertain_reserves_and_keeps_real_month(self):
        settled, _, _ = self.ledger.reserve('dec', 'demo', PRICING, 2_000_000)
        self.ledger.settle(settled, 1_000_000, 'completed')
        unknown, _, _ = self.ledger.reserve('unknown', 'demo', PRICING, 4_000_000)
        self.ledger.uncertain(unknown, 'timeout')
        self.now = datetime(2027, 1, 1, tzinfo=timezone.utc)
        status = self.ledger.status()
        self.assertEqual((status['month'], status['settled'], status['reserved']), ('2027-01', 0, 4_000_000))
        self.ledger.settle(unknown, 200_000, 'manual_reconciliation', month='2027-01', reference='invoice synthetic')
        status = self.ledger.status()
        self.assertEqual((status['settled'], status['reserved']), (200_000, 0))

    def test_cache_write_categories_and_invalid_usage(self):
        usage = envelope({})['usage']
        self.assertEqual(PRICING.cost(usage), 280)
        with self.assertRaises(LedgerError):
            PRICING.cost(usage | {'input_tokens_details': {'cache_write_tokens': 50}})
        self.assertEqual(PRICING.estimate(100, 10), 540)


if __name__ == '__main__':
    unittest.main()
