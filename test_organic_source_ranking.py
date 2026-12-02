import io
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dziki_analityk_sources as sources
from organic_source_ranking import candidate_fragments, rank_documents
from test_dziki_analityk import CATALOGUE, ROW


CLAIM = ('Total company organic net revenue grew 7.3% in the quarter ended September 30, 2026 '
         'compared with September 30, 2025.')


def document(key, passages, hint='2026-09-30'):
    return {'id': key, 'url': f'https://example.org/{key}', 'source': 'SEC',
            'publication_date': '2026-11-15', 'period_end_hint': hint,
            'candidates': candidate_fragments(passages)}


class RankingTests(unittest.TestCase):
    def test_scans_past_first_100_and_limits_only_shortlist(self):
        weak = [f'Acquisition reference number {index}.' for index in range(150)]
        report = rank_documents([document('one', weak + [CLAIM])])
        self.assertEqual(len(report['ranked_fragments']), 151)
        self.assertEqual(len(report['shortlist']), 20)
        self.assertEqual(report['shortlist'][0]['excerpt'], CLAIM)
        self.assertEqual(report['shortlist'][0]['status'], 'requires_review')

    def test_deduplicates_both_within_document_and_between_sources(self):
        report = rank_documents([document('one', [CLAIM, CLAIM]), document('two', [CLAIM])])
        [candidate] = report['ranked_fragments']
        self.assertEqual({source['document_id'] for source in candidate['sources']}, {'one', 'two'})
        self.assertEqual(len(candidate['sources']), 2)
        self.assertTrue(all(source['url'] and source['publication_date'] for source in candidate['sources']))

    def test_classifies_annual_quarter_segment_forecast_and_adjustments(self):
        passages = [
            CLAIM,
            'Full-year total company organic net revenue increased 5% year over year.',
            'Annual outlook expects organic sales growth of 20%.',
            'North America segment organic sales increased 30% in the quarter.',
            'Reconciliation excludes acquisition, divestiture and currency effects.',
            'Consolidated comparable net revenue reconciliation for the full year was USD 100 million versus USD 90 million.',
        ]
        rows = {row['excerpt']: row for row in candidate_fragments(passages)}
        self.assertEqual([rows[line]['category'] for line in passages[:4]],
                         ['quarter', 'annual', 'forecast', 'segment'])
        self.assertEqual(set(rows[passages[4]]['kinds']), {'acquisitions', 'divestitures', 'currency'})
        self.assertEqual(rows[passages[1]]['ttm_candidate'], 'reported_rate_candidate')
        self.assertEqual(rows[passages[5]]['ttm_candidate'], 'comparable_revenue_candidate')
        self.assertIsNone(rows[CLAIM]['ttm_candidate'])

    def test_date_hint_multiple_periods_and_unrelated_date_are_not_inferred(self):
        rows = candidate_fragments([
            'On September 30, 2026, we disclosed annual organic net revenue growth of 10%.',
            'Organic sales increased 10% for the quarter and 8% for the full year ended September 30, 2026.',
            'Consolidated organic sales growth was 10% for the nine months ended September 30, 2026.',
        ])
        by_category = {row['category']: row['period_end'] for row in rows}
        self.assertEqual(by_category, {'annual': None, 'unknown': None, 'nine_months': '2026-09-30'})

    def test_possible_conflicts_only_for_same_explicit_period_and_scope(self):
        other = CLAIM.replace('7.3%', '9.2%')
        forecast = other.replace('grew', 'expects growth of')
        prior_year = other.replace('2025', '2024').replace('2026', '2025')
        weak = 'Total company organic net revenue grew 12% in the quarter.'
        segment = other.replace('Total company', 'Europe segment')
        report = rank_documents([document('one', [CLAIM]), document('two', [other, prior_year, forecast, weak, segment])])
        conflict = {row['excerpt'] for row in report['ranked_fragments'] if row.get('possible_conflict')}
        self.assertEqual(conflict, {CLAIM, other})

    def test_argentina_threshold_group_preserves_variants_below_actual_results(self):
        notes = [
            'Organic Net Revenue excludes the impact of price increases exceeding 26% in Argentina.',
            'In Argentina, Organic Net Revenue excludes price increases above 26%.',
            'Price increases greater than 26.0% in Argentina were excluded from Organic Net Revenue.',
        ]
        actual = ('In the first quarter of 2026, total company Organic Net Revenue grew 4.1% '
                  'and reported revenue rose 7.8%.')
        rows = rank_documents([document(str(index), [note, actual]) for index, note in enumerate(notes)])
        self.assertEqual(len(rows['ranked_fragments']), 2)
        result, threshold = rows['ranked_fragments']
        self.assertEqual((result['content_type'], result['percentages'], result['fiscal_quarter']),
                         ('actual_result', ['4.1'], '2026-Q1'))
        self.assertEqual(result['context_percentages'], ['4.1', '7.8'])
        self.assertEqual((threshold['content_type'], threshold['percentages']), ('methodology', []))
        self.assertEqual({source['excerpt'] for source in threshold['sources']}, set(notes))

    def test_table_columns_and_section_periods_remain_separate(self):
        html = """
        <h2>Consolidated Results</h2>
        <table><tr><th>Measure</th><th>Quarter ended December 31, 2025</th>
        <th>Full year ended December 31, 2025</th></tr>
        <tr><td>Organic Net Revenue growth</td><td>3.1%</td><td>5.2%</td></tr></table>
        <h2>2026 Outlook</h2><p>Organic Net Revenue growth is projected at 7%.</p>
        <h2>Company-wide first quarter of 2026</h2><p>Organic Net Revenue grew 4%.
        This measure excludes acquisitions.</p>
        """
        rows = candidate_fragments(sources._parse_html(html).passages)
        quarter, = [row for row in rows if row['percentages'] == ['3.1']]
        annual, = [row for row in rows if row['percentages'] == ['5.2']]
        named, = [row for row in rows if row['percentages'] == ['4']]
        projected, = [row for row in rows if 'projected' in row['excerpt']]
        self.assertEqual((quarter['duration'], quarter['period_end']), ('quarter', '2025-12-31'))
        self.assertEqual((annual['duration'], annual['period_end']), ('annual', '2025-12-31'))
        self.assertEqual(named['fiscal_quarter'], '2026-Q1')
        self.assertIn('excludes acquisitions', named['context']['after'])
        self.assertEqual(projected['content_type'], 'forecast')

    def test_period_from_previous_sentence_in_same_paragraph(self):
        passage = ('Total company net revenues rose in the fourth quarter of 2025. '
                   'Organic Net Revenue increased 6%.')
        [result] = candidate_fragments([passage])
        self.assertEqual((result['fiscal_quarter'], result['period_source']), ('2025-Q4', 'previous_sentence'))
        self.assertIsNone(result['period_end'])

    def test_shortlist_reserves_four_quarters_and_ttm_candidates(self):
        periods = ['fourth quarter of 2025', 'first quarter of 2026', 'second quarter of 2026',
                   'third quarter of 2026']
        rows = [f'Total company organic net revenue grew {index + 2}% in the {period}.'
                for index, period in enumerate(periods)]
        rows += [f'Total company organic net revenue grew {index}% in the third quarter of 2026.'
                 for index in range(10, 40)]
        rows += [
            'Group-wide organic net revenue increased 11% for the trailing twelve months ended September 30, 2026.',
            'Consolidated comparable organic revenues reconciliation for the full year was USD 100 million versus USD 90 million.',
            'For six months ended June 30, 2026, organic net revenue grew 13%.',
            'The company reaffirms organic sales growth of 5% for 2026.',
        ]
        report = rank_documents([document('one', rows)])
        shortlist = report['shortlist']
        self.assertEqual(len(shortlist), 20)
        self.assertEqual({row['fiscal_quarter'] for row in shortlist if row['fiscal_quarter']},
                         {'2025-Q4', '2026-Q1', '2026-Q2', '2026-Q3'})
        self.assertEqual({row['duration'] for row in shortlist if row['ttm_candidate']}, {'ttm', 'annual'})
        self.assertTrue(all(row['ttm_comparability'] == 'requires_review' for row in shortlist
                            if row['ttm_candidate']))
        full = {row['excerpt']: row for row in report['ranked_fragments']}
        self.assertEqual(full[rows[-1]]['category'], 'forecast')
        self.assertIsNone(full[rows[-2]]['ttm_candidate'])

    def test_encoding_headers_meta_bom_and_legacy_mojibake(self):
        sentence = 'Mondelēz – “organic net revenue”'
        self.assertEqual(sources._decode_document(sentence.encode('utf-8-sig'), 'text/html'), sentence)
        self.assertEqual(sources._decode_document(sentence.encode('utf-16'), 'text/html'), sentence)
        markup = '<meta charset="windows-1252"><p>Mondeléz – “organic net revenue”</p>'
        self.assertEqual(sources._decode_document(markup.encode('cp1252'), 'text/html'), markup)
        self.assertEqual(sources._decode_document(markup.encode('cp1252'),
                                                 'text/html; charset=windows-1252'), markup)
        self.assertEqual(sources._parse_html('MondelÄ“z â€“ organic').text, 'Mondelēz – organic')
        self.assertIn('�', sources._parse_html('broken � text').text)

    def test_reprocess_cli_is_offline_and_preserves_approved_package(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            root = Path(temporary) / 'DzikiRadar' / 'dane'
            root.mkdir(parents=True)
            body = f'<p>{CLAIM}</p>'
            url = 'https://example.org/release'
            identifier = sources._digest(url)
            original = {'schema_version': 1, 'listing': sources._identity(ROW), 'attempts': 19,
                        'documents': [{'id': identifier, 'url': url, 'sha256': sources._digest(body),
                                       'source': 'SEC', 'publication_date': '2026-11-15',
                                       'period_end_hint': '2026-09-30', 'candidates': []}]}
            sources._save_json(root / sources.WORKING, CATALOGUE)
            sources._save_json(sources._report_path(ROW), original)
            cache = root / f'da-source-{identifier}.json'
            sources._save_json(cache, {'payload': body})
            approved = root / sources.EVIDENCE
            approved.write_bytes(b'prior private evidence')
            stdout = io.StringIO()
            args = ['SYN.A', '--exchange', 'NYSE', '--reprocess']
            with (redirect_stdout(stdout), patch('socket.socket', side_effect=AssertionError),
                  patch.object(sources, '_stored_key', side_effect=AssertionError),
                  patch('builtins.input', side_effect=AssertionError)):
                self.assertEqual(sources.main(args), 0)
                updated = sources._read_optional(sources._report_path(ROW))
                cache.unlink()
                self.assertEqual(sources.main(args), 1)
            self.assertIn('dokument 1/1', stdout.getvalue())
            self.assertEqual(updated['last_run']['attempts'], 0)
            self.assertEqual(updated['attempts'], 19)
            self.assertEqual(updated['shortlist'][0]['excerpt'], CLAIM)
            self.assertEqual(sources._read_optional(sources._report_path(ROW)), updated)
            self.assertEqual(approved.read_bytes(), b'prior private evidence')


if __name__ == '__main__':
    unittest.main()
