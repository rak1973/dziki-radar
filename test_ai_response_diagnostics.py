import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import dziki_analityk_ai as ai
from ai_cost_ledger import CostLedger
from test_dziki_analityk_ai import QUOTE, SETTINGS, claim, envelope, fixture


class ResponseDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.root = Path(temporary.name) / 'DzikiRadar' / 'dane'
        self.root.mkdir(parents=True)
        self.ledger = CostLedger(self.root / ai.DATABASE)
        self.data = fixture()
        self.claim = claim(self.data)

    def test_validation_preserves_code_field_and_one_based_claim(self):
        cited = self.claim['citations'][0]
        failures = [
            ({'citations': [cited | {'source_id': 'unknown'}]}, 'unknown_source', 'citations[0].source_id'),
            ({'citations': [cited | {'quote': 'Invented quote'}]}, 'quote_mismatch', 'citations[0].quote'),
            ({'value': '99%'}, 'unsupported_number', 'value'),
            ({'statement': 'Pojawiło się 99%.'}, 'unsupported_number', 'statement'),
            ({'duration': 'annual'}, 'period_mismatch', 'duration'),
            ({'period_id': 'unknown'}, 'unknown_period', 'period_id'),
            ({'statement': 27}, 'json_schema', 'statement'),
        ]
        for change, code, field in failures:
            with self.subTest(code=code, field=field), self.assertRaises(ai.ResponseValidationError) as error:
                ai._proposal(envelope({'cik': 123, 'claims': [self.claim, self.claim | change]}), self.data)
            self.assertEqual(error.exception.details['code'], code)
            self.assertEqual(error.exception.details['field'], 'response.claims[1].' + field)
            self.assertEqual(error.exception.details['claim'], 2)

    def test_envelope_refusal_incomplete_and_json_are_distinct(self):
        malformed = self.output({'type': 'output_text', 'text': '{"cik":'})
        refusal = self.output({'type': 'refusal', 'refusal': 'Refusal content is private.'})
        failed_schema = envelope({'cik': 123, 'claims': [{'statement': 'missing required fields'}]})
        for payload, expected in (
            (malformed, 'json_syntax'),
            (refusal, 'model_refusal'),
            (failed_schema, 'json_schema'),
            (envelope({}, status='incomplete', incomplete_details={'reason': 'max_output_tokens'}), 'incomplete_response'),
            (envelope({}, output=[{'type': 'message', 'role': 'assistant'}]), 'response_envelope'),
        ):
            with self.subTest(expected=expected), self.assertRaises(ai.ResponseValidationError) as error:
                ai._proposal(payload, self.data)
            self.assertEqual(error.exception.details['code'], expected)
            self.assertNotIn('private', str(error.exception))

    @staticmethod
    def output(part):
        return envelope({}, output=[{'type': 'message', 'role': 'assistant', 'content': [part]}])

    def test_rejection_settles_and_revalidates_exact_snapshot_without_network(self):
        adapter = Mock()
        adapter.count.return_value = 120
        adapter.complete.return_value = envelope(
            {'cik': 123, 'claims': [self.claim | {'value': '27%'}]},
            headers={'Authorization': 'Bearer should-never-be-stored'}, instructions='Unneeded raw material',
        )
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: adapter, save_rejection=ai._save_rejection)
        [path] = self.root.glob('da-ai-rejected-*.json')
        text = path.read_text(encoding='utf-8')
        self.assertIn(QUOTE, text)
        self.assertNotIn('should-never-be-stored', text)
        self.assertNotIn('Unneeded raw material', text)
        self.assertNotIn('usage', text)
        packet = ai._read_optional(path)
        self.assertEqual(packet['error'], error.exception.details)
        self.assertEqual(self.ledger.status()['settled'], 280)
        self.assertEqual(self.ledger.status()['reserved'], 0)
        self.assertIsNone(self.ledger.lookup(ai.cache_key(self.data, 'demo')))
        before = self.ledger.path.read_bytes()
        with (redirect_stdout(io.StringIO()) as out, patch('socket.socket', side_effect=AssertionError),
              patch.object(ai, '_openai', side_effect=AssertionError),
              patch.object(ai, '_load_data', side_effect=AssertionError)):
            self.assertEqual(ai.main(['--revalidate', packet['request_id']]), 1)
        self.assertIn('pole response.claims[0].value', out.getvalue())
        self.assertNotIn(QUOTE, out.getvalue())
        self.assertEqual(self.ledger.path.read_bytes(), before)
        self.assertFalse((self.root / ai.RESULT).exists())

    def test_secret_in_model_text_or_source_saves_only_error_metadata(self):
        for index, secret in enumerate(('sk-synthetic-key', r'\u0073k-escaped-key', 'Bearer another-secret')):
            with self.subTest(index=index):
                payload = self.output({'type': 'refusal', 'refusal': secret})
                request_id = str(index) * 32
                with self.assertRaises(ai.ResponseValidationError) as error:
                    ai._proposal(payload, self.data)
                ai._save_rejection(request_id, error.exception, payload, self.data)
                path = ai._diagnostic_path(request_id)
                self.assertIsNone(ai._read_optional(path)['replay'])
                self.assertNotIn(secret, path.read_text(encoding='utf-8'))

    def test_diagnostic_write_failure_does_not_replace_error_or_reopen_cost(self):
        adapter = Mock()
        adapter.count.return_value = 120
        adapter.complete.return_value = self.output({'type': 'refusal', 'refusal': 'Synthetic refusal.'})
        messages = []
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.interpret(self.data, SETTINGS, self.ledger, lambda: adapter,
                         save_rejection=Mock(side_effect=OSError), diagnostic_notice=messages.append)
        self.assertEqual(error.exception.details['code'], 'model_refusal')
        self.assertEqual(self.ledger.status()['settled'], 280)
        self.assertEqual(self.ledger.status()['reserved'], 0)
        self.assertEqual(len(messages), 1)


if __name__ == '__main__':
    unittest.main()
