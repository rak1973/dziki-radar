import copy
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import odkrywca_identity as registry


LEI = 'lei:5493001KJTIIGC8Y1R12'
LOCAL = 'local:f5bee787-94e3-48b0-8d0d-b6796be33a30'


def listing(symbol, exchange='NYSE', share_class=None):
    return {'ticker': symbol.replace('.', '-'), 'listing_symbol': symbol, 'exchange': exchange,
            'share_type': 'equity', 'share_class': share_class, 'share_series': None,
            'company_name': 'Prawie identyczna nazwa', 'extra_field': {'keep': True}}


def catalogue(*rows):
    return {'schema_version': 1, 'document_type': 'paumotu_working_universe',
            'coverage_complete': False, 'generated_at': '2026-12-03T18:00:00+00:00', 'companies': list(rows)}


def sec(*rows):
    return {'fetched_at': '2026-12-03T16:00:00+00:00',
            'payload': json.dumps({'fields': registry.SEC_FIELDS, 'data': list(rows)})}


def review(row, *identifiers):
    return {'listing': registry._identity(row), 'identifiers': list(identifiers), 'verified': True,
            'reviewed_on': '2026-12-03', 'reviewed_by': 'synthetic', 'source': 'oficjalny rejestr – test',
            'basis': 'Sprawdzono stronę emitenta, giełdę i klasę akcji.'}


def reviews(*rows):
    return {'schema_version': 1, 'links': list(rows)}


class IdentityTests(unittest.TestCase):
    def test_groups_classes_and_exchanges_by_cik_but_not_similar_names(self):
        a, b = listing('DUAL.A', share_class='A'), listing('DUAL.B', 'NASDAQ', 'B')
        other = listing('DUALX')
        result = registry.build_registry(catalogue(a, b, other), sec(
            [11, 'Synthetic', 'DUAL-A', 'NYSE'], [11, 'Synthetic', 'DUAL.B', 'Nasdaq'],
            [22, 'Synthetic', 'DUALX', 'NYSE'], [33, 'OTC', 'OTC', None],
        ))
        self.assertEqual(result['summary']['identified_issuers'], 2)
        self.assertEqual(result['summary']['multi_listing_issuers'], 1)
        self.assertTrue(result['summary']['identity_complete'])
        self.assertFalse(result['summary']['coverage_complete'])
        self.assertEqual([item['listing'] for item in result['issuers'][0]['listings']], [a, b])

    def test_conflict_between_exact_sec_sources_and_wrong_listing_report(self):
        a, b = listing('AAA'), listing('BBB')
        def report(row):
            return 'synthetic.json', {'schema_version': 1, 'listing': registry._identity(a), 'cik': 22}
        result = registry.build_registry(catalogue(a, b), sec([11, 'Synthetic', 'AAA', 'NYSE']), report_for=report)
        self.assertEqual(result['summary']['conflicting_listings'], 2)
        self.assertEqual(result['review_queue'][0]['reason'], ['conflicting_identifiers'])
        self.assertEqual(result['review_queue'][1]['reason'], ['listing_report_mismatch'])

    def test_multiple_candidates_wrong_venue_and_missing_id_stay_in_queue(self):
        a, b, c = listing('AAA'), listing('BBB'), listing('CCC')
        cache = sec([11, 'Synthetic', 'AAA', 'NYSE'], [22, 'Wrong', 'AAA', 'NYSE'],
                    [11, 'Synthetic', 'BBB', 'NASDAQ'])
        result = registry.build_registry(catalogue(a, b, c), cache)
        self.assertEqual(result['summary']['unresolved_listings'], 3)
        self.assertEqual(result['summary']['conflicting_listings'], 1)
        self.assertEqual([item['listing'] for item in result['review_queue']], [a, b, c])
        self.assertEqual(result['review_queue'][0]['reason'], ['ambiguous_sec_map'])

    def test_manual_lei_and_local_uuid_resolve_non_sec_listings_and_preserve_proof(self):
        a, b, c = listing('FIRST'), listing('SECOND'), listing('THIRD')
        packet = reviews(review(a, LEI, LOCAL), review(b, LEI), review(c, LOCAL),
                         review(listing('MISSING'), LOCAL))
        result = registry.build_registry(catalogue(a, b, c), review=packet)
        [issuer] = result['issuers']
        self.assertEqual(issuer['issuer_id'], LOCAL)
        self.assertEqual(issuer['identifiers'], [LOCAL, LEI])
        self.assertEqual(len(issuer['listings']), 3)
        self.assertEqual(issuer['listings'][0]['evidence'][0]['method'], 'manual_verified')
        self.assertEqual(result['summary']['unmatched_manual_links'], 1)

    def test_shared_manually_verified_lei_does_not_merge_two_different_ciks(self):
        a, b = listing('FIRST'), listing('SECOND')
        result = registry.build_registry(catalogue(a, b), sec([11, 'A', 'FIRST', 'NYSE'], [22, 'B', 'SECOND', 'NYSE']),
                                         reviews(review(a, LEI), review(b, LEI)))
        self.assertEqual(result['issuers'], [])
        self.assertEqual([row['reason'] for row in result['review_queue']], [['conflicting_issuer_group']] * 2)

    def test_invalid_manual_identifier_or_unverified_review_rejected(self):
        a = listing('FIRST')
        for link in (review(a, 'lei:5493001KJTIIGC8Y1R11'), review(a, 'local:not-uuid'),
                     review(a, LOCAL) | {'verified': False}):
            with self.subTest(link=link), self.assertRaises(registry.UniverseError):
                registry.build_registry(catalogue(a), review=reviews(link))

    def test_offline_preview_atomic_apply_and_backup(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            folder = Path(temporary) / 'DzikiRadar' / 'dane'
            folder.mkdir(parents=True)
            a = listing('AAA')
            path = folder / registry.WORKING
            registry._save_json(path, catalogue(a))
            before = path.read_bytes()
            report_path = registry._report_path(a)
            registry._save_json(report_path, {'schema_version': 1, 'listing': registry._identity(a), 'cik': 11})
            report_before = report_path.read_bytes()
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch('builtins.input', return_value='TAK')):
                self.assertEqual(registry.main([]), 0)
                self.assertIn('Zidentyfikowani emitenci: 1', output.getvalue())
                self.assertFalse((folder / registry.OUTPUT).exists())
                self.assertEqual(registry.main(['--apply']), 0)
                previous = (folder / registry.OUTPUT).read_bytes()
                registry._save_json(folder / registry.REVIEW, reviews(review(a, LEI)))
                self.assertEqual(registry.main(['--apply']), 0)
                self.assertEqual((folder / registry.BACKUP).read_bytes(), previous)
                current = (folder / registry.OUTPUT).read_bytes()
                registry._save_json(folder / registry.REVIEW, reviews(review(a, LEI, LOCAL)))
                save = registry._save_json
                def fail_save(target, data):
                    if target.name == registry.OUTPUT:
                        raise OSError('synthetic')
                    save(target, data)
                with patch.object(registry, '_save_json', side_effect=fail_save):
                    self.assertEqual(registry.main(['--apply']), 1)
                self.assertEqual((folder / registry.OUTPUT).read_bytes(), current)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(report_path.read_bytes(), report_before)


if __name__ == '__main__':
    unittest.main()
