"""Lokalny launcher Dzikiego Radaru dla Windows."""

import argparse
import contextlib
import ctypes
import getpass
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import warnings
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from generate_sector_rotation import main as generate
from nyse_calendar import CalendarError, MARKET, load_calendar


APP = Path(__file__).resolve().parent
ASSETS = {
    'index.html', 'sector-rotation.html', 'sector-rotation.css', 'sector-rotation.js',
    'rotation-model.js', 'radar_data.json', 'analizy.json',
    'odkrywca.html', 'odkrywca.css', 'odkrywca.js',
}
MIME = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
        '.js': 'text/javascript; charset=utf-8', '.json': 'application/json'}
SNAPSHOT = 'sector_rotation.json'
MAX_SNAPSHOT = 1024 * 1024
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class LocalError(RuntimeError):
    """Komunikat przeznaczony dla użytkownika."""


def _dpapi(data, *, decrypt=False):
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(buffer), buffer)
    target = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    description = ctypes.POINTER(wintypes.LPWSTR) if decrypt else wintypes.LPCWSTR
    function.argtypes = [ctypes.POINTER(Blob), description, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    # UI_FORBIDDEN. Brak LOCAL_MACHINE oznacza zakres bieżącego użytkownika.
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise LocalError("Windows nie może przetworzyć klucza DPAPI dla tego konta.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        if decrypt:
            ctypes.memset(target.data, 0, target.size)
        kernel.LocalFree(target.data)


def _save_key(path, key):
    ciphertext = _dpapi(key.encode('utf-8'))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(ciphertext)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_key(path):
    if path.exists():
        with path.open('rb') as handle:
            encrypted = handle.read(65537)
        if not 0 < len(encrypted) <= 65536:
            raise LocalError("Zapis klucza DPAPI jest nieprawidłowy.")
        key = _dpapi(encrypted, decrypt=True).decode('utf-8').strip()
        if not key:
            raise LocalError("Zapis klucza DPAPI jest pusty.")
        return key, True
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            key = getpass.getpass("Wpisz klucz FMP Starter (ukryty): ").strip()
        except getpass.GetPassWarning:
            raise LocalError("Bezpieczne pole klucza jest niedostępne.") from None
    if not key:
        raise LocalError("Brak klucza FMP.")
    return key, False


@contextlib.contextmanager
def _update_lock(path):
    # Blokada systemowa znika po zamknięciu procesu, także po awarii.
    with path.open('a+b') as handle:
        handle.seek(0)
        if not handle.read(1):
            handle.write(b'\0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            acquire()
        except OSError:
            raise LocalError("Radar jest już aktualizowany. Poczekaj na zakończenie.") from None
        yield


def _update(data, key_path):
    with _update_lock(data / 'update.lock'):
        print("Sprawdzam aktualny kalendarz NYSE…", flush=True)
        now = datetime.now(MARKET)
        calendar = load_calendar(now)
        key, stored = _read_key(key_path)
        with tempfile.TemporaryDirectory(dir=data, prefix='kalendarz-') as scratch:
            calendar_path = Path(scratch) / 'calendar.json'
            calendar_path.write_text(json.dumps(calendar), encoding='utf-8')
            os.environ['FMP_API_KEY'] = key
            try:
                status = generate(['--calendar', str(calendar_path), '--output', str(data / SNAPSHOT)], now=now)
            finally:
                os.environ.pop('FMP_API_KEY', None)
        if status != 0:
            raise LocalError("Aktualizacja nie zapisała pełnej migawki. Poprzednie dane są dostępne przez skrót Dziki Radar.")
        if not stored and _consent_to_save():
            try:
                _save_key(key_path, key)
            except (LocalError, OSError):
                print("Migawka została zapisana, ale nie udało się zapisać klucza DPAPI.")


def _consent_to_save():
    try:
        return input("Zapisać klucz dla tego konta Windows przez DPAPI? [t/N] ").strip().lower() == 't'
    except EOFError:
        return False


class _Viewer(HTTPServer):
    def __init__(self, data, app=APP):
        super().__init__(('127.0.0.1', 0), _Handler)
        self.data = data
        self.app = app
        self.token = secrets.token_urlsafe(32)
        self.authority = f'127.0.0.1:{self.server_port}'
        self.origin = 'http://' + self.authority
        self.timeout = 1
        self.last_activity = time.monotonic()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address

    def handle_error(self, request, client_address):
        # Bez zapisywania nagłówków, danych ani tracebacka do logów.
        pass


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.headers.get_all('Host') != [self.server.authority]:
            self._reply(403)
            return
        if self.path == '/private-snapshot':
            self._snapshot()
            return
        if self.path == '/odkrywca/classifications':
            if self.headers.get_all('X-Dziki-Request') != ['Odkrywca']:
                self._reply(403)
                return
            from odkrywca_online import saved_classifications

            try:
                labels = saved_classifications()
            except (OSError, ValueError, TypeError, KeyError):
                self._reply(404)
                return
            self._reply(200, json.dumps(labels, ensure_ascii=False).encode('utf-8'), 'application/json')
            return
        name = self.path.removeprefix('/')
        if name not in ASSETS or not self.path.startswith('/'):
            self._reply(404)
            return
        try:
            body = (self.server.app / name).read_bytes()
        except OSError:
            self._reply(404)
            return
        self._reply(200, body, MIME[Path(name).suffix],
                    content_security=CSP if name in ('sector-rotation.html', 'odkrywca.html') else None)

    def do_POST(self):
        if (self.headers.get_all('Host') != [self.server.authority]
                or self.headers.get_all('Origin') != [self.server.origin]):
            self._reply(403)
            return
        if self.path != '/odkrywca/online':
            self._reply(404)
            return
        if self.headers.get_all('Content-Type') != ['application/json']:
            self._reply(415)
            return
        lengths = self.headers.get_all('Content-Length', [])
        if (len(lengths) != 1 or len(lengths[0]) > 4 or not lengths[0].isascii()
                or not lengths[0].isdecimal() or not 1 <= int(lengths[0]) <= 2048):
            self._reply(400)
            return
        from odkrywca_online import run_online
        from paumotu_universe import UniverseError

        try:
            options = json.loads(self.rfile.read(int(lengths[0])))
        except (ValueError, OSError):
            self._reply(400)
            return
        try:
            result = run_online(options)
            status = 200
        except UniverseError as error:
            result, status = {'error': str(error)}, 422
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            result, status = {'error': 'Nie udało się odświeżyć danych. Sprawdź dane lokalne i dostęp do źródeł.'}, 500
        self._reply(status, json.dumps(result, ensure_ascii=False).encode('utf-8'), 'application/json')

    def _snapshot(self):
        origin = self.headers.get('Origin')
        token = self.headers.get('X-Dziki-Token', '')
        if (
            origin not in (None, self.server.origin)
            or not self.server.token
            or not token.isascii()
            or not hmac.compare_digest(token, self.server.token)
        ):
            self._reply(403)
            return
        self.server.token = None
        try:
            with (self.server.data / SNAPSHOT).open('rb') as handle:
                body = handle.read(MAX_SNAPSHOT + 1)
        except FileNotFoundError:
            self._reply(404)
            return
        except OSError:
            self._reply(500)
            return
        if len(body) > MAX_SNAPSHOT:
            self._reply(413)
            return
        self._reply(200, body, 'application/json')

    def _reply(self, status, body=b'', mime='text/plain', *, content_security=None):
        self.server.last_activity = time.monotonic()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        if content_security:
            self.send_header('Content-Security-Policy', content_security)
        self.end_headers()
        if body:
            self.wfile.write(body)


def _open_view(data, *, discovery=False):
    with _Viewer(data) as server:
        url = f'{server.origin}/sector-rotation.html#local={server.token}'
        if discovery:
            url = f'{server.origin}/odkrywca.html'
        if not webbrowser.open(url):
            raise LocalError("Nie udało się otworzyć domyślnej przeglądarki.")
        if discovery:
            print('Odkrywca dziala. Zostaw to okno otwarte. Aby zakonczyc, nacisnij Ctrl+C.')
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            return
        while time.monotonic() - server.last_activity < 120:
            server.handle_request()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['view', 'discovery', 'update', 'forget-key'])
    action = parser.parse_args(argv).action
    if os.name != 'nt':
        print("Launcher jest przeznaczony dla Windows.", file=sys.stderr)
        return 1
    root = Path(os.environ['LOCALAPPDATA']) / 'DzikiRadar'
    data, key_path = root / 'dane', root / 'fmp-key.dpapi'
    try:
        if not data.is_dir():
            raise LocalError("Brak katalogu danych. Uruchom instalator Dzikiego Radaru.")
        if action == 'forget-key':
            with _update_lock(data / 'update.lock'):
                key_path.unlink(missing_ok=True)
            print("Usunięto zapis klucza z tego laptopa.")
            return 0
        if action == 'update':
            _update(data, key_path)
            pythonw = Path(sys.executable).with_name('pythonw.exe')
            subprocess.Popen([str(pythonw), '-B', str(Path(__file__).resolve()), 'view'])
            print("Migawka została zapisana. Otwieram mapę.")
        else:
            _open_view(data, discovery=action == 'discovery')
    except (LocalError, CalendarError, OSError, UnicodeError, EOFError) as error:
        message = str(error) if isinstance(error, (LocalError, CalendarError)) else "Nie można zakończyć operacji lokalnej."
        if action == 'view':
            ctypes.windll.user32.MessageBoxW(None, message, 'Dziki Radar', 0x10)
        else:
            print(message, file=sys.stderr)
            try:
                input("Naciśnij Enter, aby zamknąć okno.")
            except EOFError:
                pass
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
