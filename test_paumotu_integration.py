import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import paumotu_integration as integration
import paumotu_recovery as recovery
from test_paumotu_recovery import GOOD_PROFILE, NOW
from test_paumotu_verify import event, resolution


def inputs(events, statuses=None):
    report = resolution(*events)
    source, candidates = recovery.source_candidates(report)
    progress = recovery.prepare_progress(source, candidates, None)
    for entry in progress['items'].values():
        status = (statuses or {}).get(entry['ticker'], 'recovered')
        profile = GOOD_PROFILE.copy()
        statement = {'status': 'available'}
        if status == 'unavailable':
            statement = {'status': 'http_error', 'http_status': 402}
        elif status == 'inactive':
            profile['is_active'] = False
        elif status == 'pending':
            continue
        entry['checks'] = {
            endpoint: recovery._receipt(endpoint, check, NOW, 'odzyskiwanie_fmp')
            for endpoint, check in zip(recovery.ENDPOINTS, (profile, statement))
        }
    return report, progress, recovery.recovered_document(progress)


def reference(ticker, venue='NYSE', share_class=None, aliases=()):
    row = event(venue, ticker)
    row['nasdaq_trader'][0].update(name='Syntetyczna spółka', share_class=share_class,
                                   normalized_aliases=list(aliases))
    return row


def listing(ticker, venue='NYSE', share_class=None, share_type='equity'):
    return {'ticker': ticker, 'listing_symbol': ticker, 'exchange': venue,
            'market_cap_usd': 100, 'sector': 'Syntetyczny', 'industry': None, 'country': None,
            'company_name': 'Syntetyczna spółka', 'share_type': share_type,
            'share_class': share_class, 'share_series': None}


def base(*rows):
    return {'schema_version': 1, 'coverage_complete': True,
            'generated_at': NOW.isoformat(), 'companies': list(rows)}


class IntegrationTests(unittest.TestCase):
    def test_incomplete_coverage_keeps_unavailable_and_verification_provenance(self):
        missing = [f'U{i:02}' for i in range(16)]
        plan = integration.build_working(
            base(listing('BASE')), *inputs(
                [reference(symbol) for symbol in [*missing, 'NEW', 'OLD', 'WAIT']],
                {**dict.fromkeys(missing, 'unavailable'), 'OLD': 'inactive', 'WAIT': 'pending'},
            ))
        self.assertFalse(plan['coverage_complete'])
        self.assertEqual(plan['counts'], {'dodany': 1, 'niedostepny': 16, 'nieaktywny': 1, 'oczekuje': 1})
        self.assertEqual({row['ticker'] for row in plan['decisions']
                          if row['decision'] == 'niedostepny'}, set(missing))
        self.assertEqual(plan['companies'][0], listing('BASE'))
        new = plan['companies'][1]
        self.assertIsNone(new['market_cap_usd'])
        self.assertEqual(new['recovery_provenance']['verification']['verified_at'], NOW.isoformat())
        self.assertEqual(new['recovery_provenance']['source_report'], plan['recovery_source'])

    def test_preserves_classes_and_blocks_exchange_type_and_compact_collisions(self):
        plan = integration.build_working(
            base(listing('DUAL.A', share_class='A'), listing('MOVE', 'NASDAQ'),
                 listing('PREF', share_type='preferred'), listing('ALFA')),
            *inputs([reference('DUAL-A', share_class='A'), reference('DUAL.B', share_class='B'),
                     reference('MOVE'), reference('PREF'), reference('ALF.A')]))
        choices = {row['ticker']: row['decision'] for row in plan['decisions']}
        self.assertEqual(choices, {'DUAL-A': 'obecny_w_bazie', 'DUAL.B': 'dodany',
                                   **dict.fromkeys(('MOVE', 'PREF', 'ALF.A'), 'konflikt_z_baza')})

    def test_incompatible_class_and_competing_aliases_are_never_integrated(self):
        plan = integration.build_working(
            base(listing('NAME', share_class='B')),
            *inputs([reference('NAME', share_class='A'), reference('FIRST', aliases=('SECOND',)),
                     reference('SECOND', 'AMEX')]))
        self.assertEqual(plan['counts'], {'konflikt_kandydatow': 2, 'konflikt_z_baza': 1})

    def test_exact_official_alias_is_a_duplicate_on_same_exchange_and_class(self):
        plan = integration.build_working(base(listing('BASE')),
                                         *inputs([reference('OTHER', aliases=('BASE',))]))
        self.assertEqual(plan['counts'], {'obecny_w_bazie': 1})

    def test_reference_disagreement_and_duplicate_base_are_not_silently_removed(self):
        data = inputs([reference('SAME', share_class='A'), reference('SAME', share_class='B')])
        self.assertEqual(integration.build_working(None, *data)['counts'],
                         {'konflikt_danych_referencyjnych': 1})
        with self.assertRaises(integration.UniverseError):
            integration.build_working(base(listing('A.B'), listing('A-B')), *data)

    def test_rejects_stale_progress_or_export(self):
        report, progress, recovered = inputs([reference('NEW')])
        with self.assertRaises(integration.UniverseError):
            integration.build_working(None, report, progress, {**recovered, 'candidates': []})
        progress['source'] = {'fingerprint': 'different'}
        with self.assertRaises(integration.UniverseError):
            integration.build_working(None, report, progress, recovered)


