import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paumotu_verify as verify
from fmp_client import FMPConnectionError, FMPHTTPError, FMPRateLimitError


def event(exchange, ticker, *, kind='akcja_zwykla', fund=False, observed=None):
    share_type = 'preferred' if kind == 'akcja_uprzywilejowana' else 'equity'
    return {
        'exchange': exchange, 'typ': kind, 'reason': verify.DIFFERENCE if fund else verify.ABSENT,
        'excluded_by': 'fmp_flags' if fund else None,
        'status_analizy': 'wymaga_weryfikacji',
        'nasdaq_trader': [{'ticker': ticker, 'share_type': share_type}],
        'fmp': [{'ticker': observed or ticker, 'is_fund': True, 'is_etf': False}] if fund else [],
    }


def resolution(*events):
    return {'schema_version': 1, 'data_raportu_zrodlowego': '2026-12-02T18:00:00+00:00',
            'zdarzenia': list(events)}


def profile(ticker, venue='NYSE', **values):
    return [{'symbol': ticker, 'exchange': venue, 'isFund': False, 'isEtf': False,
             'isAdr': False, 'isActivelyTrading': True, 'description': 'synthetic secret',
             **values}]


def income(ticker, **values):
    return [{'symbol': ticker, 'period': 'Q3', 'date': '2026-09-30',
             'revenue': 9876543210, **values}]


def request_for(lookup):
    def request(endpoint, params, timeout):
        ticker = params['symbol']
        if endpoint == 'profile':
            return profile(ticker, lookup[ticker])
        assert params == {'symbol': ticker, 'period': 'quarter', 'limit': 1}
        return income(ticker)
    return request


