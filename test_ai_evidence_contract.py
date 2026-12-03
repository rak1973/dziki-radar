import copy
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import dziki_analityk_ai as ai
from test_ai_horizon import mdlz, trend
from test_dziki_analityk_ai import claim, envelope, fixture


class EvidenceContractTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.period = next(iter(self.data['periods']))
        self.fact = claim(self.data)

    def test_wire_and_local_validation_use_union_of_period_id_fields(self):
        data = copy.deepcopy(self.data)
        source = data['sources'][0]
        source.pop('period_id')
        source['period_ids'] = [self.period]
        [sent] = ai._request_payload(data)['sources']
        self.assertEqual((sent['evidence'], sent['period_ids']), ('period_evidence', [self.period]))
        response = {'cik': 123, 'claims': [self.fact]}
        self.assertEqual(ai.validate_response(response, data), response)
        data['periods']['p2'] = {'duration': 'quarter'}
        source['period_id'] = 'p2'
        [sent] = ai._request_payload(data)['sources']
        self.assertEqual((sent['evidence'], sent['period_ids']), ('multi_period_context', [self.period, 'p2']))
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response(response, data)
        self.assertEqual(error.exception.details['code'], 'unresolved_source_period')

    def test_context_can_be_cited_by_missing_but_cannot_supply_a_financial_value(self):
        data = copy.deepcopy(self.data)
        context = {'id': 's33', 'scope': 'unknown', 'text': 'Organic sales grew 27%.'}
        data['sources'].append(context)
        missing = {**self.fact, 'kind': 'missing', 'period_id': None, 'value': None,
                   'scope': 'unknown', 'statement': 'Brakuje okresu.',
                   'citations': [{'source_id': 's33', 'quote': context['text']}]}
        ai.validate_response({'cik': 123, 'claims': [missing]}, data)
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [missing | {
                'kind': 'reported_fact', 'period_id': self.period, 'value': '27%',
            }]}, data)
        self.assertEqual(error.exception.details['code'], 'unresolved_source_period')
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [self.fact | {
                'value': '27%', 'citations': self.fact['citations'] + missing['citations'],
            }]}, data)
        self.assertEqual(error.exception.details['code'], 'unsupported_number')

    def test_projection_audit_detects_duplicate_dangling_and_changed_wire_links(self):
        payload = ai._request_payload(self.data)
        self.assertEqual(ai.source_link_audit(self.data, payload),
                         {'linked': 1, 'undated': 0, 'unknown_scope': 0, 'issues': []})
        payload['sources'][0]['period_ids'] = []
        self.assertIn('input.sources[0].period_ids: niezgodne powiązanie',
                      ai.source_link_audit(self.data, payload)['issues'])
        data = copy.deepcopy(self.data)
        data['sources'].append(data['sources'][0] | {'period_ids': ['p99']})
        data['fragments'][0]['context_source_ids'].append('s99')
        messages = ai.source_link_audit(data)['issues']
        self.assertEqual(len(messages), 3)
        with self.assertRaisesRegex(ai.InterpretationError, 'Niespójne identyfikatory'):
            ai.request_body(data, 'gpt-6.2-astra')

    def test_schema_has_required_financial_evidence_and_optional_bounded_trend(self):
        def variants(data, model):
            body = ai.request_body(data, model)
            schema = body['text']['format']['schema']
            return {kind: item for item in schema['properties']['claims']['items']['anyOf']
                    for kind in item['properties']['kind']['enum']}

        configured = variants(mdlz(), 'gpt-6.2-astra')
        self.assertEqual(configured['reported_fact']['properties']['period_id']['type'], 'string')
        self.assertEqual(configured['reported_fact']['properties']['citations']['minItems'], 1)
        self.assertEqual(configured['missing']['properties']['value']['type'], 'null')
        obs = configured['trend']['properties']['observations']
        self.assertEqual((obs['minItems'], obs['maxItems']), (2, 8))
        fine_tuned = variants(mdlz(), 'ft:example')
        self.assertNotIn('minItems', fine_tuned['trend']['properties']['observations'])
        self.assertNotIn('maxItems', fine_tuned['trend']['properties']['observations'])
        self.assertNotIn('trend', variants(self.data, 'gpt-6.2-astra'))
        context = copy.deepcopy(self.data)
        context['sources'][0].pop('period_id')
        self.assertEqual(set(variants(context, 'gpt-6.2-astra')), {'missing'})
        for size in (0, 1, 9):
            data = mdlz()
            item = trend(data)
            item['observations'] = (item['observations'] * 3)[:size]
            with self.subTest(size=size), self.assertRaises(ai.ResponseValidationError) as error:
                ai.validate_response({'cik': 123, 'claims': [item]}, data)
            self.assertEqual(error.exception.details['field'], 'response.claims[0].observations')

    def test_trend_accepts_single_period_ids_but_not_ambiguous_binding(self):
        data = mdlz()
        item = trend(data)
        first = next(source for source in data['sources'] if source['id'] == item['observations'][0]['source_id'])
        first['period_ids'] = [first.pop('period_id')]
        response = {'cik': 123, 'claims': [item]}
        self.assertEqual(ai.validate_response(response, data), response)
        first['period_ids'].append(item['observations'][1]['period_id'])
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response(response, data)
        self.assertEqual(error.exception.details['code'], 'period_mismatch')

    def test_historical_mdlz_audit_checks_s65_even_if_period_missing(self):
        for exists in (False, True):
            with self.subTest(s65_exists=exists), TemporaryDirectory() as temp, patch.dict(os.environ, {'LOCALAPPDATA': temp}):
                root = Path(temp) / 'DzikiRadar' / 'dane'
                root.mkdir(parents=True)
                ids = ['s33', 's47', 's49', 's65'] if exists else ['s33', 's47', 's49']
                quoted = 'Cytat syntetyczny dotyczący przychodów.'
                local = {**self.data, 'source_contract_version': 4,
                         'periods': {f'p{index}': {'duration': 'quarter'} for index in range(1, 8)},
                         'sources': [{'id': key, 'scope': 'unknown', 'text': quoted} for key in ids]}
                local['sources'][2]['period_id'] = 'p3'
                if exists:
                    local['sources'][3]['period_ids'] = ['p2']
                local['horizon'] = {'quarters': []}
                failed = [{**self.fact, 'period_id': None, 'value': None, 'statement': f'Zdanie {key}.',
                           'citations': [{'source_id': key, 'quote': quoted}]} for key in ['s33'] * 4 + ['s65'] * 5]
                missing = {**self.fact, 'kind': 'missing', 'period_id': None, 'value': None, 'statement': 'Brak danych.',
                           'citations': [{'source_id': key, 'quote': quoted} for key in ('s47', 's49')]}
                response = {'cik': 123, 'claims': [trend(mdlz()) | {'observations': []}, *failed, missing]}
                identifier = 'a' * 32
                path = ai._diagnostic_path(identifier)
                ai._save_json(path, {'schema_version': 1, 'validator_schema_version': 2, 'request_id': identifier,
                                     'replay': {'input': local, 'response': envelope(response)}})
                before = path.read_bytes()
                with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                      patch.object(ai, '_openai', side_effect=AssertionError)):
                    self.assertEqual(ai.main(['--revalidate', identifier]), 1)
                report = output.getvalue()
                self.assertEqual(report.count('[missing_period]'), 9)
                self.assertIn('twierdzenie nr 1, pole response.claims[0].observations', report)
                self.assertIn('błędów odpowiedzi: 10.', report)
                self.assertIn('Źródło s33: istnieje. Okresy: brak.', report)
                self.assertIn('Źródło s49: istnieje. Okresy: p3.', report)
                self.assertIn('Źródło s65: istnieje. Okresy: p2.' if exists else
                              'Źródło s65: brak w zapisanym wejściu.', report)
                self.assertEqual(path.read_bytes(), before)

    def test_historical_source_without_period_reports_error_instead_of_crash(self):
        data = copy.deepcopy(self.data)
        data['source_contract_version'] = 4
        data['sources'][0].pop('period_id')
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [self.fact]}, data)
        self.assertEqual(error.exception.details['code'], 'unresolved_source_period')


if __name__ == '__main__':
    unittest.main()
