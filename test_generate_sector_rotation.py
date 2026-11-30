import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fmp_client import FMPConnectionError, FMPHTTPError, FMPRateLimitError
from generate_sector_rotation import main
from sector_rotation import BENCHMARK, SECTORS


class GenerateSectorRotationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.calendar = directory / "calendar.json"
        self.output = directory / "sector_rotation.json"
        self.secret = "fake-fmp-secret-for-generator-tests"
        self.enterContext(patch.dict(os.environ, {"FMP_API_KEY": self.secret}))
        self.transport = self.enterContext(patch("fmp_client._request", side_effect=self.eod))
        self.sleep = self.enterContext(patch("fmp_client.time.sleep"))
        self.now = datetime(2026, 11, 27, 18, 30, tzinfo=timezone.utc)

        # 40 wcześniejszych sesji, pominięte Święto Dziękczynienia,
        # następnie skrócona sesja i przyszła sesja zwykła.
        day = date(2026, 11, 25)
        self.sessions = []
        while len(self.sessions) < 40:
            if day.weekday() < 5:
                self.sessions.append(day.isoformat())
            day -= timedelta(days=1)
        self.sessions.reverse()
        self.sessions.extend(("2026-11-27", "2026-11-30"))
        entries = [{"date": day} for day in self.sessions]
        entries[-2]["close_et"] = "13:00"
        self.calendar.write_text(json.dumps({"sessions": entries}), encoding="utf-8")

    def eod(self, endpoint, params, timeout):
        self.assertEqual(endpoint, "historical-price-eod/full")
        self.assertNotIn("apikey", params)
        return [
            {
                "symbol": params["symbol"], "date": day, "close": 100,
                "open": 100, "high": 100, "low": 100, "volume": 500 if day == "2026-11-27" else 1000,
            }
            for day in self.sessions if params["from"] <= day <= params["to"]
        ]

    def run_generator(self, *args):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--calendar", str(self.calendar), *args], now=self.now)
        text = stdout.getvalue()
        self.assertNotIn(self.secret, text + stderr.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        return code, json.loads(text)

    def test_saves_current_snapshot_with_shortened_session(self):
        code, report = self.run_generator("--output", str(self.output))
        self.assertEqual(code, 0)
        self.assertTrue(report["snapshot_written"])
        self.assertEqual(report["as_of_session"], "2026-11-27")
        self.assertEqual(self.transport.call_count, 12)
        requests = [item.args[1] for item in self.transport.call_args_list]
        self.assertEqual([item["symbol"] for item in requests], [BENCHMARK, *(s[1] for s in SECTORS)])
        self.assertTrue(all(item["from"] == self.sessions[1] for item in requests))
        self.assertTrue(all(item["to"] == "2026-11-27" for item in requests))
        content = self.output.read_text(encoding="utf-8")
        self.assertNotIn(self.secret, content)
        snapshot = json.loads(content)
        self.assertEqual(snapshot["as_of_session"], "2026-11-27")
        self.assertEqual(snapshot["shortened_sessions"], ["2026-11-27"])
        self.assertEqual(snapshot["price_basis"], "split_adjusted_close")
        self.assertTrue(snapshot["coverage"]["ranking_ready"])
        self.assertAlmostEqual(snapshot["sectors"][0]["windows"]["5"]["volume_change_pct"], -10)

    def test_before_shortened_close_uses_previous_market_session(self):
        self.now = datetime(2026, 11, 27, 17, 59, tzinfo=timezone.utc)
        code, report = self.run_generator("--check-access")
        self.assertEqual(code, 0)
        self.assertEqual(report["as_of_session"], "2026-11-25")
        self.assertEqual(report["symbols"]["SPY"]["matched_sessions"], 40)
        self.assertFalse(report["snapshot_written"])
        self.assertFalse(self.output.exists())

    def test_regular_close_uses_new_york_daylight_time(self):
        self.sessions[-2:] = ["2026-10-30", "2026-11-02"]
        day = date(2026, 10, 29)
        earlier = []
        while len(earlier) < 40:
            if day.weekday() < 5:
                earlier.append(day.isoformat())
            day -= timedelta(days=1)
        self.sessions[:40] = reversed(earlier)
        self.calendar.write_text(json.dumps({"sessions": [{"date": day} for day in self.sessions]}))
        for hour, expected in ((19, "2026-10-29"), (20, "2026-10-30")):
            with self.subTest(hour=hour):
                self.now = datetime(2026, 10, 30, hour, tzinfo=timezone.utc)
                code, report = self.run_generator("--check-access")
                self.assertEqual(code, 0)
                self.assertEqual(report["as_of_session"], expected)

    def test_check_access_limits_http_to_twelve_without_retries(self):
        self.transport.side_effect = lambda *args: FMPConnectionError(self.secret, retryable=True)
        code, report = self.run_generator("--check-access")
        self.assertEqual(code, 1)
        self.assertEqual(self.transport.call_count, 12)
        self.assertEqual(len(report["symbols"]), 12)
        self.assertEqual(report["symbols"]["SPY"]["status"], "FMPConnectionError")
        self.sleep.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_full_run_limits_http_to_twenty_four_including_retries(self):
        self.transport.side_effect = lambda *args: FMPConnectionError(self.secret, retryable=True)
        code, report = self.run_generator("--output", str(self.output))
        self.assertEqual(code, 1)
        self.assertEqual(self.transport.call_count, 24)
        self.assertIn("FMPRequestBudgetError", {item["status"] for item in report["symbols"].values()})
        self.assertIn("skipped", {item["status"] for item in report["symbols"].values()})
        self.assertFalse(self.output.exists())

    def test_rate_limit_stops_following_symbols_and_keeps_old_snapshot(self):
        old = b'{"as_of_session":"2026-11-25"}\n'
        self.output.write_bytes(old)
        self.transport.side_effect = lambda *args: FMPRateLimitError(60)
        code, report = self.run_generator("--output", str(self.output))
        self.assertEqual(code, 1)
        self.transport.assert_called_once()
        self.assertEqual(report["symbols"]["SPY"]["http_status"], 429)
        self.assertEqual(report["symbols"]["SPY"]["retry_after_seconds"], 60)
        self.assertEqual(report["symbols"]["XLE"]["status"], "skipped")
        self.assertEqual(self.output.read_bytes(), old)

    def test_missing_session_and_access_error_keep_old_snapshot(self):
        old = b'{"as_of_session":"2026-11-25"}\n'
        self.output.write_bytes(old)

        def partial(endpoint, params, timeout):
            if params["symbol"] == "XLF":
                return FMPHTTPError(403)
            rows = self.eod(endpoint, params, timeout)
            return rows[:-1] if params["symbol"] == "XLE" else rows

        self.transport.side_effect = partial
        code, report = self.run_generator("--output", str(self.output))
        self.assertEqual(code, 1)
        self.assertEqual(report["symbols"]["XLE"], {"status": "incomplete", "matched_sessions": 39})
        self.assertEqual(report["symbols"]["XLF"]["http_status"], 403)
        self.assertEqual(report["symbols"]["XLRE"]["status"], "ok")
        self.assertFalse(report["snapshot_written"])
        self.assertEqual(self.output.read_bytes(), old)

    def test_missing_key_and_invalid_calendar_make_no_requests(self):
        with patch.dict(os.environ, {"FMP_API_KEY": ""}):
            code, report = self.run_generator("--check-access")
        self.assertEqual((code, report["status"]), (1, "FMPConfigurationError"))
        for content in (
            self.secret, '{"sessions":[]}', '{"sessions":[{"date":"2026-11-28"}]}',
            '{"sessions":[{"date":"2026-11-27","close_et":"13:00+00:00"}]}',
            '{"sessions":[{"date":"2026-11-27"},{"date":"2026-11-27"}]}',
        ):
            with self.subTest(content=content):
                self.calendar.write_text(content)
                code, report = self.run_generator("--check-access")
                self.assertEqual((code, report["status"]), (1, "input_error"))
        self.transport.assert_not_called()

    def simulated_git_directory(self):
        git_tree = self.output.parent / "repo"
        git_tree.mkdir()
        (git_tree / ".git").touch()
        return git_tree

    def make_symlink(self, link, target, *, target_is_directory=False):
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows: brak uprawnienia do tworzenia dowiązań (WinError 1314).")
            raise

    def assert_rejects_output_without_requests(self, path):
        code, report = self.run_generator("--output", str(path))
        self.assertEqual((code, report["status"]), (1, "input_error"))
        self.transport.assert_not_called()

    def test_refuses_git_directory_without_requests(self):
        git_tree = self.simulated_git_directory()
        for directory in (git_tree, Path(__file__).parent):
            with self.subTest(directory=directory):
                self.assert_rejects_output_without_requests(directory / self.output.name)

    def test_refuses_directory_symlink_into_git_without_requests(self):
        git_tree = self.simulated_git_directory()
        alias = self.output.parent / "alias"
        self.make_symlink(alias, git_tree, target_is_directory=True)
        self.assert_rejects_output_without_requests(alias / self.output.name)

    def test_refuses_output_file_symlink_without_requests(self):
        self.make_symlink(self.output, self.calendar)
        self.assert_rejects_output_without_requests(self.output)

    def test_failed_replace_preserves_snapshot_and_cleans_temporary_file(self):
        self.output.write_bytes(b'{"as_of_session":"2026-11-25"}\n')
        with patch("generate_sector_rotation.Path.replace", side_effect=OSError(self.secret)):
            code, report = self.run_generator("--output", str(self.output))
        self.assertEqual((code, report["status"]), (1, "write_error"))
        self.assertFalse(report["snapshot_written"])
        self.assertEqual(self.output.read_bytes(), b'{"as_of_session":"2026-11-25"}\n')
        self.assertEqual(list(self.output.parent.glob(".sector_rotation.*")), [])

    def test_argparse_does_not_echo_secret_passed_by_mistake(self):
        errors = io.StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit) as caught:
            main(["--calendar", str(self.calendar), "--check-access", self.secret], now=self.now)
        self.assertEqual(caught.exception.code, 2)
        self.assertNotIn(self.secret, errors.getvalue())
        self.transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