class VerificationTests(unittest.TestCase):
    def test_selection_is_deterministic_and_spreads_priority_and_control_across_exchanges(self):
        events = []
        for i, exchange in enumerate(verify.EXCHANGES):
            events += [event(exchange, f'{letter}{i}') for letter in 'DBC']
            events += [event(exchange, f'F{letter}{i}', fund=True) for letter in 'DBC']
            events += [event(exchange, f'P{letter}{i}', kind='akcja_uprzywilejowana') for letter in 'DB']
        events.append(events[1])
        first = verify.select_sample(resolution(*events))
        self.assertEqual(first, verify.select_sample(resolution(*reversed(events))))
        self.assertEqual(len(first), 15)
        self.assertEqual([item.ticker for item in first[:6]], ['B0', 'C0', 'B1', 'C1', 'B2', 'C2'])
        self.assertEqual([item.ticker for item in first[-3:]], ['PB0', 'PB1', 'PB2'])
        request = Mock(side_effect=request_for({item.ticker: item.exchange for item in first}))
        result = verify.verify(first, request)
        self.assertEqual(result['request_attempts'], 30)
        self.assertEqual(request.call_count, 30)
        self.assertEqual(result['income_statement_status_counts'], {'available': 15})
        self.assertNotIn('9876543210', json.dumps(result))
        self.assertNotIn('synthetic secret', json.dumps(result))

    def test_uses_observed_fmp_spelling_and_keeps_classes_distinct(self):
        selection = verify.select_sample(resolution(
            event('NYSE', 'MUL.A', fund=True, observed='MUL-A'),
            event('NYSE', 'MUL.B', fund=True, observed='MUL-B'),
            event('NYSE', 'MUL.A', fund=True, observed='MUL.A'),
        ))
        self.assertEqual([item.ticker for item in selection], ['MUL-A', 'MUL-B'])

    def test_uses_representative_reserve_only_if_venue_has_no_priority_candidate(self):
        reserve = event('AMEX', 'RSV', kind='sygnal_akcji')
        first = verify.select_sample(resolution(event('NYSE', 'MISSING'), reserve))
        self.assertEqual([(item.ticker, item.group) for item in first],
                         [('MISSING', 'brakujaca_akcja_zwykla'), ('RSV', 'rezerwowa')])
        self.assertEqual(sum(verify._sample_summary(first)['NASDAQ'].values()), 0)

    def test_budget_defensive_even_if_verify_gets_extra_candidates(self):
        [candidate] = verify.select_sample(resolution(event('NYSE', 'SYNTH')))
        request = Mock(side_effect=lambda *args: FMPConnectionError('private exception', retryable=True))
        result = verify.verify([candidate] * 16, request)
        self.assertEqual(result['request_attempts'], 30)
        self.assertEqual(request.call_count, 30)
        self.assertEqual(result['results'][-1]['signals'], ['pominieto'])
        self.assertNotIn('private exception', json.dumps(result))

    def test_401_and_429_stop_immediately(self):
        sample = verify.select_sample(resolution(event('NYSE', 'ONE'), event('NASDAQ', 'TWO')))
        for error in (FMPHTTPError(401), FMPRateLimitError(5)):
            with self.subTest(status=error.status_code):
                request = Mock(return_value=error)
                result = verify.verify(sample, request)
                request.assert_called_once()
                self.assertEqual(result['request_attempts'], 1)
                self.assertTrue(result['stopped_early'])
                self.assertEqual(result['results'][0]['checks']['profile']['http_status'], error.status_code)
                self.assertEqual(result['results'][0]['checks']['income-statement']['status'], 'skipped')

    def test_profile_and_fund_signals_do_not_decide_legal_classification(self):
        sample = verify.select_sample(resolution(event('AMEX', 'ONE'), event('NYSE', 'TWO', fund=True)))
        for fund, expected in ((True, 'flaga_funduszu_w_obu_odpowiedziach'),
                               (False, 'flaga_funduszu_rozni_endpointy')):
            def request(endpoint, params, timeout):
                ticker = params['symbol']
                if endpoint != 'profile':
                    return FMPHTTPError(402) if ticker == 'ONE' else income(ticker)
                if ticker == 'ONE':
                    return profile(ticker, 'NYSE American')
                return profile(ticker, isFund=fund)
            result = verify.verify(sample, request)
            self.assertEqual(result['results'][0]['signals'],
                             ['mozliwe_ograniczenie_dostepu', 'roznica_pokrycia_screenera'])
            self.assertEqual(result['results'][1]['signals'], [expected])
            self.assertEqual(result['request_attempts'], 4)
            self.assertEqual(result['http_error_counts'], {402: 1})

    def test_checks_symbol_exchange_quarter_and_type_with_no_automatic_exclusion(self):
        [candidate] = verify.select_sample(resolution(event('NYSE', 'ABC.A', kind='akcja_uprzywilejowana')))
        result = verify._profile(profile('ABC-A', 'NASDAQ', isEtf=True), candidate)
        self.assertFalse(result['exchange_match'])
        self.assertEqual(result['instrument_signal'], 'flaga_etf')
        self.assertEqual(verify._profile(profile('ABCA'), candidate), {'status': 'symbol_mismatch'})
        self.assertEqual(verify._statement(income('ABC-A', period='FY'), candidate), {'status': 'invalid_quarter'})
        self.assertEqual(verify._statement(income('ABC-A', revenue=None), candidate), {'status': 'missing_revenue'})
        self.assertEqual(verify._statement([], candidate), {'status': 'empty'})
        self.assertEqual(verify._profile(profile('ABC-A', 'NYSE Arca'), candidate)['exchange_match'], False)

    def test_dry_run_and_declined_consent_never_read_key_or_request(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / verify.RESOLUTION).write_text(json.dumps(resolution(event('NYSE', 'HIDDEN'))))
            console = io.StringIO()
            with patch('paumotu_verify._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_verify._live_allowed', return_value=True), \
                 patch('paumotu_verify._stored_key') as key, patch('paumotu_verify._request') as request, \
                 patch('builtins.input', return_value='nie'), contextlib.redirect_stdout(console):
                self.assertEqual(verify.main([]), 0)
                self.assertEqual(verify.main(['--live']), 2)
            key.assert_not_called()
            request.assert_not_called()
            self.assertFalse((folder / verify.OUTPUT).exists())
            self.assertNotIn('HIDDEN', console.getvalue())

    def test_consent_writes_only_private_observations_without_key_or_values(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            folder = Path(temporary)
            source = folder / verify.RESOLUTION
            source.write_text(json.dumps(resolution(event('NYSE', 'SYNTH'))))
            catalogue = folder / 'paumotu_universe.json'
            catalogue.write_bytes(b'old')

            def request(*args):
                self.assertEqual(os.environ['FMP_API_KEY'], 'synthetic-key')
                return request_for({'SYNTH': 'NYSE'})(*args)

            console = io.StringIO()
            with patch('paumotu_verify._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_verify._live_allowed', return_value=True), \
                 patch('paumotu_verify._stored_key', return_value='synthetic-key'), \
                 patch('paumotu_verify._request', side_effect=request), \
                 patch('builtins.input', return_value='TAK'), contextlib.redirect_stdout(console):
                self.assertEqual(verify.main(['--live']), 0)
            output = (folder / verify.OUTPUT).read_text(encoding='utf-8')
            self.assertEqual(json.loads(output)['request_attempts'], 2)
            self.assertEqual(catalogue.read_bytes(), b'old')
            self.assertNotIn('FMP_API_KEY', os.environ)
            self.assertNotIn('synthetic-key', output + console.getvalue())
            self.assertNotIn('9876543210', output + console.getvalue())
            self.assertNotIn('SYNTH', console.getvalue())


if __name__ == '__main__':
    unittest.main()