class IntegrationCLITests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.directory = Path(temporary.name) / 'DzikiRadar' / 'dane'
        self.directory.mkdir(parents=True)
        self.write_inputs('NEW')
        self.original = self.write(integration.OUTPUT, base(listing('BASE')))

    def write(self, name, data):
        path = self.directory / name
        integration._save_json(path, data)
        return path.read_bytes()

    def write_inputs(self, ticker):
        for name, value in zip((integration.RESOLUTION, integration.PROGRESS, integration.RECOVERED),
                               inputs([reference(ticker)])):
            self.write(name, value)

    def run_cli(self, *args, consent='TAK'):
        output = io.StringIO()
        with (redirect_stdout(output), patch('builtins.input', return_value=consent),
              patch('socket.create_connection', side_effect=AssertionError('unexpected network')),
              patch('paumotu_recovery._stored_key', side_effect=AssertionError('unexpected DPAPI'))):
            status = integration.main(list(args))
        self.assertNotIn('NEW', output.getvalue())
        return status

    def test_preview_and_cancel_write_nothing(self):
        before = set(self.directory.iterdir())
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.run_cli('--apply', consent='NIE'), 1)
        self.assertEqual(set(self.directory.iterdir()), before)

    def test_changed_inputs_require_new_preview(self):
        def change_during_confirmation(_prompt):
            self.write_inputs('OTHER')
            return 'TAK'

        with redirect_stdout(io.StringIO()), patch('builtins.input', side_effect=change_during_confirmation):
            self.assertEqual(integration.main(['--apply']), 1)
        self.assertFalse((self.directory / integration.WORKING).exists())

    def test_apply_is_idempotent_and_preserves_base_and_backup(self):
        self.assertEqual(self.run_cli('--apply'), 0)
        working = self.directory / integration.WORKING
        previous = working.read_bytes()
        self.assertEqual(self.run_cli('--apply'), 0)
        self.assertFalse((self.directory / integration.BACKUP).exists())
        self.write_inputs('OTHER')
        self.assertEqual(self.run_cli('--apply'), 0)
        self.assertEqual((self.directory / integration.BACKUP).read_bytes(), previous)
        self.assertEqual((self.directory / integration.OUTPUT).read_bytes(), self.original)
        self.assertEqual([row['ticker'] for row in json.loads(working.read_bytes())['companies']],
                         ['BASE', 'OTHER'])

    def test_failed_write_preserves_previous_working_catalogue(self):
        self.assertEqual(self.run_cli('--apply'), 0)
        working = self.directory / integration.WORKING
        previous = working.read_bytes()
        self.write_inputs('OTHER')
        save = integration._save_json

        def fail_working(path, value):
            if path.name == integration.WORKING:
                raise OSError('synthetic')
            save(path, value)

        with patch.object(integration, '_save_json', side_effect=fail_working):
            self.assertEqual(self.run_cli('--apply'), 1)
        self.assertEqual(working.read_bytes(), previous)
        self.assertEqual((self.directory / integration.BACKUP).read_bytes(), previous)

    def test_missing_base_requires_explicit_option_and_cannot_replace_richer_catalogue(self):
        path = self.directory / integration.OUTPUT
        path.unlink()
        self.assertEqual(self.run_cli('--apply'), 1)
        self.assertEqual(self.run_cli('--apply', '--allow-recovered-only'), 0)
        self.write(integration.OUTPUT, base(listing('BASE')))
        self.assertEqual(self.run_cli('--apply'), 0)
        path.unlink()
        self.assertEqual(self.run_cli('--apply', '--allow-recovered-only'), 1)


if __name__ == '__main__':
    unittest.main()
