import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import dziki_analityk as analyst
from test_score_finance import facts


DAY = '2026-12-01'
END = '2026-09-30'
ROW = {'ticker': 'SYN-A', 'listing_symbol': 'SYN.A', 'exchange': 'NYSE', 'share_type': 'equity',
       'share_class': 'A', 'share_series': None, 'company_name': 'Synthetic Inc.'}
CATALOGUE = {'schema_version': 1, 'document_type': 'paumotu_working_universe',
             'coverage_complete': False, 'companies': [ROW]}


def reference(day=END, source='Syntetyczny raport'):
    return {'source': source, 'data_date': day}


def packet(**components):
    return {'schema_version': 1, 'listing': {key: ROW[key] for key in analyst.IDENTITY},
            'components': components}


def health(**values):
    return {'sec_company_facts': {**reference(source='SEC test / CIK 100'),
                                  'cik': 100, 'document': {'cik': 100, **facts(**values)}}}


def shares():
    return {'outstanding_shares': {
        'basis': 'unadjusted_listing_class', 'metric': 'actual_shares_outstanding',
        'previous': {**reference('2025-09-30'), 'shares': 100},
        'current': {**reference(), 'shares': 210},
        'splits': {**reference(), 'coverage_from': '2025-09-30', 'complete': True,
                   'events': [{'effective_date': '2026-06-01', 'old_shares': 1, 'new_shares': 2}]},
    }}


