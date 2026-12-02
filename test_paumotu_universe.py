import contextlib
import io
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paumotu_universe as universe
from fmp_client import FMPConnectionError, FMPHTTPError, FMPRateLimitError


NOW = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)

DIRECTORIES = {
    'nasdaqlisted.txt': (
        'Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n'
        'SNTH|Synthetic Rights Inc. - Common Stock|Q|N|N|100|N|N\n'
        'NULL|Synthetic Zero Coverage Inc.|Q|N|N|100|N|N\n'
        'UNIT|Synthetic Acquisition Corp. - Units, each consisting of one Class A Ordinary Share|G|N|N|100|N|N\n'
        'TST|Synthetic test issue - Common Stock|G|Y|N|100|N|N\n'
        'XETF|Synthetic Fund ETF|Q|N|N|100|Y|N\n'
        'FUN|Synthetic Trust - Common Shares of Beneficial Interest|Q|N|N|100|N|N\n'
        'File Creation Time: 1201202617:01|||||||\n'
    ),
    'otherlisted.txt': (
        'ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n'
        'DUAL.A|Synthetic Holding Inc. Class A Common Stock|N|DUAL.A|N|100|N|DUAL.A\n'
        'DUAL.B|Synthetic Holding Inc. Class B Common Stock|N|DUAL.B|N|100|N|DUAL.B\n'
        'DUAL$C|Synthetic Holding Inc. Non Cumulative Perpetual Conv Pfd Ser C|N|DUALpC|N|10|N|DUAL-C\n'
        'XADR|Synthetic International plc American Depositary Shares, each representing common shares|N|XADR|N|100|N|XADR\n'
        'AME|Synthetic Energy, Inc. Common Stock|A|AME|N|100|N|AME\n'
        'ARCA|Synthetic Index Common Stock|P|ARCA|N|100|N|ARCA\n'
        'File Creation Time: 1201202617:01|||||||\n'
    ),
}


def fmp_row(symbol, exchange, cap=100, **fields):
    return {'symbol': symbol, 'exchangeShortName': exchange, 'marketCap': cap,
            'companyName': 'Synthetic Company Inc.', 'sector': 'Technology',
            'industry': 'Testing', 'country': 'US', 'isActivelyTrading': True,
            'isEtf': False, 'isFund': False, **fields}


