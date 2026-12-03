import copy
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import dziki_analityk_ai as ai
from test_dziki_analityk_ai import REPORT, SNAPSHOT, claim, envelope


BEFORE = 'Total company organic net revenue grew 2.1%.'
EXCERPT = 'Emerging markets organic net revenue grew 4.1%.'
AFTER = 'Developed markets organic net revenue grew 0.8%.'
HEADING = 'Quarter ended September 30, 2026'


def report(*, heading=HEADING, before=BEFORE, after=AFTER):
    report_data = copy.deepcopy(REPORT)
    row = report_data['shortlist'][0]
    row.update(excerpt=EXCERPT, scope='segment')
    row['sources'][0].update(excerpt=EXCERPT, context={
        'headings': [heading] if heading else [], 'before': before, 'after': after,
    })
    return report_data


def build(report_data=None):
    return ai.build_input(report_data or report(), SNAPSHOT, 123, 'organic_growth')


def proposed(data, role, value, scope):
    source = next(item for item in data['sources'] if item['source_role'] == role)
    return claim(data) | {
        'scope': scope, 'period_id': source['period_id'], 'value': value, 'statement': f'Wzrost wyniósł {value}.',
        'citations': [{'source_id': source['id'], 'quote': source['text']}],
    }


class SourceContractTests(unittest.TestCase):
    def test_company_emerging_and_developed_figures_use_distinct_citable_sources(self):
        data = build()
        body = ai.request_body(data, 'demo')
        sent = json.loads(body['input'])
        self.assertEqual(sent['source_contract_version'], ai.SOURCE_CONTRACT_VERSION)
        self.assertEqual(set((row['id'], sent['quotes'][row['quote_index']]) for row in sent['sources']),
                         {(row['id'], row['text']) for row in data['sources']})
        self.assertEqual(len({row['id'] for row in sent['sources']}), 3)
        by_role = {item['source_role']: item for item in sent['sources']}
        for role in ('before', 'after'):
            self.assertEqual(by_role[role]['anchor_source_id'], by_role['excerpt']['id'])
            self.assertEqual(by_role[role]['period_source'], 'shared_heading')
        self.assertEqual({row['document'] for row in sent['sources']}, {0})
        self.assertNotIn('context', by_role['excerpt'])
        self.assertNotIn('url', by_role['before'])
        claims = [proposed(data, role, value, scope) for role, value, scope in (
            ('before', '2.1%', 'company'), ('excerpt', '4.1%', 'segment'), ('after', '0.8%', 'segment'))]
        proposal = ai._proposal(envelope({'cik': 123, 'claims': claims}), data)
        self.assertEqual(proposal['source_contract_version'], ai.SOURCE_CONTRACT_VERSION)
        self.assertEqual(proposal['prompt_version'], ai.PROMPT_VERSION)
        self.assertEqual({row['url'] for row in proposal['sources']}, {'https://example.org/doc'})

    def test_company_quote_with_emerging_market_id_still_fails(self):
        data = build()
        correct = proposed(data, 'before', '2.1%', 'company')
        excerpt = proposed(data, 'excerpt', '4.1%', 'segment')
        wrong = correct | {'citations': [correct['citations'][0] | {'source_id': excerpt['citations'][0]['source_id']}]}
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [wrong]}, data)
        self.assertEqual(error.exception.details['code'], 'quote_mismatch')
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [excerpt | {'scope': 'company'}]}, data)
        self.assertEqual(error.exception.details['code'], 'scope_mismatch')

    def test_neighbor_period_is_independent_and_unknown_context_cannot_establish_value(self):
        data = build(report(heading=None, before='Total company organic net revenue grew 2.1% '
                                                'in the quarter ended June 30, 2026.'))
        context = proposed(data, 'before', '2.1%', 'company')
        main = proposed(data, 'excerpt', '4.1%', 'segment')
        self.assertNotEqual(context['period_id'], main['period_id'])
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [context | {'period_id': main['period_id']}]}, data)
        self.assertEqual(error.exception.details['code'], 'period_mismatch')
        self.assertIsNone(next(row for row in data['sources'] if row['source_role'] == 'after')['period_id'])

        data = build(report(heading=None))
        before = proposed(data, 'before', '2.1%', 'company')
        main = proposed(data, 'excerpt', '4.1%', 'segment')
        before.update(period_id=main['period_id'], scope='segment')
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [before]}, data)
        self.assertEqual(error.exception.details['code'], 'unresolved_source_period')
        before['citations'] += main['citations']
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [before]}, data)
        self.assertEqual(error.exception.details['code'], 'unsupported_number')

    def test_old_diagnostic_replays_original_failure_and_remains_byte_identical(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            root = Path(temporary) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            data = build()
            current = proposed(data, 'before', '2.1%', 'company')
            old_source_id = 'old-excerpt-id'
            old_input = {'cik': 123, 'criterion': 'organic_growth', 'periods': data['periods'],
                         'sources': [{'id': old_source_id, 'text': EXCERPT}],
                         'fragments': [{'period_id': current['period_id'], 'source_ids': [old_source_id]}]}
            old_claim = current | {'citations': [{'source_id': old_source_id, 'quote': BEFORE}]}
            request_id = 'a' * 32
            path = ai._diagnostic_path(request_id)
            response = envelope({'cik': 123, 'claims': [old_claim]})
            ai._save_json(path, {'schema_version': 1, 'validator_schema_version': 1, 'request_id': request_id,
                                 'error': {'code': 'quote_mismatch'},
                                 'replay': {'input': old_input, 'response': response}})
            original = path.read_bytes()
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch.object(ai, '_openai', side_effect=AssertionError)):
                self.assertEqual(ai.main(['--revalidate', request_id]), 1)
            self.assertIn('[quote_mismatch]', output.getvalue())
            self.assertEqual(path.read_bytes(), original)

    def test_current_diagnostic_replays_context_period_rejection_offline(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            root = Path(temporary) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            data = build(report(heading=None))
            before = proposed(data, 'before', '2.1%', 'company')
            before['period_id'] = proposed(data, 'excerpt', '4.1%', 'segment')['period_id']
            payload = envelope({'cik': 123, 'claims': [before]})
            request_id = 'b' * 32
            with self.assertRaises(ai.ResponseValidationError) as error:
                ai._proposal(payload, data)
            ai._save_rejection(request_id, error.exception, payload, data)
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch.object(ai, '_openai', side_effect=AssertionError)):
                self.assertEqual(ai.main(['--revalidate', request_id]), 1)
            self.assertIn('[unresolved_source_period]', output.getvalue())

    def test_cache_key_and_cached_validation_are_versioned(self):
        data = build()
        new_key = ai.cache_key(data, 'demo')
        with patch.object(ai, 'PROMPT_VERSION', 1):
            self.assertNotEqual(ai.cache_key(data, 'demo'), new_key)
        with patch.object(ai, 'SOURCE_CONTRACT_VERSION', 1):
            self.assertNotEqual(ai.cache_key(data, 'demo'), new_key)
        item = proposed(data, 'before', '2.1%', 'company')
        proposal = ai._proposal(envelope({'cik': 123, 'claims': [item]}), data)
        with self.assertRaises(ai.InterpretationError):
            ai._cached(proposal | {'source_contract_version': 1}, data, 'demo')


if __name__ == '__main__':
    unittest.main()