class AnalystTests(unittest.TestCase):
    def analyze(self, data=None, day=DAY):
        return analyst.analyze(analyst.select_listing(CATALOGUE, 'SYN.A', 'NYSE'), data, as_of=day)

    def test_selects_alias_by_venue_and_rejects_class_and_ambiguity(self):
        same_on_other_venue = ROW | {'exchange': 'AMEX'}
        catalogue = CATALOGUE | {'companies': [ROW, same_on_other_venue]}
        self.assertEqual(analyst.select_listing(catalogue, 'syn-a', 'NYSE', share_class='A'), ROW)
        with self.assertRaises(analyst.AnalysisError):
            analyst.select_listing(catalogue, 'SYN.A', 'AMEX', share_class='B')
        with self.assertRaises(analyst.AnalysisError):
            analyst.select_listing(catalogue, 'SYNA', 'NYSE')
        with self.assertRaises(analyst.AnalysisError):
            analyst.select_listing(catalogue | {'companies': [ROW, ROW]}, 'SYN.A', 'NYSE')

    def test_empty_analysis_preserves_weights_and_null(self):
        result = self.analyze()
        self.assertEqual(result['schema_version'], 1)
        self.assertEqual([component['max_points'] for component in result['components'].values()],
                         [28, 26, 15, 12, 10, 9])
        self.assertEqual(result['summary'], {'points': None, 'assessed_max': 0, 'max_points': 100,
                                             'completeness_pct': 0, 'complete': False})

    def test_partial_financial_score_reuses_sec_rules_without_scaling(self):
        data = packet(financial_health=health(assets=20, liabilities=100, cashflow=False))
        result = self.analyze(data)
        self.assertEqual(result['summary'], {'points': 0, 'assessed_max': 4, 'max_points': 100,
                                             'completeness_pct': 4, 'complete': False})
        assessed, unassessed, _ = result['components']['financial_health']['evaluations']
        self.assertEqual((assessed['points'], assessed['data_date'], assessed['source']),
                         (0, END, 'SEC test / CIK 100'))
        self.assertTrue(assessed['reason'])
        self.assertIsNone(unassessed['points'])
        self.assertEqual(self.analyze(data, '2026-10-01')['summary']['assessed_max'], 0)

    def test_full_financial_component_stays_at_12_of_100(self):
        data = packet(financial_health=health(assets=300_000_000, liabilities=100_000_000,
                                              cash=300_000_000))
        result = self.analyze(data)
        self.assertEqual(result['summary']['points'], 11)
        self.assertEqual(result['summary']['assessed_max'], 12)
        self.assertEqual(result['summary']['completeness_pct'], 12)

    def test_consolidated_growth_is_separate_from_reported_organic(self):
        data = packet(organic_growth={'consolidated_revenue': {
            **reference(), 'previous_data_date': '2025-09-30', 'current': 130, 'previous': 100,
            'currency': 'USD',
        }})
        organic = self.analyze(data)['components']['organic_growth']
        self.assertEqual(organic['facts'][0]['metric'], 'consolidated_revenue')
        self.assertEqual(organic['calculations'][0]['value'], 30)
        self.assertIsNone(organic['points'])
        data['components']['organic_growth']['reported_organic_growth'] = {
            **reference(), 'percent': 10, 'definition': 'Po korekcie o zmianę zakresu konsolidacji.'
        }
        organic = self.analyze(data)['components']['organic_growth']
        self.assertIn('reported_organic_growth_pct', [row['metric'] for row in organic['facts']])
        self.assertEqual(organic['calculations'][0]['metric'], 'consolidated_revenue_growth_pct')
        self.assertIsNone(organic['points'])

    def test_facts_interpretations_and_hypotheses_stay_separate(self):
        data = packet(contracts_orders={'facts': [{**reference(), 'text': 'Zawarto umowę.'}],
                    'interpretations': [{**reference(), 'text': 'Termin dostawy jest krótki.'}],
                    'hypotheses': [{**reference(), 'text': 'Umowa może zostać przedłużona.'}]})
        result = self.analyze(data)['components']
        for field in ('facts', 'interpretations', 'hypotheses'):
            self.assertEqual(len(result['contracts_orders'][field]), 1)
            self.assertEqual(result['scalability'][field], [])
        self.assertIsNone(result['contracts_orders']['points'])

    def test_net_shares_adjusts_split_and_reverse_split(self):
        data = packet(net_share_dilution=shares())
        def change():
            return self.analyze(data)['components']['net_share_dilution']['calculations'][0]['value']
        self.assertEqual(change(), 5)
        share_data = data['components']['net_share_dilution']['outstanding_shares']
        share_data['splits']['events'].append({'effective_date': END, 'old_shares': 2, 'new_shares': 1})
        share_data['current']['shares'] = 95
        self.assertEqual(change(), -5)
        share_data['current']['shares'] = 100
        self.assertEqual(change(), 0)

    def test_split_history_missing_or_unconfirmed_never_assumes_no_splits(self):
        data = packet(net_share_dilution=shares())
        share_data = data['components']['net_share_dilution']['outstanding_shares']
        for confirmation in (False, None, True):
            with self.subTest(confirmation=confirmation):
                share_data['splits']['complete'] = confirmation
                share_data['splits']['coverage_from'] = '2025-10-01'
                component = self.analyze(data)['components']['net_share_dilution']
                self.assertEqual(component['calculations'], [])
                self.assertIsNone(component['points'])

    def test_invalid_identity_provenance_split_and_evidence_date_are_rejected(self):
        wrong_listing = packet()
        wrong_listing['listing']['share_class'] = 'B'
        wrong_cik = packet(financial_health=health())
        wrong_cik['components']['financial_health']['sec_company_facts']['cik'] = 999
        bad_split = packet(net_share_dilution=shares())
        bad_split['components']['net_share_dilution']['outstanding_shares']['splits']['events'][0]['old_shares'] = 0
        for bad in (wrong_listing, wrong_cik, bad_split,
                    packet(valuation={'facts': [{'text': 'Brak źródła', 'data_date': END}]}),
                    packet(valuation={'facts': [{**reference('2027-01-01'), 'text': 'Przyszła informacja.'}]})):
            with self.assertRaises(analyst.AnalysisError):
                self.analyze(bad)

    def test_cli_writes_local_document_only_on_request_and_uses_no_network(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {'LOCALAPPDATA': root}):
            folder = Path(root) / 'DzikiRadar' / 'dane'
            folder.mkdir(parents=True)
            (folder / analyst.WORKING).write_text(json.dumps(CATALOGUE), encoding='utf-8')
            (folder / analyst.EVIDENCE).write_text(
                json.dumps(packet(financial_health=health(assets=100, liabilities=100, cashflow=False))),
                encoding='utf-8',
            )
            with (redirect_stdout(io.StringIO()), patch('socket.create_connection', side_effect=AssertionError),
                  patch('requests.Session.request', side_effect=AssertionError),
                  patch('radar_local._read_key', side_effect=AssertionError)):
                args = ['SYN-A', '--exchange', 'NYSE', '--as-of', DAY, '--use-evidence']
                self.assertEqual(analyst.main(args), 0)
                self.assertFalse((folder / analyst.OUTPUT).exists())
                self.assertEqual(analyst.main(args + ['--save']), 0)
            output = json.loads((folder / analyst.OUTPUT).read_text(encoding='utf-8'))
            self.assertEqual(output['summary']['points'], 1)
            self.assertEqual(output['summary']['assessed_max'], 4)


if __name__ == '__main__':
    unittest.main()
