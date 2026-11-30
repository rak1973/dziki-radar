"""Lokalny generator migawki EOD Rotacji kapitału.

Sprawdzenie dostępu:
    python generate_sector_rotation.py --calendar KALENDARZ.json --check-access
Generowanie:
    python generate_sector_rotation.py --calendar KALENDARZ.json --output /prywatny/katalog/sector_rotation.json

Kalendarz to JSON {"sessions": [{"date": "2026-11-27", "close_et": "13:00"}, ...]}.
Dla zwykłych sesji można pominąć close_et (domyślnie 16:00 w Nowym Jorku).
Podaj pełny, niezależny kalendarz giełdy w kolejności rosnącej, z pominięciem
dni bez handlu i z godziną wcześniejszego zamknięcia dla sesji skróconych.
Generator bierze ostatnich 40 rzeczywiście zakończonych sesji według zegara
America/New_York. Kalendarz musi obejmować aktualny okres i uwzględniać święta.
Katalog wynikowy musi istnieć i znajdować się poza katalogami roboczymi Git.
Klient pobiera klucz wyłącznie ze zmiennej środowiskowej FMP_API_KEY.
"""

import argparse
import json
import os
from datetime import date, datetime, time
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from fmp_client import (
    FMPClient,
    FMPConfigurationError,
    FMPError,
    FMPHTTPError,
    FMPRateLimitError,
    FMPRequestBudgetError,
)
from sector_rotation import BENCHMARK, SECTORS, WINDOWS, calculate_rotation


_MARKET_ZONE = ZoneInfo("America/New_York")
_REGULAR_CLOSE = time(16)
_REQUIRED_SESSIONS = 2 * max(WINDOWS)
_SYMBOLS = (BENCHMARK, *(ticker for _, ticker, _ in SECTORS))


class _GeneratorError(ValueError):
    """Przewidywalny błąd z komunikatem bez danych wejściowych."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("Niepoprawne argumenty. Użyj --help.")


def _closed_sessions(calendar_path, now):
    try:
        calendar = json.loads(calendar_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise _GeneratorError("Nie można odczytać JSON kalendarza.") from None
    if not isinstance(calendar, dict) or not isinstance(calendar.get("sessions"), list):
        raise _GeneratorError("Kalendarz musi zawierać listę sessions.")

    sessions = []
    shortened = []
    previous = None
    for entry in calendar["sessions"]:
        try:
            day = date.fromisoformat(entry["date"])
            close_text = entry.get("close_et", "16:00")
            closing = time.fromisoformat(close_text)
            if (
                day.isoformat() != entry["date"]
                or closing.isoformat(timespec="minutes") != close_text
                or not time(9, 30) < closing <= _REGULAR_CLOSE
                or day.weekday() >= 5
                or (previous is not None and day <= previous)
            ):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise _GeneratorError("Kalendarz zawiera błędną datę, godzinę lub kolejność sesji.") from None
        previous = day
        if datetime.combine(day, closing, _MARKET_ZONE) <= now:
            sessions.append(day.isoformat())
            if closing < _REGULAR_CLOSE:
                shortened.append(day.isoformat())
    if len(sessions) < _REQUIRED_SESSIONS:
        raise _GeneratorError("Kalendarz musi obejmować co najmniej 40 zakończonych sesji.")
    sessions = sessions[-_REQUIRED_SESSIONS:]
    return sessions, [session for session in shortened if session in sessions]


def _private_output(path):
    if path.name != "sector_rotation.json" or path.is_symlink():
        raise _GeneratorError("Wyjście musi być zwykłym plikiem sector_rotation.json.")
    try:
        directory = path.parent.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise _GeneratorError("Katalog wyjściowy musi istnieć.") from None
    source_tree = Path(__file__).resolve().parent
    if (
        not directory.is_dir()
        or directory.is_relative_to(source_tree)
        or any(_has_git_metadata(parent) for parent in (directory, *directory.parents))
    ):
        raise _GeneratorError("Katalog wyjściowy musi znajdować się poza repozytorium Git.")
    return directory / path.name


def _has_git_metadata(directory):
    git_dir = directory / ".git"
    # Katalog roboczy ma metadane HEAD, a worktree może mieć plik .git.
    return git_dir.is_file() or (git_dir / "HEAD").exists()


def _write_snapshot(path, snapshot):
    data = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".sector_rotation.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(data + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _error_report(error):
    # Operujemy na typach i liczbach, bez komunikatu i surowej odpowiedzi.
    report = {"status": type(error).__name__}
    if isinstance(error, FMPHTTPError):
        report["http_status"] = error.status_code
        if error.retry_after is not None and isfinite(error.retry_after):
            report["retry_after_seconds"] = error.retry_after
    return report


def _report_run(sessions, shortened, *, check_access):
    client = FMPClient(max_requests=12, max_retries=0) if check_access else FMPClient(max_requests=24)
    history = {}
    reports = {}
    blocked = False
    for symbol in _SYMBOLS:
        if blocked:
            reports[symbol] = {"status": "skipped"}
            continue
        try:
            history[symbol] = client.historical_prices(symbol, start=sessions[0], end=sessions[-1])
        except FMPError as error:
            reports[symbol] = _error_report(error)
            blocked = isinstance(error, (FMPRateLimitError, FMPRequestBudgetError, FMPConfigurationError))
            if isinstance(error, FMPHTTPError) and error.status_code == 401:
                blocked = True

    snapshot = calculate_rotation(history, sessions, source="FMP Stable", shortened_sessions=shortened)
    for symbol, record in zip(_SYMBOLS, (snapshot["benchmark"], *snapshot["sectors"])):
        if symbol in reports:
            reports[symbol]["matched_sessions"] = 0
            continue
        missing = set(record["missing_price_sessions"]) | set(record["missing_volume_sessions"])
        reports[symbol] = {
            "status": "ok" if not missing else "incomplete",
            "matched_sessions": len(sessions) - len(missing),
        }

    complete = (
        all(row["status"] == "ok" for row in reports.values())
        and snapshot["coverage"]["ranking_ready"]
        and len(snapshot["coverage"]["volume_ready_sector_ids"]) == len(SECTORS)
    )
    report = {
        "mode": "check_access" if check_access else "generate",
        "as_of_session": sessions[-1],
        "status": "ok" if complete else "incomplete",
        "symbols": {symbol: reports[symbol] for symbol in _SYMBOLS},
        "snapshot_written": False,
    }
    return report, snapshot


def main(argv=None, *, now=None):
    """Zwróć kod 0 dla kompletu, 1 dla błędu lub niekompletnych danych."""
    parser = _ArgumentParser(prog="generate_sector_rotation.py", description=__doc__)
    parser.add_argument("--calendar", type=Path, required=True, help="Niezależny kalendarz sesji w JSON.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-access", action="store_true", help="Sprawdź do 12 symboli bez zapisywania.")
    mode.add_argument("--output", type=Path, help="Prywatna ścieżka do sector_rotation.json.")
    args = parser.parse_args(argv)
    try:
        output = None if args.check_access else _private_output(args.output)
        sessions, shortened = _closed_sessions(args.calendar, now if now is not None else datetime.now(_MARKET_ZONE))
        report, snapshot = _report_run(sessions, shortened, check_access=args.check_access)
    except _GeneratorError as error:
        report = {"status": "input_error", "message": str(error)}
    except FMPError as error:
        report = _error_report(error)
    else:
        if output is not None and report["status"] == "ok":
            try:
                _write_snapshot(output, snapshot)
            except (OSError, ValueError):
                report["status"] = "write_error"
            else:
                report["snapshot_written"] = True

    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
