import copy
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import odkrywca_screening as screening
from odkrywca_catalogue import exception_record
from odkrywca_identity import build_registry
from test_odkrywca_catalogue import ENTRY, SECOND
from test_odkrywca_identity import LEI, catalogue, listing, review, reviews, sec


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        a = dict(listing('ABIO.A', share_class='A'), sector='Healthcare', industry='Biotechnology')
        b = dict(listing('ABIO.B', 'NASDAQ', 'B'), sector='healthcare', industry=None)
        other = dict(listing('BANK'), sector='Financial Services', industry='Banks')
        missing = dict(listing('BIOTECH'), company_name='Synthetic Biotechnology', sector='Healthcare')
        unknown = dict(listing('UNKNOWN'), sector='Healthcare', industry=' Unknown ')
        self.working = catalogue(a, b, other, missing, unknown, listing('UNRESOLVED', 'AMEX'))
        self.working['coverage'] = {'source': 'FMP Stable company-screener'}
        self.sec_map = sec(
            [11, 'Synthetic', 'ABIO-A', 'NYSE'], [11, 'Synthetic', 'ABIO-B', 'Nasdaq'],
            [22, 'Synthetic', 'BANK', 'NYSE'], [33, 'Synthetic', 'BIOTECH', 'NYSE'],
            [44, 'Synthetic', 'UNKNOWN', 'NYSE'],
        )
        self.review = reviews(review(a, LEI))
        self.registry = build_registry(self.working, self.sec_map, review=self.review)

    def test_broad_checks_entire_catalogue_once_per_issuer(self):
        result = screening.screen(self.working, self.registry, [])
        self.assertEqual(result['summary'], {
            'checked_issuers': 4, 'candidate': 4, 'excluded': 0, 'needs_data': 0,
            'unresolved_listings': 1, 'unmatched_manual_links': 0,
        })
        self.assertEqual(result['review_queue'], self.registry['review_queue'])
        first = result['issuers'][0]
        self.assertEqual(first['identifiers'], ['sec:0000000011', LEI])
        self.assertEqual({row['exchange'] for row in first['listings']}, {'NYSE', 'NASDAQ'})
        self.assertTrue(all(row['extra_field']['keep'] for row in first['listings']))
        self.assertEqual(len(result['candidate_queue']), 4)
        self.assertFalse(result['coverage_complete'])

    def test_targeted_sector_and_multiple_labels(self):
        result = screening.screen(self.working, self.registry, [], mode='targeted', sectors=[' HEALTHCare '])
        self.assertEqual(result['criteria']['sector'], ['healthcare'])
        self.assertEqual((result['summary']['candidate'], result['summary']['excluded']), (3, 1))
        multiple = screening.screen(self.working, self.registry, [], mode='targeted',
                                    sectors=['Healthcare', 'Financial Services'])
        self.assertEqual(multiple['summary']['candidate'], 4)

    def test_biotech_uses_classification_and_reports_missing_or_unknown(self):
        result = screening.screen(self.working, self.registry, [], mode='targeted', industries=['Biotechnology'])
        self.assertEqual([issuer['status'] for issuer in result['issuers']],
                         ['candidate', 'excluded', 'needs_data', 'needs_data'])
        self.assertEqual([issuer['reasons'][0]['code'] for issuer in result['issuers']],
                         ['match', 'outside', 'missing', 'missing'])
        [candidate] = result['candidate_queue']
        self.assertEqual(candidate['issuer_id'], 'sec:0000000011')
        self.assertEqual({hint['symbol'] for hint in candidate['fmp_symbol_hints']}, {'ABIO-A', 'ABIO-B'})
        self.assertEqual(result['sources']['working_catalogue']['snapshot_at'], self.working['generated_at'])
        self.assertEqual(result['sources']['issuer_registry']['evidence_sources']['sec_map_cached_at'],
                         self.sec_map['fetched_at'])

    def test_conflicting_classifications_require_data_unless_another_field_matches(self):
        working = copy.deepcopy(self.working)
        working['companies'][1]['industry'] = 'Banks'
        registry = build_registry(working, self.sec_map, review=self.review)
        result = screening.screen(working, registry, [], mode='targeted', industries=['Biotechnology'])
        self.assertEqual(result['issuers'][0]['status'], 'needs_data')
        self.assertEqual(result['issuers'][0]['reasons'][0]['code'], 'conflict')
        result = screening.screen(working, registry, [], mode='targeted',
                                  sectors=['Healthcare'], industries=['Biotechnology'])
        self.assertEqual(result['issuers'][0]['status'], 'candidate')

    def test_world_exception_uses_alias_and_keeps_unresolved_and_standalone(self):
        linked = exception_record(ENTRY, ticker='SYN', exchange='TSXV', name='Synthetic',
                                  issuer=LEI, basis='Synthetic identity evidence')
        pending = exception_record(SECOND, ticker='SYN2', exchange='TSXV', name='Synthetic')
        standalone = {**pending, 'issuer_identifier': 'sec:0000000099', 'identity_basis': 'Synthetic evidence'}
        result = screening.screen(self.working, self.registry, [linked, pending])
        self.assertEqual(len(result['issuers'][0]['listings']), 3)
        self.assertEqual(result['issuers'][0]['listings'][-1]['catalogue_category'], 'WORLD')
        self.assertEqual(len(result['candidate_queue'][0]['fmp_symbol_hints']), 2)
        self.assertEqual(result['summary']['unresolved_listings'], 2)
        self.assertEqual(result['review_queue'][-1]['reason'], ['unidentified_world_exception'])
        result = screening.screen(self.working, self.registry, [standalone], mode='targeted', sectors=['Healthcare'])
        self.assertEqual(result['issuers'][-1]['issuer_id'], 'sec:0000000099')
        self.assertEqual(result['issuers'][-1]['status'], 'needs_data')

    def test_repeatable_and_leaves_inputs_intact(self):
        before = copy.deepcopy((self.working, self.registry))
        first = screening.screen(self.working, self.registry, [], mode='targeted', sectors=['Healthcare', ' Banks'])
        second = screening.screen(self.working, self.registry, [], mode='targeted', sectors=['Banks', 'Healthcare'])
        self.assertEqual(first, second)
        self.assertEqual(screening._digest_json(first), screening._digest_json(second))
        self.assertEqual((self.working, self.registry), before)

    def test_rejects_bad_criteria_and_mismatched_registry(self):
        for options in ({'mode': 'targeted'}, {'sectors': ['Healthcare']},
                        {'mode': 'targeted', 'industries': ['unknown']}):
            with self.subTest(options=options), self.assertRaises(screening.UniverseError):
                screening.screen(self.working, self.registry, [], **options)
        self.working['coverage_complete'] = True
        with self.assertRaises(screening.UniverseError):
            screening.screen(self.working, self.registry, [])

    def test_cli_offline_read_only_and_explicit_atomic_save(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            folder = Path(temporary).resolve() / 'DzikiRadar' / 'dane'
            folder.mkdir(parents=True)
            screening._save_json(folder / screening.WORKING, self.working)
            screening._save_json(folder / screening.REGISTRY, self.registry)
            screening._save_json(folder / screening.EXCEPTIONS, {
                'schema_version': 1, 'document_type': 'odkrywca_world_exceptions', 'entries': [],
            })
            before = {path.name: path.read_bytes() for path in folder.iterdir()}
            options = ['--mode', 'targeted', '--industry', 'Biotechnology', '--details']
            report = screening.screen(self.working, self.registry, [], mode='targeted', industries=['Biotechnology'])
            path = folder / f'odkrywca_screening-{screening._digest_json(report)}.json'
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch('socket.getaddrinfo', side_effect=AssertionError),
                  patch('builtins.input', side_effect=['NIE', 'TAK', 'TAK', 'TAK', 'TAK', 'TAK'])):
                self.assertEqual(screening.main(options), 0)
                self.assertIn('NYSE:ABIO.A=Biotechnology', output.getvalue())
                self.assertEqual(screening.main(options + ['--apply']), 1)
                self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
                with patch.object(Path, 'replace', side_effect=OSError):
                    self.assertEqual(screening.main(options + ['--apply']), 1)
                self.assertEqual(set(p.name for p in folder.iterdir()), {*before, 'odkrywca_screening.lock'})
                self.assertEqual(screening.main(options + ['--apply']), 0)
                self.assertEqual(screening._read_optional(path), report)
                with patch.object(screening, '_save_json', side_effect=AssertionError):
                    self.assertEqual(screening.main(options + ['--apply']), 0)
                self.assertEqual(screening.main(['--apply']), 0)
                self.assertEqual(len(list(folder.glob('odkrywca_screening-*.json'))), 2)
                self.assertEqual(screening._read_optional(path), report)
                path.write_text('{"existing": true}', encoding='utf-8')
                self.assertEqual(screening.main(options + ['--apply']), 1)
                self.assertEqual(path.read_text(encoding='utf-8'), '{"existing": true}')
            self.assertEqual({name: (folder / name).read_bytes() for name in before}, before)


if __name__ == '__main__':
    unittest.main()
