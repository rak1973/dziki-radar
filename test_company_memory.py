import io
import json
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from company_memory import CompanyMemory, CompanyMemoryError, SCHEMA_VERSION
import dziki_analityk_memory as cli
from dziki_analityk_sources import _identity, _report_path
from paumotu_universe import _save_json
from test_dziki_analityk import CATALOGUE, ROW


KNOWN = '2026-11-15'
SOURCE = {'url': 'https://example.org/report.htm', 'published_on': '2026-11-01',
          'quote': 'We acquired Synthetic Business in March 2023.', 'locator': 'p. 31',
          'document_id': 'synthetic'}
REVIEW = {'on': '2026-11-10', 'by': 'Synthetic reviewer', 'reason': 'Compared with the filed note.'}


def transaction(**fields):
    return {'kind': 'acquisition', 'assertion': 'fact', 'status': 'verified',
            'knowledge_date': KNOWN, 'subject': 'synthetic-acquisition', 'summary': 'Historical acquisition.',
            'details': {'counterparty_or_business': 'Synthetic Business', 'announced_on': '2022-12-01',
                        'closed_on': '2023-03-05', 'consolidation_on': '2023-03-01'},
            'sources': [SOURCE], 'review': REVIEW, **fields}


def scopes(**fields):
    return {'kind': 'scope_comparability', 'subject': 'reported-revenue-scope', 'assertion': 'unknown',
            'status': 'unknown', 'knowledge_date': KNOWN, 'summary': 'The historical scope is unclear.',
            'details': {'current': {'start': '2026-01-01', 'end': '2026-09-30'},
                        'previous': {'start': '2025-01-01', 'end': '2025-09-30'},
                        'assessment': 'unknown'}, **fields}


class CompanyMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / cli.DATABASE
        self.memory = CompanyMemory(self.path)

    def test_persistence_deduplication_citations_and_issuer_isolation(self):
        self.assertEqual(self.memory.snapshot(1, known_on=KNOWN)['entries'], [])
        self.assertFalse(self.path.exists())
        source2 = SOURCE | {'quote': 'Another exact quote.'}
        ids = self.memory.append(1, [transaction(sources=[SOURCE, source2, SOURCE])])
        self.assertEqual(ids, self.memory.append(1, [transaction(sources=[source2, SOURCE])]))
        self.memory.append(2, [transaction()])
        reopened = CompanyMemory(self.path)
        result = reopened.snapshot(1, known_on=KNOWN)
        self.assertEqual((result['schema_version'], result['cik']), (SCHEMA_VERSION, 1))
        [entry] = result['entries']
        self.assertEqual({source['quote'] for source in entry['sources']}, {SOURCE['quote'], source2['quote']})
        self.assertEqual(entry['details']['consolidation_on'], '2023-03-01')
        self.assertEqual(entry['assertion'], 'fact')
        self.assertNotEqual(reopened.snapshot(2, known_on=KNOWN)['entries'][0]['id'], entry['id'])

    def test_old_transaction_does_not_imply_comparable_scope(self):
        self.memory.append(1, [transaction()])
        self.assertEqual(self.memory.snapshot(1, kind='scope_comparability', known_on=KNOWN)['entries'], [])
        self.memory.append(1, [scopes()])
        [scope] = self.memory.snapshot(1, kind='scope_comparability', known_on=KNOWN)['entries']
        self.assertEqual(scope['details']['assessment'], 'unknown')
        self.assertEqual(scope['sources'], [])

    def test_statuses_methodology_structure_and_revenue_impact(self):
        shared = {'knowledge_date': KNOWN, 'summary': 'Synthetic fixture.'}
        entries = [
            shared | {'kind': kind, 'subject': kind, 'assertion': 'interpretation', 'status': 'reviewed',
                      'details': {'previous': 'Old', 'new': 'New', 'effective_from': '2025-01-01'},
                      'review': REVIEW, 'sources': [SOURCE]}
            for kind in ('organic_methodology', 'structure_change', 'segment_change')
        ]
        entries += [
            transaction(kind='divestiture', subject='synthetic-divestiture',
                        details={'counterparty_or_business': 'Synthetic disposal', 'deconsolidation_on': '2026-01-01'}),
            shared | {'kind': 'revenue_impact', 'subject': 'net-revenue', 'assertion': 'candidate',
                      'status': 'pending', 'sources': [SOURCE],
                      'details': {'transaction_subject': 'synthetic-acquisition', 'value': '2.30', 'unit': 'pp',
                                  'period': {'start': '2026-01-01', 'end': '2026-09-30'}}},
        ]
        self.memory.append(1, entries)
        result = self.memory.snapshot(1, known_on=KNOWN)['entries']
        self.assertEqual({row['kind'] for row in result}, {row['kind'] for row in entries})
        [impact] = self.memory.snapshot(1, kind='revenue_impact', known_on=KNOWN)['entries']
        self.assertEqual(impact['details']['value'], '2.30')
        self.assertEqual(impact['status'], 'pending')

    def test_history_revision_and_cutoff_keep_contradictions_visible(self):
        candidate = transaction(assertion='candidate', status='pending', review=None)
        [prior, competing] = self.memory.append(1, [candidate, candidate | {'summary': 'A different claim.'}])
        [revision] = self.memory.append(1, [transaction(knowledge_date='2026-12-01', supersedes=prior)])
        def ids(cutoff, history=False):
            return {row['id'] for row in self.memory.snapshot(1, known_on=cutoff, history=history)['entries']}
        self.assertEqual(ids('2026-11-14'), set())
        self.assertEqual(ids(KNOWN), {prior, competing})
        self.assertEqual(ids('2026-12-01'), {revision, competing})
        self.assertEqual(ids('2026-12-01', history=True), {prior, revision, competing})

    def test_invalid_facts_future_sources_and_scope_are_rejected(self):
        invalid = (
            transaction(sources=[]), transaction(status='pending'), transaction(review=None),
            transaction(sources=[SOURCE | {'published_on': '2026-12-01'}]),
            transaction(sources=[SOURCE | {'url': 'https://example.org/?apikey=synthetic'}]),
            scopes(details=scopes()['details'] | {'assessment': 'comparable'}),
        )
        for entry in invalid:
            with self.subTest(entry=entry), self.assertRaises(CompanyMemoryError):
                self.memory.append(1, [entry])
        self.assertFalse(self.path.exists())

    def test_batch_is_rolled_back_on_invalid_revision_and_cannot_cross_issuer(self):
        [prior] = self.memory.append(2, [transaction()])
        with self.assertRaises(CompanyMemoryError):
            self.memory.append(1, [transaction(), transaction(supersedes=prior)])
        self.assertEqual(self.memory.snapshot(1, known_on=KNOWN)['entries'], [])
        self.assertEqual(len(self.memory.snapshot(2, known_on=KNOWN)['entries']), 1)

    def test_foreign_database_is_not_adopted(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE other (id INTEGER)')
        with self.assertRaises(CompanyMemoryError):
            self.memory.append(1, [transaction()])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 0)

    def test_cli_import_and_read_are_offline_and_validate_cik(self):
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.path.parent)}):
            folder = self.path.parent / 'DzikiRadar' / 'dane'
            folder.mkdir(parents=True)
            _save_json(folder / cli.WORKING, CATALOGUE)
            _save_json(_report_path(ROW), {'schema_version': 1, 'listing': _identity(ROW), 'cik': 123})
            inputs = folder / cli.IMPORT
            args = ['SYN.A', '--exchange', 'NYSE']
            with (patch('socket.socket', side_effect=AssertionError),
                  patch('builtins.input', side_effect=['NIE', 'TAK']), redirect_stdout(io.StringIO()) as out):
                _save_json(inputs, {'schema_version': 1, 'cik': 456, 'entries': [transaction()]})
                self.assertEqual(cli.main(args + ['--import-records']), 1)
                _save_json(inputs, {'schema_version': 1, 'cik': 123, 'entries': [transaction()]})
                self.assertEqual(cli.main(args + ['--import-records']), 1)
                self.assertFalse((folder / cli.DATABASE).exists())
                self.assertEqual(cli.main(args + ['--import-records']), 0)
                out.seek(0)
                out.truncate()
                self.assertEqual(cli.main(args + ['--known-on', KNOWN]), 0)
                self.assertEqual(json.loads(out.getvalue())['entries'][0]['status'], 'verified')


if __name__ == '__main__':
    unittest.main()
