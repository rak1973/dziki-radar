import contextlib
import io
import json
import os
import threading
import unittest
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import nyse_calendar
import radar_local


HOLIDAY_TABLE = '''
<table><tr><th>Holiday</th><th>2026</th><th>2027</th><th>2028</th></tr>
<tr><td>New Year’s Day</td><td>January 1</td><td>January 1</td><td>—*</td></tr>
<tr><td>Martin Luther King, Jr. Day</td><td>January 19</td><td>January 18</td><td>January 17</td></tr>
<tr><td>Washington's Birthday</td><td>February 16</td><td>February 15</td><td>February 21</td></tr>
<tr><td>Good Friday</td><td>April 3</td><td>March 26</td><td>April 14</td></tr>
<tr><td>Memorial Day</td><td>May 25</td><td>May 31</td><td>May 29</td></tr>
<tr><td>Juneteenth National Independence Day</td><td>June 19</td><td>June 18</td><td>June 19</td></tr>
<tr><td>Independence Day</td><td>July 3</td><td>July 5</td><td>July 4</td></tr>
<tr><td>Labor Day</td><td>September 7</td><td>September 6</td><td>September 4</td></tr>
<tr><td>Thanksgiving Day</td><td>November 26</td><td>November 25</td><td>November 23</td></tr>
<tr><td>Christmas Day</td><td>December 25</td><td>December 24</td><td>December 25</td></tr></table>
<p>Each market will close early at 1:00 p.m. (1:15 p.m. for eligible options) on
Friday, November 27, 2026, Friday, November 26, 2027, and Friday, November 24, 2028.</p>
<p>Each market will close early at 1:00 p.m. (1:15 p.m. for eligible options) on Thursday, December 24, 2026.</p>
<p>Each market will close early at 1:00 p.m. (1:15 p.m. for eligible options) on Monday, July 3, 2028.</p>
'''


