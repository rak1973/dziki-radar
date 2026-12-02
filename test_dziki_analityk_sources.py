import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import dziki_analityk_sources as sources
from dziki_analityk import analyze
from test_dziki_analityk import DAY, ROW
from test_organic_growth import QUARTERS, evidence


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
MAP = {'fields': ['cik', 'name', 'ticker', 'exchange'], 'data': [[123, 'Synthetic', 'SYN-A', 'NYSE']]}
FILING = '0000000123-26-000001'
BASE = f'{sources.ARCHIVE}123/{FILING.replace("-", "")}/'
IR = 'https://ir.synthetic.example/earnings.html'
BODY = ('<html><p>Organic Net Revenue increased 35% and another period was 25%.</p>'
        '<p>Net revenue on a comparable basis is organic.</p>'
        '<p>Excludes the revenue from an acquisition.</p><p>No divestitures.</p>'
        '<p>Calculated at constant currency using prior-year FX rates.</p></html>')


class SourceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.directory = Path(temporary.name) / 'DzikiRadar' / 'dane'
        self.directory.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.object(sources.time, 'sleep').start()

    def collector(self, count=30, **overrides):
        import json
        self.client = Mock()
        self.client.income_statement.return_value = [{'symbol': 'SYN-A', 'cik': '0000000123',
                                                      'date': '2026-09-30', 'revenue': 100}]
        self.responses = {
            sources.SEC_MAP: (200, json.dumps(MAP)),
            sources.SEC_DATA + 'CIK0000000123.json': (200, json.dumps({
                'cik': '123', 'tickers': ['SYN-A'], 'filings': {'recent': {
                    'accessionNumber': [FILING], 'primaryDocument': ['release.htm'], 'form': ['6-K'],
                    'reportDate': ['2026-09-30'], 'filingDate': ['2026-11-15'], 'items': [''],
                }},
            })),
            BASE + FILING + '-index.htm': (200, '<table><tr><td>EX-99.1</td>'
                                         '<td><a href="release.htm">Report</a></td></tr></table>'),
            BASE + 'release.htm': (200, BODY),
            IR: (200, BODY),
        } | overrides
        self.transport = Mock(side_effect=lambda url, agent: self.responses[url])
        return sources.Collection(sources.Budget(count), 'Synthetic test test@example.com',
                                  get=self.transport, now=NOW)

    def test_collection_foreign_exhibit_ir_and_fmp_are_unverified_and_cached(self):
        cache = self.collector()
        config = {'schema_version': 1, 'cik': 123, 'official_host': 'ir.synthetic.example',
                  'official_site_confirmed': True,
                  'documents': [{'url': IR, 'publication_date': '2026-11-15'}]}
        report = sources.collect(ROW, cache, config, lambda: self.client)
        self.assertEqual(report['attempts'], 7)
        self.assertEqual({doc['url'] for doc in report['documents']}, {IR, BASE + 'release.htm'})
        self.assertTrue(report['intervention_required'])
        self.assertTrue(all(fact['status'] == 'consolidated_context' for fact in report['financial_context']))
        self.assertIn('organic', {row['kind'] for row in report['documents'][0]['candidates']})
        self.assertIn('acquisitions', {row['kind'] for row in report['documents'][0]['candidates']})
        repeat = self.collector()
        self.assertEqual(sources.collect(ROW, repeat, config, lambda: self.client)['attempts'], 0)
        self.transport.assert_not_called()
        self.client.income_statement.assert_not_called()
        self.assertFalse((self.directory / sources.EVIDENCE).exists())

    def test_identity_conflicts_and_wrong_venue_do_not_trigger_fmp(self):
        for listing, mapping in (
            (ROW | {'exchange': 'NASDAQ'}, MAP),
            (ROW, MAP | {'data': MAP['data'] + [[456, 'Wrong', 'SYN.A', 'NYSE']]}),
        ):
            with self.assertRaises(sources.AnalysisError):
                sources.resolve_issuer(listing, mapping)
        collection = self.collector(**{sources.SEC_DATA + 'CIK0000000123.json': (200, '{"cik":456}')})
        with self.assertRaises(sources.AnalysisError):
            sources.collect(ROW, collection, None, lambda: self.client)
        self.client.income_statement.assert_not_called()

    def test_shared_budget_includes_fmp_and_sec_and_stops_on_429(self):
        collection = self.collector(3)
        report = sources.collect(ROW, collection, None, lambda: self.client)
        self.assertEqual(report['attempts'], 3)
        self.assertEqual(self.transport.call_count, 2)
        self.client.income_statement.assert_called_once()
        self.assertEqual(report['documents'], [])
        (self.directory / ('da-source-' + sources._digest(sources.SEC_MAP) + '.json')).unlink()
        blocked = self.collector(**{sources.SEC_MAP: (429, None)})
        self.assertIsNone(blocked.fetch(sources.SEC_MAP, days=1, provider='SEC'))
        self.assertIsNone(blocked.fetch(BASE + 'release.htm', days=1, provider='SEC'))
        blocked.get.assert_called_once()

    def test_constant_currency_only_is_discovery_not_verified_evidence(self):
        snippets = sources.candidate_fragments(['Constant currency sales +12%.'])
        self.assertTrue(snippets)
        self.assertNotIn('organic', {row['kind'] for row in snippets})
        self.assertTrue(all(row['status'] == 'requires_review' for row in snippets))

    def review(self):
        report = sources.collect(ROW, self.collector(), None, lambda: self.client)
        original = evidence()['quarters'][-1]['observation']
        claim = {**original, 'document_id': report['documents'][0]['id'], 'slot': QUARTERS[-1][1],
                 'excerpt': 'Organic Net Revenue increased 35% and another period was 25%.',
                 'basis': {'currency': 'USD', 'definition': 'Net revenue on a comparable basis is organic.',
                           'adjustments': {
                               'acquisitions': {'treatment': 'adjusted', 'explanation':
                                                'Excludes the revenue from an acquisition.'},
                               'divestitures': {'treatment': 'confirmed_no_effect', 'explanation': 'No divestitures.'},
                               'currency': {'treatment': 'adjusted', 'explanation':
                                            'Calculated at constant currency using prior-year FX rates.'},
                           }}}
        review = {'schema_version': 1, 'listing': sources._identity(ROW), 'cik': 123,
                  'quarters': [dict(zip(('start', 'end'), period[:2])) for period in QUARTERS],
                  'observations': [claim]}
        return report, review

    def test_review_hands_off_verified_observation_with_excerpt_and_url(self):
        report, review = self.review()
        organic = sources.build_verified(ROW, report, review, NOW.date())
        verification = organic['quarters'][-1]['observation']['verification']
        self.assertEqual(verification['status'], 'user_verified')
        self.assertEqual(verification['document_url'], BASE + 'release.htm')
        self.assertIn('35%', verification['excerpt'])
        packet = sources._merge_verified(ROW, None, organic, NOW.date())
        self.assertEqual(analyze(ROW, packet, as_of=DAY)['summary']['points'], 10)
        self.assertEqual(analyze(ROW, packet, as_of=DAY)['summary']['assessed_max'], 13)
        changed = sources.build_verified(ROW, report, review, NOW.date())
        changed['quarters'][-1]['observation']['percent'] = 25
        with self.assertRaises(sources.AnalysisError):
            sources._merge_verified(ROW, packet, changed, NOW.date())

    def test_rejects_conflict_wrong_period_missing_adjustment_and_fake_excerpt(self):
        report, review = self.review()
        [claim] = review['observations']
        for observations in (
            [claim, claim | {'percent': 25}],
            [claim | {'previous': {'start': '2025-03-01', 'end': '2025-06-30'}}],
            [claim | {'excerpt': 'Fake 35% claim'}],
            [claim | {'basis': claim['basis'] | {'adjustments': {}}}],
            [],
        ):
            with self.subTest(observations=observations), self.assertRaises(sources.AnalysisError):
                sources.build_verified(ROW, report, review | {'observations': observations}, NOW.date())


if __name__ == '__main__':
    unittest.main()
