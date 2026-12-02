import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paumotu_integration as integration
import paumotu_universe as universe
from fmp_client import FMPHTTPError, FMPRateLimitError
from test_paumotu_integration import inputs, reference
from test_paumotu_recovery import NOW
from test_paumotu_universe import DIRECTORIES, fmp_row


class WorkingRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {'LOCALAPPDATA': temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('FMP_API_KEY', None)
        self.directory = Path(temporary.name) / 'DzikiRadar' / 'dane'
        self.directory.mkdir(parents=True)
        events = [reference(ticker) for ticker in ('NEW', 'LATE', 'MOVED', 'DOWN', 'CLOSED')]
        for event in events:
            event['nasdaq_trader'][0]['name'] = 'Synthetic Inc. - Common Stock'
        for name, value in zip((integration.RESOLUTION, integration.PROGRESS, integration.RECOVERED),
                               inputs(events,
                                      {'DOWN': 'unavailable', 'CLOSED': 'inactive'})):
            universe._save_json(self.directory / name, value)
        (self.directory / universe.DIAGNOSTICS).write_bytes(b'{"listing_count":5096}')
        other = DIRECTORIES['otherlisted.txt'].split('File Creation Time:')[0]
        self.directories = {
            'nasdaqlisted.txt': DIRECTORIES['nasdaqlisted.txt'].split('File Creation Time:')[0],
            'otherlisted.txt': other + ''.join(
                f'{ticker}|Synthetic Inc. - Common Stock|{market}|{ticker}|N|100|N|{ticker}\n'
                for ticker, market in (('NEW', 'N'), ('LATE', 'N'), ('MOVED', 'A'),
                                       ('DOWN', 'N'), ('CLOSED', 'N'), ('MISSING', 'N'))),
        }
        self.payload = {
            'NASDAQ': [fmp_row('SNTH', 'NASDAQ')],
            'NYSE': [fmp_row('DUAL-A', 'NYSE'), fmp_row('DUAL.B', 'NYSE'),
                     fmp_row('DUAL.A', 'NYSE', 42), fmp_row('DUAL-PC', 'NYSE')],
            'AMEX': [fmp_row('AME', 'AMEX')],
        }
        self.request = Mock(side_effect=lambda _, params, timeout: self.payload[params['exchange']])
        self.download = Mock(side_effect=lambda name: self.directories[name] +
                             'File Creation Time: ' + self.now.astimezone(universe.ET).strftime('%m%d%Y%H:%M') +
                             '|||||||\n')
        self.now = NOW + timedelta(hours=1)

    def cli(self, choices, *args, allowed=True):
        terminal = io.StringIO()
        with (redirect_stdout(terminal), patch.object(integration, '_live_allowed', return_value=allowed),
              patch.object(integration, '_request', self.request),
              patch.object(integration, '_download_directory', self.download),
              patch.object(integration, '_stored_key', return_value='synthetic-key'),
              patch.object(integration, 'datetime') as clock,
              patch('builtins.input', side_effect=choices)):
            clock.now.return_value = self.now
            code = integration.main(['--refresh-working', *args])
        self.assertNotIn('synthetic-key', terminal.getvalue())
        self.assertNotIn('DUAL', terminal.getvalue())
        self.assertNotIn('FMP_API_KEY', os.environ)
        return code

    def working(self):
        return json.loads((self.directory / integration.WORKING).read_text(encoding='utf-8'))

    def test_partial_catalogue_uses_reconciled_records_and_keeps_recovery_context(self):
        before = {path.name: path.read_bytes() for path in self.directory.iterdir()}
        self.assertEqual(self.cli(['TAK', 'TAK']), 0)
        work = self.working()
        self.assertEqual(work['document_type'], 'paumotu_working_universe')
        self.assertFalse(work['coverage_complete'])
        self.assertEqual(work['coverage']['attempts'], 5)
        self.assertEqual({row['ticker'] for row in work['companies']},
                         {'AME', 'SNTH', 'DUAL.B', 'DUAL-PC', 'NEW', 'LATE'})
        self.assertEqual(work['counts'], {'dodany': 2, 'niedostepny': 1, 'nieaktywny': 1,
                                         'brak_potwierdzenia_w_biezacym_katalogu': 1})
        self.assertIn('disputed_listing_withheld', {row['reason'] for row in work['coverage']['discrepancies']})
        self.assertEqual({name: (self.directory / name).read_bytes() for name in before}, before)
        self.assertFalse((self.directory / universe.OUTPUT).exists())
        self.assertEqual(self.request.call_count, 3)

    def test_current_reconciliation_wins_over_recovery_and_keeps_backup(self):
        self.assertEqual(self.cli(['TAK', 'TAK']), 0)
        previous = (self.directory / integration.WORKING).read_bytes()
        self.now += timedelta(hours=1)
        self.payload['NYSE'].append(fmp_row('NEW', 'NYSE', 12345))
        self.assertEqual(self.cli(['TAK', 'TAK']), 0)
        result = self.working()
        self.assertEqual(result['counts']['obecny_w_bazie'], 1)
        [new] = [row for row in result['companies'] if row['ticker'] == 'NEW']
        self.assertEqual(new['market_cap_usd'], 12345)
        self.assertNotIn('recovery_provenance', new)
        self.assertEqual((self.directory / integration.BACKUP).read_bytes(), previous)

    def test_stale_recovery_and_moved_listing_are_retained_without_insertion(self):
        self.now = NOW + timedelta(days=8)
        self.assertEqual(self.cli(['TAK', 'TAK']), 0)
        self.assertEqual(self.working()['counts']['nieaktualne_sprawdzenie'], 3)
        self.assertEqual(len(self.working()['companies']), 4)

    def test_first_and_second_confirmations_and_windows_guard(self):
        self.assertEqual(self.cli([], allowed=False), 2)
        self.assertEqual(self.cli(['NIE']), 1)
        self.request.assert_not_called()
        self.download.assert_not_called()
        self.assertEqual(self.cli(['TAK', 'NIE']), 1)
        self.assertFalse((self.directory / integration.WORKING).exists())

    def test_budget_and_http_stop_preserve_working_and_backup(self):
        self.assertEqual(self.cli(['TAK', 'TAK']), 0)
        previous = (self.directory / integration.WORKING).read_bytes()
        for error in (None, FMPHTTPError(401), FMPRateLimitError(60)):
            self.request.reset_mock()
            if error is not None:
                self.request.side_effect = lambda *args: error
            self.assertEqual(self.cli(['TAK'], '--max-attempts', '3'), 1)
            self.request.assert_called_once()
            self.assertEqual((self.directory / integration.WORKING).read_bytes(), previous)
            self.assertFalse((self.directory / integration.BACKUP).exists())

    def test_partial_snapshot_cannot_be_saved_as_complete_base(self):
        with patch.object(universe, '_save_json') as save:
            self.assertFalse(universe._save(self.directory / universe.OUTPUT, {'coverage_complete': False}))
        save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
