import copy
import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import dziki_analityk_ai as ai
from analyst_horizon import compare_verified_growth, fiscal_horizon, select_memory
from test_dziki_analityk_ai import REPORT, SNAPSHOT, claim, envelope, fixture
from test_organic_growth import evidence


DAY = date(2026, 12, 3)


def mdlz():
    report = copy.deepcopy(REPORT)
    rows = []
    for label, end, rate in (
        ('Q3', '2026-09-30', '2.1%'), ('Q2', '2026-06-30', '2.2%'), ('Q1', '2026-03-31', '3.0%'),
    ):
        primary = f'Emerging markets organic net revenue grew 4.1% in {label} 2026.'
        rows.append({'excerpt': primary, 'period_end': end, 'fiscal_quarter': f'2026-{label}', 'duration': 'quarter',
                     'sources': [{'document_id': 'doc', 'url': 'https://example.org/doc', 'excerpt': primary,
                                  'context': {'before': f'Organic net revenue grew {rate} in {label} 2026.'}}]})
    report['shortlist'] = rows
    return ai.build_input(report, SNAPSHOT, 123, 'organic_growth', as_of=DAY)


def trend(data):
    before = [source for source in data['sources'] if source['source_role'] == 'before']
    before.sort(key=lambda source: data['periods'][source['period_id']]['fiscal_quarter'])
    return {'kind': 'trend', 'metric': 'organic_growth', 'scope': 'unknown', 'duration': 'quarter',
            'comparability': 'unverified', 'direction': 'decreasing', 'statement': 'Tempo wzrostu malało.',
            'observations': [{'period_id': source['period_id'], 'source_id': source['id'], 'quote': source['text'],
                              'unit': 'percent', 'value': rate}
                             for source, rate in zip(before, ('3.0%', '2.2%', '2.1%'))]}


def fiscal_fixture():
    # Rok obrotowy kończy się w maju. Lipiec–sierpień należy już do kolejnego FY.
    return [
        {'date': end, 'period': quarter, 'fiscalYear': year, 'retrieved_date': DAY.isoformat()}
        for end, quarter, year in (
            ('2026-11-30', 'Q2', 2027), ('2026-05-31', 'Q4', 2026),
            ('2026-02-28', 'Q3', 2026), ('2025-11-30', 'Q2', 2026),
            ('2025-08-31', 'Q1', 2026), ('2025-05-31', 'Q4', 2025),
            ('2025-02-28', 'Q3', 2025), ('2024-11-30', 'Q2', 2025),
        )
    ]