class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            'NASDAQ': [fmp_row('SNTH', 'NASDAQ', 50_000_000),
                       fmp_row('NULL', 'NASDAQ', None), fmp_row('FUN', 'NASDAQ', 10, isFund=True),
                       fmp_row('XETF', 'NASDAQ', 10, isEtf=True)],
            'NYSE': [fmp_row('DUAL-A', 'NYSE', 300_000_000), fmp_row('DUAL.B', 'NYSE', 2_000_000_000),
                     fmp_row('DUAL-PC', 'NYSE', 10_000_000_000)],
            'AMEX': [fmp_row('AME', 'NYSE American', 0)],
        }
        self.source = Mock(side_effect=DIRECTORIES.__getitem__)
        self.transport = Mock(side_effect=self.response)

    def response(self, endpoint, params, timeout):
        self.assertEqual(endpoint, 'company-screener')
        self.assertEqual(set(params), {'exchange', 'isActivelyTrading', 'limit'})
        return self.payload[params['exchange']]

    def collect(self, limit=30, **options):
        budget = universe.Budget(limit)
        report, snapshot = universe._collect(budget, NOW, self.transport, self.source, **options)
        return budget, report, snapshot

    def test_complete_reconciliation_preserves_share_classes_and_null_cap(self):
        budget, report, snapshot = self.collect()
        self.assertEqual(budget.attempts, 5)
        self.assertTrue(report['coverage_complete'])
        self.assertFalse(report['metadata_complete'])
        rows = {item['ticker']: item for item in snapshot['companies']}
        self.assertEqual(set(rows), {'SNTH', 'NULL', 'DUAL-A', 'DUAL.B', 'DUAL-PC', 'AME'})
        self.assertEqual(rows['DUAL-A']['share_class'], 'A')
        self.assertEqual(rows['DUAL.B']['share_class'], 'B')
        self.assertEqual(rows['DUAL-PC']['share_type'], 'preferred')
        self.assertEqual(rows['DUAL-PC']['share_series'], 'C')
        self.assertIsNone(rows['NULL']['market_cap_usd'])
        self.assertEqual(rows['AME']['exchange'], 'AMEX')
        self.assertEqual(snapshot['statistics']['by_exchange'], {'AMEX': 1, 'NASDAQ': 2, 'NYSE': 3})
        self.assertEqual(snapshot['statistics']['by_sector'], {'Technology': 6})
        self.assertEqual(snapshot['statistics']['by_industry'], {'Testing': 6})
        self.assertEqual([entry['count'] for entry in snapshot['statistics']['market_cap_usd']], [1] * 5)
        self.assertEqual(snapshot['statistics']['missing_market_cap'], 1)

    def test_alias_duplicates_and_conflicting_rows(self):
        only = self.payload['NYSE'][0]
        self.payload['NYSE'].append(only | {'symbol': 'DUAL.A'})
        _, report, _ = self.collect()
        self.assertTrue(report['coverage_complete'])
        self.assertEqual(report['exchanges']['NYSE']['duplicates'], 1)

        self.payload['NYSE'].append(only | {'marketCap': 42})
        _, report, _ = self.collect()
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(report['exchanges']['NYSE']['conflicts'], 1)

    def test_missing_listing_without_saturated_response_is_incomplete(self):
        self.payload['NYSE'].pop()
        _, report, _ = self.collect()
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(report['exchanges']['NYSE']['missing'], 1)
        self.assertFalse(report['exchanges']['NYSE']['limit_reached'])

    def test_saturated_response_cannot_be_marked_complete_even_if_symbols_match(self):
        with patch.object(universe, 'LIMIT', 4):
            _, report, _ = self.collect()
        self.assertFalse(report['coverage_complete'])
        self.assertTrue(report['exchanges']['NASDAQ']['limit_reached'])

    def test_unclassified_and_wrong_exchange_are_not_silently_discarded(self):
        directories = DIRECTORIES | {
            'otherlisted.txt': DIRECTORIES['otherlisted.txt'].replace(
                'Synthetic Energy, Inc. Common Stock', 'Uncertain Asset 2026')
        }
        self.source.side_effect = directories.__getitem__
        self.payload['NYSE'][0]['exchangeShortName'] = 'NASDAQ'
        _, report, _ = self.collect()
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(report['exchanges']['AMEX']['unknown_type'], 1)
        self.assertEqual(report['exchanges']['NYSE']['invalid'], 1)

    def test_malformed_and_stale_reference_fail_before_fmp(self):
        for suffix in ('File Creation Time: 1121202617:01|||||||\n', 'missing footer\n'):
            directories = DIRECTORIES | {
                'nasdaqlisted.txt': DIRECTORIES['nasdaqlisted.txt'].rsplit('File Creation', 1)[0] + suffix
            }
            with self.subTest(suffix=suffix):
                self.source.side_effect = directories.__getitem__
                with self.assertRaises(universe.UniverseError):
                    self.collect()
        self.transport.assert_not_called()

    def test_stop_after_unauthorized_or_rate_limited(self):
        for error in (FMPHTTPError(401), FMPRateLimitError(60)):
            self.transport.reset_mock()
            self.transport.side_effect = lambda *args: error
            budget, report, _ = self.collect()
            self.assertEqual(budget.attempts, 3)
            self.transport.assert_called_once()
            self.assertEqual(report['exchanges']['NASDAQ']['http_status'], error.status_code)
            self.assertEqual(report['exchanges']['NYSE']['status'], 'skipped')
            self.assertEqual(report['exchanges']['AMEX']['status'], 'skipped')

    def test_retry_uses_the_same_budget_and_is_not_done_after_exhaustion(self):
        for limit, calls in ((4, 2), (3, 1)):
            with self.subTest(limit=limit):
                self.transport.reset_mock()
                self.transport.side_effect = lambda *args: FMPConnectionError('private', retryable=True)
                with patch('paumotu_universe.time.sleep'):
                    budget, report, _ = self.collect(limit)
                self.assertEqual(budget.attempts, limit)
                self.assertEqual(self.transport.call_count, calls)
                self.assertFalse(report['coverage_complete'])
                self.assertNotIn('private', json.dumps(report))

    def test_manual_reference_is_parsed_and_uses_no_download_attempts(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            for name, payload in DIRECTORIES.items():
                (path / name).write_text(payload, encoding='utf-8')
            budget, report, _ = self.collect(3, reference_dir=path)
            self.assertEqual(budget.attempts, 3)
            self.assertTrue(report['coverage_complete'])
            self.source.assert_not_called()

    def test_atomic_save_preserves_previous_catalogue_on_incomplete_or_write_failure(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / universe.OUTPUT
            path.write_bytes(b'{"previous":true}\n')
            self.payload['NYSE'].pop()
            _, report, snapshot = self.collect()
            self.assertFalse(universe._save(path, snapshot))
            self.assertEqual(path.read_bytes(), b'{"previous":true}\n')

            snapshot['coverage_complete'] = True
            with patch('paumotu_universe.Path.replace', side_effect=OSError):
                with self.assertRaises(OSError):
                    universe._save(path, snapshot)
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.read_bytes(), b'{"previous":true}\n')
            self.assertTrue(universe._save(path, snapshot))
            self.assertTrue(json.loads(path.read_text(encoding='utf-8'))['coverage_complete'])

    def test_diagnostics_connect_unmatched_ticker_to_class_without_merging(self):
        self.payload['NYSE'][0] = fmp_row('DUALA', 'NYSE', 12345, apikey='sentinel-secret')
        details = []
        _, report, _ = self.collect(details=details)
        self.assertFalse(report['coverage_complete'])
        missing = next(event for event in details if event['reason'] == 'reference_ticker_absent_from_fmp')
        self.assertEqual(missing['nasdaq_trader'][0]['ticker'], 'DUAL.A')
        self.assertEqual(missing['nasdaq_trader'][0]['share_class'], 'A')
        self.assertEqual(missing['fmp'], [])
        self.assertEqual(missing['ticker_hints'][0]['ticker'], 'DUALA')
        extra = next(event for event in details if event['reason'] == 'fmp_ticker_without_reference')
        self.assertEqual(extra['fmp'][0]['company_name'], 'Synthetic Company Inc.')
        self.assertEqual(extra['ticker_hints'][0]['ticker'], 'DUAL.A')
        rendered = json.dumps(details)
        self.assertNotIn('sentinel-secret', rendered)
        self.assertNotIn('12345', rendered)

    def test_diagnostics_show_flags_conflicts_and_observed_unclassified_type(self):
        directories = DIRECTORIES | {
            'otherlisted.txt': DIRECTORIES['otherlisted.txt'].replace(
                'Synthetic Energy, Inc. Common Stock', 'Uncertain Asset 2026')
        }
        self.source.side_effect = directories.__getitem__
        self.payload['NYSE'].append(self.payload['NYSE'][0] | {'sector': 'New'})
        self.payload['NYSE'][1]['isActivelyTrading'] = False
        details = []
        _, report, _ = self.collect(details=details)
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(report['exchanges']['NYSE']['matched_by_normalization'], 1)
        self.assertEqual(report['exchanges']['NYSE']['matched_by_alias'], 1)
        by_kind = {item['reason']: item for item in details}
        disagreement = by_kind['source_classification_difference']
        self.assertEqual(disagreement['excluded_by'], 'fmp_flags')
        self.assertTrue(disagreement['fmp'][0]['is_fund'])
        conflict = by_kind['inconsistent_fmp_listing']
        self.assertEqual(conflict['differing_fields'], ['sector'])
        self.assertEqual(len(conflict['fmp']), 2)
        missing = by_kind['reference_ticker_without_usable_fmp']
        self.assertEqual(missing['nasdaq_trader'][0]['ticker'], 'DUAL.B')
        self.assertFalse(missing['fmp'][0]['is_active'])
        unknown = by_kind['unclassified_reference_instrument']
        self.assertEqual(unknown['nasdaq_trader'][0]['name'], 'Uncertain Asset 2026')
        self.assertEqual(unknown['fmp'][0]['ticker'], 'AME')

    def test_diagnostics_describe_ambiguous_official_aliases(self):
        directories = DIRECTORIES | {
            'otherlisted.txt': DIRECTORIES['otherlisted.txt'].replace('N|DUAL.B|', 'N|DUAL.A|')
        }
        self.source.side_effect = directories.__getitem__
        details = []
        _, report, _ = self.collect(details=details)
        self.assertFalse(report['coverage_complete'])
        self.assertEqual(report['exchanges']['NYSE']['conflicts'], 1)
        collision = next(item for item in details if item['reason'] == 'ambiguous_normalized_alias')
        self.assertEqual([entry['ticker'] for entry in collision['nasdaq_trader']], ['DUAL.A', 'DUAL.B'])
        self.assertEqual(collision['normalized_ticker'], 'DUAL.A')

    def test_diagnostics_saved_locally_even_when_catalogue_is_unchanged(self):
        self.payload['NYSE'].pop()
        details = []
        budget, report, snapshot = self.collect(details=details)
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / universe.OUTPUT
            path.write_bytes(b'old catalogue')
            diagnostics = directory / universe.DIAGNOSTICS
            universe._save_diagnostics(diagnostics, snapshot, report, budget, details)
            self.assertFalse(universe._save(path, snapshot))
            self.assertEqual(path.read_bytes(), b'old catalogue')
            result = json.loads(diagnostics.read_text(encoding='utf-8'))
            self.assertEqual(result['attempts'], 5)
            self.assertFalse(result['coverage_complete'])
            self.assertTrue(result['discrepancies'])
            self.assertNotIn('companies', result)

    def test_cli_no_live_never_reads_dpapi_or_network_and_errors_redact_arguments(self):
        output = io.StringIO()
        with patch('paumotu_universe._stored_key') as key, patch('paumotu_universe._request') as request:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.assertEqual(universe.main([]), 2)
                with self.assertRaises(SystemExit):
                    universe.main(['--max-attempts', 'private-marker'])
        key.assert_not_called()
        request.assert_not_called()
        self.assertNotIn('private-marker', output.getvalue())


if __name__ == '__main__':
    unittest.main()
