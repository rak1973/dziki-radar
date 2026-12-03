import copy
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import dziki_analityk_ai as ai
from ai_cost_ledger import CostLedger
from paumotu_universe import _save_json
from test_ai_source_contract import AFTER, BEFORE, HEADING, build
from test_dziki_analityk import CATALOGUE, ROW
from test_dziki_analityk_ai import REPORT, SETTINGS, SNAPSHOT, claim, envelope


class InputTokenTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'cost.sqlite3'
        self.ledger = CostLedger(self.path)
        self.data = ai.build_input(REPORT, SNAPSHOT, 123, 'organic_growth')
        self.adapter = Mock()
        self.settings = (*SETTINGS[:3], 12_000, 6_000)
        self.messages = []

    def test_limit_exceeded_reports_actual_count_limit_delta_and_stops_cleanly(self):
        self.adapter.count.return_value = 12_401
        with self.assertRaisesRegex(ai.InterpretationError, r'401.*12401.*12000'):
            ai.interpret(self.data, self.settings, self.ledger, lambda: self.adapter,
                         token_notice=self.messages.append)
        self.adapter.count.assert_called_once()
        self.adapter.complete.assert_not_called()
        self.assertIn('według licznika OpenAI: 12401. Limit: 12000. Przekroczenie: 401.', self.messages[0])
        self.assertIn('Lokalny szacunek', self.messages[1])
        self.assertFalse(self.path.exists())

    def test_invalid_counter_results_never_get_labelled_as_excess(self):
        for value in (None, True, 0, -5, '12001', 12001.0):
            with self.subTest(value=value), self.assertRaisesRegex(ai.InterpretationError, r'Nieprawidłowa.*12000'):
                self.adapter.count.return_value = value
                ai.interpret(self.data, self.settings, self.ledger, lambda: self.adapter)
        self.adapter.count.side_effect = ai.ProviderError()
        with self.assertRaisesRegex(ai.InterpretationError, r'Licznik OpenAI.*12000'):
            ai.interpret(self.data, self.settings, self.ledger, lambda: self.adapter)
        self.adapter.complete.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_exact_limit_uses_same_material_and_keeps_output_cap(self):
        self.adapter.count.return_value = 12_000
        self.adapter.complete.return_value = envelope({'cik': 123, 'claims': [claim(self.data)]})
        status, _ = ai.interpret(self.data, self.settings, self.ledger, lambda: self.adapter,
                                 token_notice=self.messages.append)
        self.assertEqual(status, 'new')
        self.assertEqual(self.adapter.complete.call_args.args[0], self.adapter.count.call_args.args[0])
        self.assertEqual(self.adapter.complete.call_args.args[1], 6_000)
        self.assertIn('Przekroczenie: 0', self.messages[0])
        self.assertEqual(self.ledger.status()['settled'], 280)

    def test_wire_retains_every_citation_and_context_without_repeat_text(self):
        data = build()
        duplicate = data['sources'][1] | {'id': 'example-extra-source', 'document_id': 'another-document'}
        data['sources'].append(duplicate)
        data['fragments'][0]['context_source_ids'].append(duplicate['id'])
        data['memory'].append({'kind': 'organic_methodology', 'assertion': 'fact', 'status': 'verified',
                               'summary': 'Scope and FX basis', 'details': {'new': 'constant currency'},
                               'source_ids': [duplicate['id']], 'period_ids': [duplicate['period_id']]})
        original = copy.deepcopy(data)
        body = ai.request_body(data, 'demo')
        sent = json.loads(body['input'])
        self.assertEqual(data, original)
        self.assertEqual(sent['quotes'].count(BEFORE), 1)
        self.assertIn(AFTER, sent['quotes'])
        self.assertEqual(sent['headings'].count(HEADING), 1)
        self.assertEqual(sent['horizon'], data['horizon'])
        for local, wire in zip(data['sources'], sent['sources']):
            self.assertEqual(wire['id'], local['id'])
            self.assertEqual(sent['quotes'][wire['quote_index']], local['text'])
            self.assertEqual(set(wire['period_ids']), ai._period_links(local))
        self.assertEqual(sent['memory'][0]['details'], data['memory'][0]['details'])
        self.assertEqual(len({item['document'] for item in sent['sources']}), 2)
        old = {key: value for key, value in data.items() if key != 'memory_hash'}
        old['sources'] = [{k: v for k, v in item.items() if k not in ('sha256', 'url')} for item in data['sources']]
        self.assertLess(len(body['input']), len(ai._json(old)))
        self.assertNotIn('https://example.org/doc', body['input'])

    def test_company_citation_takes_priority_for_the_same_quarter(self):
        report = copy.deepcopy(REPORT)
        company = report['shortlist'][0]
        segment = copy.deepcopy(company)
        segment['sources'][0]['excerpt'] = 'Emerging markets organic net revenue grew 8%.'
        report['shortlist'] = [segment, company]
        data = ai.build_input(report, SNAPSHOT, 123, 'organic_growth', fragment_limit=1)
        self.assertEqual([source['scope'] for source in data['sources']], ['company'])

    def test_dry_run_shows_breakdown_without_network_or_text(self):
        folder = self.root / 'DzikiRadar' / 'dane'
        folder.mkdir(parents=True)
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.root)}):
            _save_json(folder / ai.WORKING, CATALOGUE)
            _save_json(ai._report_path(ROW), REPORT)
            with (redirect_stdout(io.StringIO()) as out, patch('socket.socket', side_effect=AssertionError),
                  patch.object(ai, '_openai', side_effect=AssertionError)):
                self.assertEqual(ai.main(['SYN.A', '--exchange', 'NYSE', '--dry-run']), 0)
            for name in ('instrukcje', 'schemat odpowiedzi', 'cytaty', 'okresy', 'pamięć przedsiębiorstwa', 'metadane'):
                self.assertIn(name, out.getvalue())
            self.assertIn('niedostępna offline', out.getvalue())
            self.assertNotIn(REPORT['shortlist'][0]['sources'][0]['excerpt'], out.getvalue())
            self.assertFalse((folder / ai.DATABASE).exists())


if __name__ == '__main__':
    unittest.main()
