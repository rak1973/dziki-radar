import contextlib
import io
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paumotu_recovery as recovery
from fmp_client import FMPHTTPError, FMPRateLimitError
from test_paumotu_verify import event, income, profile, resolution


NOW = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
GOOD_PROFILE = {
    'status': 'available', 'exchange_match': True, 'is_active': True,
    'is_fund': False, 'is_etf': False, 'is_adr': False,
}


def progress_for(*events, saved=None):
    source, candidates = recovery.source_candidates(resolution(*events))
    return recovery.prepare_progress(source, candidates, saved)


def previous(progress, ticker='SYNTH', venue='NYSE', stamp=NOW):
    return {'schema_version': 1, 'source_report_date': progress['source']['date'],
            'generated_at': stamp.isoformat(), 'results': [
                {'ticker': ticker, 'exchange': venue, 'group': recovery.QUOTAS[0][0],
                 'previous_reason': recovery.ABSENT, 'previous_type': 'akcja_zwykla',
                 'checks': {'profile': GOOD_PROFILE | {'private_extra': 'secret-marker'},
                            'income-statement': {'status': 'available', 'revenue': 9876543210}}},
            ]}


def successful(endpoint, params, timeout):
    return profile(params['symbol']) if endpoint == 'profile' else income(params['symbol'])


