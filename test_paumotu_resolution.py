import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import paumotu_resolution as resolution


def reference(ticker, name, share_type='equity', exchange='NYSE'):
    return {'ticker': ticker, 'name': name, 'share_type': share_type, 'exchange': exchange,
            'normalized_aliases': [ticker.replace('-', '.')]}


def fmp(ticker, *, market='NYSE', active=True, fund=False, etf=False):
    return {'ticker': ticker, 'exchange_short_name': market, 'is_active': active,
            'is_fund': fund, 'is_etf': etf, 'marketCap': 123456789, 'apikey': 'synthetic-secret'}


def event(reason, *refs, rows=(), exchange='NYSE', hints=(), **extras):
    return {'reason': reason, 'exchange': exchange, 'nasdaq_trader': list(refs),
            'fmp': list(rows), 'ticker_hints': list(hints), **extras}


def report(*events):
    return {'schema_version': 1, 'coverage_complete': False, 'listing_count': 17,
            'generated_at': '2026-12-02T18:00:00+00:00', 'discrepancies': list(events)}


class ResolutionTests(unittest.TestCase):
    def test_explicit_types_and_fund_flag_are_handled_independently(self):
        cases = [
            ('A', 'Synthetic Company Inc. Class A Common Stock', 'akcja_zwykla', False),
            ('B', 'Synthetic Closed-End Fund Common Shares', 'fundusz_zamkniety', True),
            ('C', 'Synthetic ETF Shares', 'etf', True),
            ('D', 'Synthetic REIT, Inc. Common Stock', 'reit', True),
            ('E', 'Synthetic Business Development Company Common Stock', 'bdc', True),
            ('F', 'Synthetic Inc. Series B Preferred Stock', 'akcja_uprzywilejowana', False),
            ('G', 'Synthetic REIT, Inc. Warrants to buy Common Stock', 'warrant', True),
            ('H', 'Synthetic Trust', 'sygnal_akcji', False),
            ('I', 'Synthetic Corp. Units consisting of Common Stock and Warrants', 'jednostka_pakietowa', True),
            ('J', 'Synthetic Corp. Depositary Shares representing Preferred Stock', 'kwit_depozytowy', True),
            ('K', 'Synthetic Corp. Senior Notes due 2030', 'dlug_lub_etn', True),
        ]
        data = resolution.analyze(report(*(
            event(resolution.DIFFERENCE, reference(ticker, name), rows=[fmp(ticker, fund=True)],
                  excluded_by='fmp_flags')
            for ticker, name, _, _ in cases
        )))
        for outcome, (ticker, name, kind, resolved) in zip(data['zdarzenia'], cases):
            with self.subTest(ticker=ticker):
                self.assertEqual(outcome['typ'], kind)
                self.assertEqual(outcome['status_analizy'], 'rozstrzygniety' if resolved else 'wymaga_weryfikacji')
        summary = data['podsumowanie']
        self.assertEqual(summary['equity_oznaczone_przez_fmp_jako_fundusz_bez_etf'], len(cases))
        self.assertEqual(summary['rozstrzygniete'] + summary['wymagaja_weryfikacji'], len(cases))
        self.assertFalse(data['coverage_complete_z_raportu'])
        self.assertEqual(data['uzgodnione_notowania_z_raportu'], 17)

    def test_missing_signals_do_not_become_confirmed_causes(self):
        data = resolution.analyze(report(
            event(resolution.ABSENT, reference('ABC.A', 'Synthetic Corp. Class A Common Stock'),
                  hints=[fmp('ABCA')]),
            event(resolution.ABSENT, reference('MOVED', 'Synthetic Corp. Common Stock')),
            event(resolution.ABSENT, reference('NOHINT', 'Synthetic Corp. Common Stock')),
            event(resolution.UNUSABLE, reference('BADFLAG', 'Synthetic Corp. Common Stock'),
                  rows=[fmp('BADFLAG', active=False)]),
            event('fmp_ticker_without_reference', rows=[fmp('MOVED', market='NASDAQ')], exchange='NASDAQ'),
        ))
        self.assertEqual(data['podsumowanie']['brak_tickera_wedlug_sladu'], {
            'slad_wariantu_tickera': 1, 'slad_w_innej_gieldzie': 1, 'brak_sladu_w_raporcie': 1,
        })
        self.assertEqual(data['podsumowanie']['nieuzyteczne_dopasowanie_wedlug_sladu'],
                         {'wiersz_bez_prawidlowych_flag': 1})
        for item in data['zdarzenia'][:4]:
            self.assertTrue(item['przyczyna_niepotwierdzona'])
            self.assertEqual(item['status_analizy'], 'wymaga_weryfikacji')
        self.assertNotIn('synthetic-secret', json.dumps(data))
        self.assertNotIn('123456789', json.dumps(data))

    def test_ambiguous_alias_is_not_resolved_by_similar_ticker(self):
        base = reference('ABC.A', 'Synthetic Corp. Class A Ordinary Shares')
        other = reference('ABC.B', 'Synthetic Corp. Class B Ordinary Shares')
        other['normalized_aliases'].append('ABC.A')
        data = resolution.analyze(report(
            event('ambiguous_normalized_alias', base, other, rows=[fmp('ABC-A')]),
            event(resolution.UNUSABLE, base, rows=[fmp('ABC-A')]),
        ))
        self.assertEqual(data['podsumowanie']['nieuzyteczne_dopasowanie_wedlug_sladu'], {'konflikt_aliasu': 1})
        self.assertTrue(all(item['status_analizy'] == 'wymaga_weryfikacji' for item in data['zdarzenia']))

    def test_unknown_event_is_preserved_and_false_schema_is_rejected(self):
        result = resolution.analyze(report(event('future_reason')))
        self.assertEqual(result['zdarzenia'][0]['reason'], 'future_reason')
        self.assertEqual(result['podsumowanie']['wymagaja_weryfikacji'], 1)
        for data in (report() | {'schema_version': True}, report(event('test') | {'fmp': [None]})):
            with self.assertRaises(resolution.UniverseError):
                resolution.analyze(data)

    def test_writes_private_analysis_without_key_network_or_catalogue_update(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            source = folder / resolution.DIAGNOSTICS
            output = folder / resolution.OUTPUT
            source.write_text(json.dumps(report(event(resolution.ABSENT,
                              reference('HIDDEN', 'Hidden Company Inc. Common Stock')))), encoding='utf-8')
            catalogue = folder / 'paumotu_universe.json'
            catalogue.write_bytes(b'old catalogue')
            original = source.read_bytes()
            console = io.StringIO()
            with patch('paumotu_resolution._private_path', side_effect=lambda name: folder / name), \
                 patch('paumotu_universe._request') as network, patch('paumotu_universe._stored_key') as key, \
                 contextlib.redirect_stdout(console):
                self.assertEqual(resolution.main(), 0)
            network.assert_not_called()
            key.assert_not_called()
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(catalogue.read_bytes(), b'old catalogue')
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['podsumowanie']['zdarzenia'], 1)
            self.assertNotIn('HIDDEN', console.getvalue())


if __name__ == '__main__':
    unittest.main()
