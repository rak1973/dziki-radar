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
import dziki_analityk_sources as sources
from organic_source_ranking import candidate_fragments, rank_documents
from test_dziki_analityk import CATALOGUE, ROW
from test_dziki_analityk_ai import REPORT, SNAPSHOT
from test_company_memory import SOURCE, transaction


def document(body):
    return {**REPORT['documents'][0], 'period_end_hint': None, 'id': sources._digest(REPORT['documents'][0]['url']),
            'sha256': sources._digest(body), 'candidates': candidate_fragments(sources._parse_html(body).passages)}


def material(body):
    doc = document(body)
    return {**REPORT, 'documents': [doc], **rank_documents([doc])}


TABLE = ('<h2>Consolidated Results</h2><table>'
         '<tr><th>Measure</th><th colspan="2">Three Months Ended September 30</th></tr>'
         '<tr><th></th><th>2026</th><th>2025</th></tr>'
         '<tr><td>Organic Net Revenue Growth</td><td>2.2%</td><td>4.1%</td></tr></table>')


class DocumentContextTests(unittest.TestCase):
    def test_table_columns_keep_own_dates_and_cannot_borrow_neighbor_value(self):
        report = material(TABLE)
        data = ai.build_input(report, SNAPSHOT, 123, 'organic_growth')
        values = {row['text']: row for row in data['sources']}
        current, previous = values['2.2%'], values['4.1%']
        self.assertEqual(data['periods'][current['period_id']]['period_end'], '2026-09-30')
        self.assertEqual(data['periods'][previous['period_id']]['period_end'], '2025-09-30')
        self.assertEqual(current['scope'], 'company')
        self.assertEqual(current['locator']['column'], 2)
        self.assertEqual(previous['locator']['column'], 3)
        self.assertEqual([basis['text'] for basis in current['period_basis']],
                         ['Three Months Ended September 30', '2026'])
        claim = {'kind': 'reported_fact', 'metric': 'organic_growth', 'horizon': 'historical',
                 'scope': 'company', 'duration': 'quarter', 'period_id': current['period_id'],
                 'statement': 'Odnotowano wzrost.', 'value': '2.2%',
                 'citations': [{'source_id': current['id'], 'quote': '2.2%'}]}
        ai.validate_response({'cik': 123, 'claims': [claim]}, data)
        claim['citations'][0]['quote'] = '4.1%'
        with self.assertRaises(ai.ResponseValidationError) as error:
            ai.validate_response({'cik': 123, 'claims': [claim]}, data)
        self.assertEqual(error.exception.details['code'], 'quote_mismatch')

    def test_bold_heading_scope_survives_ai_projection_and_region_is_distinct(self):
        html = ('<p><b>Consolidated Results — First Quarter of 2026</b></p>'
                '<p>Net revenue grew 4.1%. Organic net revenue grew 2.2%.</p>'
                '<h2>Emerging Markets</h2><p>Organic net revenue grew 4.0% in the second quarter of 2026.</p>')
        data = ai.build_input(material(html), SNAPSHOT, 123, 'organic_growth')
        company = next(row for row in data['sources'] if row['source_role'] == 'excerpt' and '2.2%' in row['text'])
        region = next(row for row in data['sources'] if row['source_role'] == 'excerpt' and '4.0%' in row['text'])
        self.assertIn('Consolidated Results', company['scope_basis']['text'])
        self.assertEqual(data['periods'][company['period_id']]['fiscal_quarter'], '2026-Q1')
        self.assertEqual((region['scope'], region['scope_detail']), ('segment', 'region'))
        self.assertEqual(data['periods'][region['period_id']]['fiscal_quarter'], '2026-Q2')

    def test_publication_date_and_ambiguous_sections_do_not_fill_missing_period(self):
        html = ('<h2>Quarter and Full Year Results</h2><p>Organic net revenue grew 4.0%.</p>'
                '<h2>Outlook</h2><p>Organic net revenue grew 5.2% in the fiscal year ended December 31, 2025.</p>'
                '<h2>Results</h2><p>Organic net revenue grew 3.0% in the nine months ended September 30, 2026.</p>')
        candidates = document(html)['candidates']
        sources_by_rate = {rate: next(row['source_map']['excerpt'] for row in candidates if rate in row['excerpt'])
                           for rate in ('4.0%', '5.2%', '3.0%')}
        self.assertEqual(sources_by_rate['4.0%']['period_basis'], [])
        self.assertEqual(sources_by_rate['4.0%']['scope'], 'unknown')
        self.assertTrue(sources_by_rate['5.2%']['forecast'])
        self.assertEqual(sources_by_rate['5.2%']['period']['duration'], 'annual')
        self.assertEqual(sources_by_rate['3.0%']['period']['duration'], 'nine_months')

    def test_unmapped_table_does_not_inherit_surrounding_section_period(self):
        html = ('<h2>Consolidated Results, first quarter of 2026</h2><table>'
                '<tr><td rowspan="2">Organic net revenue grew 4.0%.</td><td>2025</td></tr></table>')
        [candidate] = document(html)['candidates']
        self.assertEqual(candidate['source_map']['excerpt']['period_basis'], [])
        self.assertIsNone(candidate['period_end'])

    def test_one_data_cell_spanning_two_periods_is_unassigned(self):
        merged = TABLE.replace('<td>2.2%</td><td>4.1%</td>', '<td colspan="2">2.2%</td>')
        [candidate] = document(merged)['candidates']
        self.assertEqual(candidate['source_map']['excerpt']['period_basis'], [])
        self.assertNotIn('column', candidate['source_map']['excerpt']['locator'])

    def test_reprocess_and_historical_trace_preserve_cache_and_diagnostic(self):
        html = TABLE + '<h2>Results</h2><p>Organic net revenue grew 4.0%.</p>'
        with TemporaryDirectory() as temp, patch.dict(os.environ, {'LOCALAPPDATA': temp}):
            root = Path(temp) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            original = material(html)
            doc = original['documents'][0]
            legacy = copy.deepcopy(original)
            legacy['documents'][0]['candidates'] = [
                {'scope': 'unknown', 'period_end': None, 'fiscal_quarter': None}
                for _ in doc['candidates']
            ]
            path = sources._report_path(ROW)
            sources._save_json(path, legacy)
            cache = root / f"da-source-{doc['id']}.json"
            sources._save_json(cache, {'payload': html})
            before = cache.read_bytes()
            sources._save_json(root / ai.WORKING, CATALOGUE)
            request_id = 'e' * 32
            diagnostic = ai._diagnostic_path(request_id)
            source = {'id': 's65', 'text': 'Organic net revenue grew 4.0%.', 'scope': 'unknown'}
            sources._save_json(diagnostic, {'schema_version': 1, 'request_id': request_id,
                                            'replay': {'input': {'cik': 123, 'sources': [source]}}})
            old_diagnostic = diagnostic.read_bytes()
            with (redirect_stdout(io.StringIO()), patch('socket.socket', side_effect=AssertionError)):
                self.assertEqual(sources.main(['SYN.A', '--exchange', 'NYSE', '--reprocess']), 0)
            result = sources._read_optional(path)
            self.assertEqual(result['ranking_version'], 3)
            self.assertEqual(result['context_quality']['before']['with_location'], 0)
            self.assertGreater(result['context_quality']['after']['with_period'], 0)
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError)):
                self.assertEqual(ai.main(['SYN.A', '--exchange', 'NYSE', '--trace-source', 's65',
                                          '--diagnostic-id', request_id]), 0)
            traced = json.loads(output.getvalue())
            self.assertEqual(traced['saved_period_ids'], [])
            self.assertEqual(traced['exact_text_matches'], 1)
            self.assertEqual(traced['candidate_locations'][0]['document_id'], doc['id'])
            self.assertEqual(cache.read_bytes(), before)
            self.assertEqual(diagnostic.read_bytes(), old_diagnostic)

    def test_trace_finds_memory_citation_without_using_it_as_a_period(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, {'LOCALAPPDATA': temp}):
            root = Path(temp) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            sources._save_json(root / ai.WORKING, CATALOGUE)
            sources._save_json(sources._report_path(ROW), {**REPORT, 'documents': []})
            [entry_id] = ai.CompanyMemory(root / ai.MEMORY_DATABASE).append(123, [transaction()])
            request_id = 'f' * 32
            sources._save_json(ai._diagnostic_path(request_id), {
                'schema_version': 1, 'request_id': request_id, 'replay': {'input': {
                    'cik': 123, 'sources': [{'id': 's33', 'text': SOURCE['quote']}],
                }},
            })
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError)):
                self.assertEqual(ai.main(['SYN.A', '--exchange', 'NYSE', '--trace-source', 's33',
                                          '--diagnostic-id', request_id]), 0)
            traced = json.loads(output.getvalue())
            self.assertEqual(traced['saved_period_ids'], [])
            [match] = traced['candidate_locations']
            self.assertEqual((match['origin'], match['entry_id'], match['locator']), ('memory', entry_id, 'p. 31'))


if __name__ == '__main__':
    unittest.main()