class RecoveryTests(unittest.TestCase):
    def test_selects_only_missing_common_shares_and_preserves_exchange_and_class(self):
        ordinary = [event('NYSE', 'DUAL.A'), event('NYSE', 'DUAL-B'), event('NASDAQ', 'SAME'),
                    event('AMEX', 'SAME'), event('NYSE', 'DUAL-A')]
        *_, candidates = recovery.source_candidates(resolution(
            *ordinary, event('NYSE', 'FUND', fund=True), event('NYSE', 'PREF', kind='akcja_uprzywilejowana')
        ))
        self.assertEqual(list(candidates), ['AMEX:SAME', 'NASDAQ:SAME', 'NYSE:DUAL.A', 'NYSE:DUAL.B'])

    def test_reuses_two_fresh_checks_without_request_or_provider_values(self):
        progress = progress_for(event('NYSE', 'SYNTH'))
        self.assertEqual(recovery.refresh_prior(progress, previous(progress), NOW), 2)
        self.assertEqual(recovery.refresh_prior(progress, previous(progress), NOW), 0)
        request = Mock(side_effect=AssertionError('unexpected network'))
        budget = recovery.Budget(30)
        recovery.run_batch(progress, budget, request, Mock(), lambda: NOW)
        request.assert_not_called()
        report = recovery.recovered_document(progress)
        self.assertEqual(report['candidates'][0]['ticker'], 'SYNTH')
        self.assertEqual(report['candidates'][0]['verified_at'], NOW.isoformat())
        self.assertEqual({receipt['origin'] for receipt in report['candidates'][0]['checks']}, {'etap_2_3'})
        self.assertNotIn('secret-marker', json.dumps(report))
        self.assertNotIn('9876543210', json.dumps(report))

    def test_discards_stale_wrong_source_wrong_exchange_and_duplicate_prior(self):
        for tag in ('stale', 'wrong_source', 'wrong_exchange', 'duplicate', 'future'):
            with self.subTest(tag=tag):
                progress = progress_for(event('NYSE', 'SYNTH'))
                saved = previous(progress)
                if tag == 'stale':
                    saved['generated_at'] = (NOW - timedelta(days=8)).isoformat()
                elif tag == 'wrong_source':
                    saved['source_report_date'] = '2026-12-01T18:00:00+00:00'
                elif tag == 'wrong_exchange':
                    saved['results'][0]['exchange'] = 'NASDAQ'
                elif tag == 'future':
                    saved['generated_at'] = (NOW + timedelta(hours=1)).isoformat()
                else:
                    saved['results'].append(saved['results'][0])
                self.assertEqual(recovery.refresh_prior(progress, saved, NOW), 0)
                self.assertEqual(recovery.classify(progress['items']['NYSE:SYNTH']), 'oczekuje')

    def test_prior_partial_only_queries_missing_statement(self):
        progress = progress_for(event('NYSE', 'SYNTH'))
        saved = previous(progress)
        saved['results'][0]['checks']['income-statement'] = {'status': 'skipped'}
        self.assertEqual(recovery.refresh_prior(progress, saved, NOW), 1)
        request = Mock(side_effect=successful)
        recovery.run_batch(progress, recovery.Budget(30), request, Mock(), lambda: NOW)
        request.assert_called_once_with('income-statement', {'symbol': 'SYNTH', 'period': 'quarter', 'limit': 1}, 10)
        origins = [receipt['origin'] for receipt in recovery.recovered_document(progress)['candidates'][0]['checks']]
        self.assertEqual(origins, ['etap_2_3', 'odzyskiwanie_fmp'])

    def test_interruption_after_profile_resumes_from_atomic_checkpoint(self):
        events = (event('NYSE', 'SYNTH'),)
        progress = progress_for(*events)
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / recovery.PROGRESS

            def checkpoint(value):
                recovery._save_json(path, value)

            request = Mock(side_effect=[profile('SYNTH'), KeyboardInterrupt()])
            with self.assertRaises(KeyboardInterrupt):
                recovery.run_batch(progress, recovery.Budget(30), request, checkpoint, lambda: NOW)
            resumed = progress_for(*events, saved=json.loads(path.read_text(encoding='utf-8')))
            self.assertEqual(recovery.classify(resumed['items']['NYSE:SYNTH']), 'oczekuje')
            request = Mock(side_effect=successful)
            recovery.run_batch(resumed, recovery.Budget(30), request, checkpoint, lambda: NOW)
            request.assert_called_once_with('income-statement', {'symbol': 'SYNTH', 'period': 'quarter', 'limit': 1}, 10)
            self.assertEqual(recovery.classify(resumed['items']['NYSE:SYNTH']), 'odzyskany')

    def test_global_limit_counts_all_endpoint_attempts(self):
        progress = progress_for(*(event('NYSE', f'S{index:02}') for index in range(45)))
        request = Mock(side_effect=successful)
        checkpoint = Mock()
        budget = recovery.Budget(30)
        recovery.run_batch(progress, budget, request, checkpoint, lambda: NOW)
        self.assertEqual(budget.attempts, 30)
        self.assertEqual(request.call_count, 30)
        self.assertEqual(checkpoint.call_count, 30)
        self.assertEqual(len(recovery.recovered_document(progress)['candidates']), 15)

    def test_401_and_429_leave_endpoint_pending_without_a_retry(self):
        for error in (FMPHTTPError(401), FMPRateLimitError(5)):
            with self.subTest(code=error.status_code):
                progress = progress_for(event('NYSE', 'SYNTH'))
                responses = iter([profile('SYNTH'), error])
                request = Mock(side_effect=lambda *args: next(responses))
                checkpoint = Mock()
                budget = recovery.Budget(30)
                stop = recovery.run_batch(progress, budget, request, checkpoint, lambda: NOW)
                self.assertEqual(stop, error.status_code)
                self.assertEqual(request.call_count, 2)
                checkpoint.assert_called_once()
                self.assertEqual(recovery._pending(progress['items']['NYSE:SYNTH']), ['income-statement'])

    def test_statuses_and_retry_402_without_repeating_good_profile(self):
        cases = {
            'ACTIVE': (profile('ACTIVE'), income('ACTIVE'), 'odzyskany'),
            'INACTIVE': (profile('INACTIVE', isActivelyTrading=False), income('INACTIVE'), 'nieaktywny'),
            'WRONG': (profile('WRONG', 'NASDAQ'), income('WRONG'), 'niejednoznaczny'),
            'FUND': (profile('FUND', isFund=True), income('FUND'), 'niejednoznaczny'),
            'PAY': (profile('PAY'), FMPHTTPError(402), 'niedostepny'),
            'EMPTY': ([], income('EMPTY'), 'niedostepny'),
        }
        progress = progress_for(*(event('NYSE', ticker) for ticker in cases))

        def fetch(endpoint, params, timeout):
            first, second, _ = cases[params['symbol']]
            return first if endpoint == 'profile' else second

        recovery.run_batch(progress, recovery.Budget(30), fetch, Mock(), lambda: NOW)
        for ticker, (_, _, status) in cases.items():
            self.assertEqual(recovery.classify(progress['items'][f'NYSE:{ticker}']), status)
        recovery.queue_unresolved(progress)
        self.assertEqual(recovery._pending(progress['items']['NYSE:PAY']), ['income-statement'])
        self.assertEqual(recovery._pending(progress['items']['NYSE:EMPTY']), ['profile'])
        self.assertEqual(recovery._pending(progress['items']['NYSE:INACTIVE']), [])

    def test_old_imports_are_queued_at_resume_but_fresh_local_evidence_is_kept(self):
        progress = progress_for(event('NYSE', 'SYNTH'))
        saved = previous(progress)
        saved['results'][0]['checks']['income-statement'] = {'status': 'skipped'}
        recovery.refresh_prior(progress, saved, NOW)
        recovery.run_batch(progress, recovery.Budget(30), successful, Mock(), lambda: NOW)
        self.assertEqual(recovery.refresh_prior(progress, saved, NOW + timedelta(days=8)), 0)
        self.assertEqual(recovery._pending(progress['items']['NYSE:SYNTH']), ['profile'])

    def test_offline_cli_reuses_results_and_leaves_catalogue_untouched(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            folder = Path(temporary)
            (folder / recovery.RESOLUTION).write_text(json.dumps(resolution(event('NYSE', 'SYNTH'))))
            (folder / recovery.VERIFICATION).write_text(json.dumps(previous(progress_for(event('NYSE', 'SYNTH')))))
            catalogue = folder / 'paumotu_universe.json'
            catalogue.write_bytes(b'old')
            with patch('paumotu_recovery._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_recovery._stored_key') as key, patch('paumotu_recovery._request') as request, \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(recovery.main([]), 0)
            key.assert_not_called()
            request.assert_not_called()
            self.assertEqual(catalogue.read_bytes(), b'old')
            self.assertIn('0/30', output.getvalue())
            self.assertNotIn('SYNTH', output.getvalue())
            self.assertTrue((folder / recovery.PROGRESS).is_file())
            self.assertTrue((folder / recovery.RECOVERED).is_file())

    def test_declined_live_never_reads_dpapi_or_network(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / recovery.RESOLUTION).write_text(json.dumps(resolution(event('NYSE', 'SYNTH'))))
            with patch('paumotu_recovery._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_recovery._live_allowed', return_value=True), \
                 patch('paumotu_recovery._stored_key') as key, patch('paumotu_recovery._request') as request, \
                 patch('builtins.input', return_value='NIE'), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(recovery.main(['--live']), 0)
            key.assert_not_called()
            request.assert_not_called()


    def test_confirmed_cli_clears_dpapi_key_and_resumes_with_separate_batch_limit(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            folder = Path(temporary)
            (folder / recovery.RESOLUTION).write_text(json.dumps(resolution(event('NYSE', 'SYNTH'))))
            console = io.StringIO()

            def request(*args):
                self.assertEqual(os.environ['FMP_API_KEY'], 'synthetic-key')
                return successful(*args)

            with patch('paumotu_recovery._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_recovery._live_allowed', return_value=True), \
                 patch('paumotu_recovery._stored_key', return_value='synthetic-key'), \
                 patch('paumotu_recovery._request', side_effect=request) as transport, \
                 patch('builtins.input', return_value='TAK'), contextlib.redirect_stdout(console):
                args = ['--live', '--max-attempts', '1']
                self.assertEqual(recovery.main(args), 0)
                self.assertNotIn('FMP_API_KEY', os.environ)
                self.assertEqual(recovery.main(args), 0)
                self.assertNotIn('FMP_API_KEY', os.environ)
            self.assertEqual([call.args[0] for call in transport.call_args_list], ['profile', 'income-statement'])
            output = (folder / recovery.RECOVERED).read_text(encoding='utf-8')
            self.assertEqual(len(json.loads(output)['candidates']), 1)
            self.assertNotIn('synthetic-key', output + console.getvalue())


if __name__ == '__main__':
    unittest.main()
