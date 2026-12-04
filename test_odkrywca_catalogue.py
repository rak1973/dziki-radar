import copy
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import odkrywca_catalogue as odkrywca
from odkrywca_identity import build_registry
from test_odkrywca_identity import LEI, catalogue, listing, sec


ENTRY = 'f5bee787-94e3-48b0-8d0d-b6796be33a30'
SECOND = '32581151-b272-48e8-841e-4e8c1dccb3f3'


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.working = catalogue(listing('ALFA.A', share_class='A'), listing('ALFA.B', share_class='B'),
                                 listing('ALFAA', 'NASDAQ'), listing('OTHER', 'AMEX'))
        self.registry = build_registry(self.working, sec(
            [11, 'Issuer', 'ALFA-A', 'NYSE'], [11, 'Issuer', 'ALFA-B', 'NYSE'],
            [11, 'Issuer', 'ALFAA', 'Nasdaq'],
        ))

    def test_four_categories_preserve_shared_issuer_and_queue(self):
        data = odkrywca.build_catalogue(self.working, self.registry, [])
        self.assertEqual(list(data['categories']), ['NASDAQ', 'NYSE', 'AMEX', 'WORLD'])
        nyse = next(iter(data['categories']['NYSE'].values()))
        nasdaq = next(iter(data['categories']['NASDAQ'].values()))
        self.assertEqual(nasdaq['issuer_id'], nyse['issuer_id'])
        self.assertEqual(len(nyse['listings']), 2)
        self.assertEqual(len(data['review_queue']), 1)
        self.assertFalse(data['coverage_complete'])

    def test_world_exception_is_pending_until_verified_and_reuses_alias(self):
        rows = odkrywca.change_exceptions([], 'add', ENTRY, ticker='QNC', exchange='TSXV', name='Quantum eMotion')
        result = odkrywca.build_catalogue(self.working, self.registry, rows)
        [manual] = result['categories']['WORLD'].values()
        self.assertIsNone(manual['issuer_id'])
        self.assertEqual(len(result['review_queue']), 2)

        # Sztuczne dane testowe pokazują połączenie przez zweryfikowany alias.
        registry = copy.deepcopy(self.registry)
        registry['issuers'][0]['identifiers'].append(LEI)
        rows = odkrywca.change_exceptions(rows, 'edit', ENTRY, issuer=LEI, basis='Syntetyczny dowód tożsamości')
        rows = odkrywca.change_exceptions(rows, 'add', SECOND, ticker='OTHER', exchange='TSX', name='Alias syntetyczny',
                                         issuer=LEI, basis='Syntetyczny dowód tożsamości')
        result = odkrywca.build_catalogue(self.working, registry, rows)
        [manual] = result['categories']['WORLD'].values()
        self.assertEqual(manual['issuer_id'], registry['issuers'][0]['issuer_id'])
        self.assertEqual(len(manual['listings']), 2)
        self.assertEqual(len(result['review_queue']), 1)

    def test_edit_and_remove_keep_stable_id_and_do_not_mutate_input(self):
        rows = odkrywca.change_exceptions([], 'add', ENTRY, ticker='QNC', exchange='TSXV', name='Quantum eMotion')
        renamed = odkrywca.change_exceptions(rows, 'edit', ENTRY, name='Quantum eMotion (przykład)')
        self.assertEqual(renamed[0]['id'], ENTRY)
        self.assertEqual(rows[0]['name'], 'Quantum eMotion')
        self.assertEqual(odkrywca.change_exceptions(renamed, 'remove', ENTRY), [])

    def test_duplicate_and_invalid_or_stale_link_are_blocked(self):
        rows = odkrywca.change_exceptions([], 'add', ENTRY, ticker='SYN.A', exchange='TSXV',
                                         name='Syntetyczne', issuer=LEI, basis='Syntetyczny dowód')
        for action, identifier, fields in (
            ('add', SECOND, {'ticker': 'SYN-A', 'exchange': 'tsxv', 'name': 'Inna nazwa'}),
            ('add', SECOND, {'ticker': 'SYN', 'exchange': 'AMEX', 'name': 'Syntetyczne'}),
            ('add', SECOND, {'ticker': 'SYN', 'exchange': 'TSXV', 'name': 'Syntetyczne', 'issuer': LEI}),
            ('edit', ENTRY, {'ticker': 'OTHER'}),
        ):
            with self.subTest(fields=fields), self.assertRaises(odkrywca.UniverseError):
                odkrywca.change_exceptions(rows, action, identifier, **fields)

    def test_search_and_pagination_and_stale_catalogue_guard(self):
        extra = [listing(f'SYN{i:02}', 'NASDAQ') for i in range(25)]
        working = catalogue(*extra)
        data = odkrywca.build_catalogue(working, build_registry(working), [])
        second, total = odkrywca.browse(data, 'NASDAQ', page=2, page_size=20, review_only=True)
        self.assertEqual((len(second), total), (5, 25))
        result, total = odkrywca.browse(data, 'NASDAQ', query='syn02')
        self.assertEqual((result[0]['listings'][0]['ticker'], total), ('SYN02', 1))
        with self.assertRaises(odkrywca.UniverseError):
            odkrywca.build_catalogue(working, self.registry, [])

    def test_cli_writes_only_exceptions_and_requires_confirmation_for_removal(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            folder = Path(temporary) / 'DzikiRadar' / 'dane'
            folder.mkdir(parents=True)
            working, registry = folder / odkrywca.WORKING, folder / odkrywca.OUTPUT
            odkrywca._save_json(working, self.working)
            odkrywca._save_json(registry, self.registry)
            before = [working.read_bytes(), registry.read_bytes()]
            path = folder / odkrywca.EXCEPTIONS
            with (redirect_stdout(io.StringIO()) as output, patch('socket.socket', side_effect=AssertionError),
                  patch('builtins.input', side_effect=['NIE', 'TAK'])):
                self.assertEqual(odkrywca.main([]), 0)
                self.assertFalse(path.exists())
                self.assertEqual(odkrywca.main(['add', '--ticker', 'QNC', '--exchange', 'TSXV',
                                               '--name', 'Quantum eMotion']), 0)
                [entry] = odkrywca._load_exceptions(path)
                self.assertEqual(odkrywca.main(['list', 'WORLD', '--review']), 0)
                self.assertIn('Quantum eMotion', output.getvalue())
                self.assertEqual(odkrywca.main(['remove', entry['id']]), 1)
                self.assertEqual(odkrywca._load_exceptions(path), [entry])
                self.assertEqual(odkrywca.main(['remove', entry['id']]), 0)
            self.assertEqual(odkrywca._load_exceptions(path), [])
            self.assertEqual(odkrywca._load_exceptions(folder / odkrywca.EXCEPTION_BACKUP), [entry])
            self.assertEqual([working.read_bytes(), registry.read_bytes()], before)


if __name__ == '__main__':
    unittest.main()
