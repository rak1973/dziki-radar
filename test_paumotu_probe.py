import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paumotu_probe as probe
from fmp_client import FMPConnectionError, FMPHTTPError, FMPRateLimitError


def synthetic_response(endpoint, params, timeout):
    if endpoint == 'available-exchanges':
        return [{'exchange': name} for name in ('NASDAQ', 'NYSE', 'NYSE American')]
    if endpoint == 'stock-list':
        return [{'symbol': symbol} for symbol in probe.SYMBOLS]
    if endpoint == 'company-screener':
        exchange = params['exchange']
        return [{
            'symbol': 'TEST', 'exchangeShortName': exchange, 'sector': 'Technology',
            'industry': 'Consumer Electronics', 'marketCap': 1_000_000_001,
            'isEtf': False, 'isFund': False, 'isActivelyTrading': True,
        }]
    if endpoint == 'market-capitalization-batch':
        return [{'symbol': symbol, 'marketCap': 123456789987} for symbol in probe.SYMBOLS]
    if endpoint == 'shares-float':
        return [{'symbol': 'AAPL', 'outstandingShares': 12000, 'floatShares': 11000}]
    if endpoint == 'splits':
        return [{'symbol': 'NVDA', 'date': '2024-06-10', 'numerator': 10, 'denominator': 1}]
    checks = [
        item for item in probe.PROBES
        if item.endpoint == endpoint and item.params == params
    ]
    assert len(checks) == 1
    fields = {name: 0.125 if name == 'growthRevenue' else 123456789987 for name in checks[0].fields}
    periods = ('FY',) if params['period'] == 'annual' else ('Q4', 'Q3', 'Q2', 'Q1', 'Q4')
    return [
        {'symbol': params['symbol'], 'period': periods[index % len(periods)],
         'reportedCurrency': 'USD', 'date': f'{2025-index}-09-30', **fields}
        for index in range(params['limit'])
    ]


class ProbeTests(unittest.TestCase):
    def test_exact_budget_fixed_endpoints_and_filtered_requests(self):
        transport = Mock(side_effect=synthetic_response)
        report = probe._run_probe(transport)
        self.assertEqual(report['request_attempts'], 15)
        self.assertEqual(report['request_limit'], 15)
        self.assertEqual(len(report['checks']), 15)
        self.assertTrue(all(result['status'] == 'available' for result in report['checks']))
        self.assertNotIn('123456789987', json.dumps(report))
        self.assertNotIn('apikey', json.dumps(report))
        self.assertEqual(transport.call_count, 15)
        exchanges = [
            call.args[1]['exchange'] for call in transport.call_args_list
            if call.args[0] == 'company-screener'
        ]
        self.assertEqual(exchanges, ['NASDAQ', 'NYSE', 'AMEX', 'NASDAQ'])
        self.assertEqual(report['checks'][5]['parameters']['sector'], 'Technology')

    def test_budget_is_enforced_even_with_more_checks(self):
        transport = Mock(return_value=[])
        with patch.object(probe, 'PROBES', probe.PROBES + (probe.PROBES[0],)):
            result = probe._run_probe(transport)
        self.assertEqual(result['checks'][-1]['status'], 'skipped')
        self.assertEqual(transport.call_count, 15)

    def test_stops_on_auth_and_rate_limit_without_retries(self):
        for error in (FMPHTTPError(401), FMPRateLimitError(5)):
            with self.subTest(status=error.status_code):
                transport = Mock(return_value=error)
                result = probe._run_probe(transport)
                transport.assert_called_once()
                self.assertEqual(result['checks'][0]['http_status'], error.status_code)
                self.assertTrue(all(check['status'] == 'skipped' for check in result['checks'][1:]))

    def test_endpoint_denial_and_transport_error_are_reported_without_secrets(self):
        responses = iter([FMPHTTPError(402), FMPConnectionError('private-test-marker', retryable=True)]
                         + [[]] * 13)
        transport = Mock(side_effect=lambda *args: next(responses))
        result = probe._run_probe(transport)
        self.assertEqual(transport.call_count, 15)
        self.assertEqual(result['checks'][0]['http_status'], 402)
        self.assertEqual(result['checks'][1]['status'], 'client_error')
        self.assertNotIn('private-test-marker', json.dumps(result))

    def test_partial_shape_missing_fields_and_duplicate_dates(self):
        item = next(item for item in probe.PROBES if item.name == 'income_annual')
        rows = synthetic_response(item.endpoint, item.params, 10)
        rows[1]['date'] = rows[0]['date']
        rows.append({**rows[0], 'date': '2024-09-30', 'revenue': True})
        rows.append({**rows[0], 'date': '2024-09-30', 'revenue': float('nan')})
        self.assertEqual(probe._summary(item, rows)['usable_count'], 1)
        self.assertEqual(probe._summary(item, rows)['status'], 'partial')
        self.assertEqual(probe._summary(item, {'Error Message': 'private'})['status'], 'invalid_response')

    def test_screener_checks_market_cap_and_rejects_nonmatching_rows(self):
        item = next(item for item in probe.PROBES if item.name == 'screener_filters')
        [row] = synthetic_response(item.endpoint, item.params, 10)
        for override in ({'marketCap': 1_000_000_000}, {'industry': 'Unknown'},
                         {'exchangeShortName': 'NYSE'}, {'isEtf': True}, {'isActivelyTrading': False}):
            with self.subTest(override=override):
                wrong = row | override
                self.assertEqual(probe._summary(item, [wrong])['usable_count'], 0)
                self.assertEqual(probe._summary(item, [row, wrong])['status'], 'partial')

    def test_cli_guards_omit_key_lookup_and_http(self):
        with patch('paumotu_probe._stored_key') as lookup, patch('paumotu_probe._request') as request:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main([]), 2)
                with patch('paumotu_probe.os.name', 'posix'):
                    self.assertEqual(probe.main(['--live']), 2)
                with patch('paumotu_probe.os.name', 'nt'), patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}):
                    with patch('paumotu_probe.sys.stdin.isatty', return_value=True):
                        self.assertEqual(probe.main(['--live']), 2)
        lookup.assert_not_called()
        request.assert_not_called()

    def test_interactive_run_keeps_key_only_for_transport(self):
        def transport(*args):
            self.assertEqual(os.environ['FMP_API_KEY'], 'synthetic-only')
            return synthetic_response(*args)

        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch('paumotu_probe.os.name', 'nt'), \
             patch('paumotu_probe.sys.stdin.isatty', return_value=True), \
             patch('paumotu_probe._stored_key', return_value='synthetic-only'), \
             patch('paumotu_probe._request', side_effect=transport), contextlib.redirect_stdout(output):
            self.assertEqual(probe.main(['--live']), 0)
            self.assertNotIn('FMP_API_KEY', os.environ)
        self.assertNotIn('synthetic-only', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['request_attempts'], 15)

    def test_dpapi_reads_ciphertext_without_rewriting(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {'LOCALAPPDATA': temporary}):
            path = Path(temporary) / 'DzikiRadar' / 'fmp-key.dpapi'
            path.parent.mkdir()
            path.write_bytes(b'ciphertext-only')
            with patch('radar_local._dpapi', return_value=b'synthetic-test-key') as decrypt:
                self.assertEqual(probe._stored_key(), 'synthetic-test-key')
            decrypt.assert_called_once_with(b'ciphertext-only', decrypt=True)
            self.assertEqual(path.read_bytes(), b'ciphertext-only')


if __name__ == '__main__':
    unittest.main()