class HorizonTests(unittest.TestCase):
    def test_mdlz_multi_period_trend_requires_separate_period_source_value(self):
        data = mdlz()
        result = ai._proposal(envelope({'cik': 123, 'claims': [trend(data)]}), data)
        [item] = result['response']['claims']
        self.assertEqual(item['direction'], 'decreasing')
        self.assertEqual(item['scope'], 'unknown')
        self.assertEqual(item['comparability'], 'unverified')
        self.assertEqual([obs['value'] for obs in item['observations']], ['3.0%', '2.2%', '2.1%'])
        self.assertEqual({source['source_role'] for source in result['sources']}, {'before'})
        self.assertEqual(result['verified_growth_comparisons'], [])
        self.assertIsNone(data['horizon']['quarters'][3]['period_end'])
        self.assertFalse(data['horizon']['quarters'][3]['published'])

    def test_wrong_period_number_scope_unit_and_order_are_rejected(self):
        data = mdlz()
        original = trend(data)
        for key, value, expected in (
            ('period_id', original['observations'][1]['period_id'], 'period_mismatch'),
            ('value', '2.2%', 'unsupported_number'), ('unit', 'pp', 'json_schema'),
        ):
            item = copy.deepcopy(original)
            item['observations'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ai.ResponseValidationError) as error:
                ai.validate_response({'cik': 123, 'claims': [item]}, data)
            self.assertEqual(error.exception.details['code'], expected)
        for change, expected in (
            ({'scope': 'company'}, 'scope_mismatch'), ({'direction': 'increasing'}, 'trend_direction'),
            ({'observations': original['observations'][::-1]}, 'period_order'),
            ({'statement': 'Liczba 2.2% należy do pierwszego kwartału.'}, 'trend_statement'),
        ):
            with self.subTest(change=change), self.assertRaises(ai.ResponseValidationError) as error:
                ai.validate_response({'cik': 123, 'claims': [original | change]}, data)
            self.assertEqual(error.exception.details['code'], expected)

    def test_fiscal_year_gaps_baseline_and_outside_window(self):
        horizon, locate = fiscal_horizon({}, [], fiscal_fixture(), DAY)
        slots = horizon['quarters']
        self.assertEqual([slot['fiscal_quarter'] for slot in slots[:4]],
                         ['2027-Q2', '2027-Q1', '2026-Q4', '2026-Q3'])
        self.assertEqual(slots[1]['period_end'], None)
        self.assertFalse(slots[1]['published'])
        self.assertEqual([slot['window'] for slot in slots], ['current'] * 4 + ['comparison'] * 4)
        self.assertEqual(locate({'duration': 'quarter', 'period_end': '2025-02-28'}), 7)
        self.assertIsNone(locate({'duration': 'quarter', 'period_end': '2024-11-30'}))

    def test_full_ranking_fills_horizon_before_irrelevant_old_fragments(self):
        report = copy.deepcopy(REPORT)
        report['financial_context'] = fiscal_fixture()
        rows = []
        for end in ('2024-11-30', '2026-11-30', '2025-02-28'):
            row = copy.deepcopy(REPORT['shortlist'][0])
            row['period_end'] = end
            text = f'Total company organic net revenue grew 8% in the quarter ended {end}.'
            row['sources'][0]['excerpt'] = row['excerpt'] = text
            rows.append(row)
        report['documents'][0]['publication_date'] = DAY.isoformat()
        report['shortlist'], report['ranked_fragments'] = rows[:2], rows
        data = ai.build_input(report, SNAPSHOT, 123, 'organic_growth', fragment_limit=2, as_of=DAY)
        self.assertEqual({row['period_end'] for row in data['periods'].values()}, {'2026-11-30', '2025-02-28'})
        self.assertNotIn('2024-11-30', ai.request_body(data, 'demo')['input'])

    def test_memory_keeps_old_relevant_events_and_omits_old_unrelated_events(self):
        horizon, _ = fiscal_horizon({}, [], fiscal_fixture(), DAY)
        entries = [
            {'id': key, 'status': 'verified', 'kind': 'acquisition', 'subject': key,
             'knowledge_date': '2023-02-01', 'details': {'closed_on': '2023-01-01'}}
            for key in ('Relevant Inc', 'Unrelated Inc')
        ]
        [event] = select_memory(entries, 'organic_growth', horizon,
                                [{'text': 'Relevant Inc still affects comparable sales.'}], None)
        self.assertEqual(event['id'], 'Relevant Inc')
        self.assertEqual(len(entries), 2)

    def test_verified_growth_only_compares_adjacent_compatible_observations(self):
        data = evidence(rates=(4, 3, 2, 1))
        horizon = {'quarters': [
            {'period_end': item['end'], 'offset': index, 'window': 'current'}
            for index, item in enumerate(reversed(data['quarters']))
        ]}
        for slot in data['quarters']:
            slot['observation'].update(scope='company',
                                       verification={'status': 'user_verified', 'scope_excerpt': 'Company consolidated.'})
        self.assertEqual([row['change_pp'] for row in compare_verified_growth(data, horizon, DAY)], [-1.0] * 3)
        data['quarters'][1]['observation']['scope'] = 'unknown'
        data['quarters'][3]['observation']['basis']['currency'] = 'EUR'
        self.assertEqual(compare_verified_growth(data, horizon, DAY), [])

    def test_offline_replay_collects_bad_claims_without_changing_original(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            root = Path(temporary) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            data = fixture()
            good = claim(data)
            response = envelope({'cik': 123, 'claims': [good | {'value': '99%'}, {'kind': 'missing'},
                                                        good | {'period_id': 'none'}]})
            identifier = 'e' * 32
            with self.assertRaises(ai.ResponseValidationError) as error:
                ai._proposal(response, data)
            ai._save_rejection(identifier, error.exception, response, data)
            path = ai._diagnostic_path(identifier)
            before = path.read_bytes()
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch.object(ai, '_openai', side_effect=AssertionError)):
                self.assertEqual(ai.main(['--revalidate', identifier]), 1)
            for number in (1, 2, 3):
                self.assertIn(f'twierdzenie nr {number}', output.getvalue())
            self.assertEqual(path.read_bytes(), before)

    def test_v2_mdlz_diagnostic_remains_a_single_period_failure(self):
        data = mdlz()
        observations = trend(data)['observations']
        legacy = {
            'kind': 'interpretation', 'metric': 'organic_growth', 'scope': 'unknown',
            'horizon': 'historical', 'duration': 'quarter', 'period_id': observations[-1]['period_id'],
            'statement': 'Tempo spadało z 3.0% przez 2.2% do 2.1%.', 'value': '2.1%',
            'citations': [{key: value for key, value in item.items() if key in ('source_id', 'quote')}
                          for item in observations],
        }
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            root = Path(temporary) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            identifier = 'f' * 32
            packet = {'schema_version': 1, 'validator_schema_version': 1, 'request_id': identifier,
                      'replay': {'input': {**data, 'source_contract_version': 2},
                                 'response': envelope({'cik': 123, 'claims': [legacy]})}}
            path = ai._diagnostic_path(identifier)
            ai._save_json(path, packet)
            previous = path.read_bytes()
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ai.main(['--revalidate', identifier]), 1)
            self.assertIn('[unsupported_number]', output.getvalue())
            self.assertEqual(path.read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