class CalendarTests(unittest.TestCase):
    def load(self, when, html=HOLIDAY_TABLE):
        class OfficialResponse(io.BytesIO):
            def geturl(self):
                return nyse_calendar.NYSE_URL

        with patch('nyse_calendar.urlopen', return_value=OfficialResponse(html.encode('utf-8'))):
            now = datetime.fromisoformat(when).replace(tzinfo=nyse_calendar.MARKET)
            return nyse_calendar.load_calendar(now)['sessions']

    def test_december_early_close_and_christmas(self):
        before = self.load('2026-12-24T12:59:59')
        after = self.load('2026-12-24T13:00:00')
        holiday = self.load('2026-12-25T18:00:00')
        self.assertEqual(len(after), 40)
        self.assertEqual(before[-1]['date'], '2026-12-23')
        self.assertEqual(after[-1], {'date': '2026-12-24', 'close_et': '13:00'})
        self.assertEqual(holiday, after)
        self.assertNotIn('2026-11-26', {item['date'] for item in after})

    def test_next_year_before_regular_close(self):
        sessions = self.load('2027-01-04T15:59:59')
        self.assertEqual(sessions[-1]['date'], '2026-12-31')
        self.assertEqual(self.load('2027-01-04T16:00:00')[-1]['date'], '2027-01-04')
        self.assertNotIn('2027-01-01', {item['date'] for item in sessions})

    def test_archive_for_completed_previous_year(self):
        import re
        next_table = '\n'.join(re.sub(r'(</(?:td|th)>)(?:<(?:td|th)>[^<]*</(?:td|th)>)', r'\1', line, count=1)
                               if '<tr>' in line else line for line in HOLIDAY_TABLE.splitlines())
        self.assertNotIn('<th>2026</th>', next_table)
        self.assertEqual(self.load('2027-01-04T15:00:00', next_table), self.load('2027-01-04T15:00:00'))

    def test_2028_before_and_after_july_shortened_session(self):
        self.assertEqual(self.load('2028-07-03T12:59:00')[-1]['date'], '2028-06-30')
        after = self.load('2028-07-04T16:01:00')
        self.assertEqual(after[-1], {'date': '2028-07-03', 'close_et': '13:00'})

    def test_unknown_year_and_malformed_publication_fail_closed(self):
        for day, html in (
            ('2029-01-04T17:00', HOLIDAY_TABLE),
            ('2027-01-04T17:00', '<html>Unavailable</html>'),
            ('2026-12-01T17:00', HOLIDAY_TABLE.replace('November 27, 2026', '')),
        ):
            with self.subTest(day=day), self.assertRaises(nyse_calendar.CalendarError):
                self.load(day, html)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.key = self.folder / 'test.dpapi'
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ))

    def test_shared_update_lock_and_recovery(self):
        lock = self.folder / 'update.lock'
        with radar_local._update_lock(lock):
            with self.assertRaisesRegex(radar_local.LocalError, 'już aktualizowany'):
                with radar_local._update_lock(lock):
                    self.fail("Wystartowała druga aktualizacja")
        with radar_local._update_lock(lock):
            pass

    def test_calendar_failure_stops_before_key_and_fmp(self):
        with patch('radar_local.load_calendar', side_effect=nyse_calendar.CalendarError('test')):
            with patch('radar_local.generate') as generator, patch('radar_local._read_key') as read:
                with self.assertRaises(nyse_calendar.CalendarError):
                    radar_local._update(self.folder, self.key)
        generator.assert_not_called()
        read.assert_not_called()

    def test_failed_update_keeps_previous_file_and_clears_key(self):
        snapshot = self.folder / radar_local.SNAPSHOT
        snapshot.write_text('{"synthetic":true}')
        with patch('radar_local.load_calendar', return_value={'sessions': []}), \
             patch('radar_local._read_key', return_value=('synthetic-key', False)), \
             patch('radar_local.generate', return_value=1) as generator, \
             patch('radar_local._save_key') as save:
            with self.assertRaisesRegex(radar_local.LocalError, 'Poprzednie dane'):
                radar_local._update(self.folder, self.key)
        generator.assert_called_once()
        save.assert_not_called()
        self.assertNotIn('FMP_API_KEY', os.environ)
        self.assertEqual(snapshot.read_text(), '{"synthetic":true}')

    def test_key_saved_only_with_consent_and_no_plaintext_written(self):
        for answer in ('', 't'):
            with self.subTest(answer=answer), \
                 patch('radar_local.load_calendar', return_value={'sessions': []}), \
                 patch('radar_local._read_key', return_value=('synthetic-key', False)), \
                 patch('radar_local.generate', side_effect=lambda *a, **k: self.check_env()), \
                 patch('builtins.input', return_value=answer), \
                 patch('radar_local._dpapi', return_value=b'test-ciphertext') as dpapi:
                radar_local._update(self.folder, self.key)
                if answer == 't':
                    dpapi.assert_called_once_with(b'synthetic-key')
                    self.assertEqual(self.key.read_bytes(), b'test-ciphertext')
                else:
                    dpapi.assert_not_called()
                    self.assertFalse(self.key.exists())
                self.assertNotIn('FMP_API_KEY', os.environ)

    def check_env(self):
        self.assertEqual(os.environ['FMP_API_KEY'], 'synthetic-key')
        return 0

    @unittest.skipUnless(os.name == 'nt', 'Rzeczywiste DPAPI jest dostępne tylko na Windows')
    def test_windows_dpapi_round_trip_under_current_account(self):
        radar_local._save_key(self.key, 'test-only-synthetic-key')
        self.assertNotIn(b'test-only-synthetic-key', self.key.read_bytes())
        self.assertEqual(radar_local._read_key(self.key), ('test-only-synthetic-key', True))


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.folder / radar_local.SNAPSHOT
        self.file.write_text(json.dumps({'synthetic': True}))
        self.server = self.enterContext(radar_local._Viewer(self.folder))
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.worker.join()

    def request(self, path, headers=None):
        with contextlib.closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)) as connection:
            connection.request('GET', path, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())

    def test_loopback_only_and_one_time_token(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        token = {'X-Dziki-Token': self.server.token}
        self.assertEqual(self.request('/private-snapshot')[0], 403)
        self.assertEqual(self.request('/private-snapshot', {**token, 'Origin': 'https://other.invalid'})[0], 403)
        self.assertEqual(self.request('/private-snapshot', {**token, 'Host': 'other.invalid'})[0], 403)
        self.assertEqual(self.request('/sector_rotation.json', token)[0], 404)
        self.assertEqual(self.request('/../fmp-key.dpapi', token)[0], 404)
        code, result, headers = self.request('/private-snapshot', token)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(result), {'synthetic': True})
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(self.request('/private-snapshot', token)[0], 403)

    def test_view_downloads_assets_and_missing_snapshot_is_handled(self):
        self.file.unlink()
        code, _, headers = self.request('/sector-rotation.html')
        self.assertEqual(code, 200)
        self.assertIn("connect-src 'self'", headers['Content-Security-Policy'])
        self.assertEqual(self.request('/sector-rotation.js')[2]['Content-Type'], 'text/javascript; charset=utf-8')
        self.assertEqual(self.request('/private-snapshot', {'X-Dziki-Token': self.server.token})[0], 404)


if __name__ == '__main__':
    unittest.main()
