"""Atomowa księga kosztów i cache odpowiedzi OpenAI w lokalnym SQLite."""

import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from math import ceil
from pathlib import Path


MONTHLY_BUDGET = 10_000_000
WARNING = 8_000_000
STOP = 9_600_000
APPLICATION_ID = 0x44414931
SCHEMA_VERSION = 1
RATE_FIELDS = ('input', 'cached_input', 'output', 'write_30m', 'write_12h')


class LedgerError(ValueError):
    """Błąd z komunikatem przeznaczonym dla użytkownika."""


def _decimal(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,8})?', value):
        raise LedgerError('Kwota musi być nieujemną liczbą dziesiętną zapisaną jako tekst.')
    return Fraction(Decimal(value))


def usd_micros(value):
    return ceil(_decimal(value) * 1_000_000)


def valid_month(month):
    if not isinstance(month, str) or not re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])', month):
        raise LedgerError('Miesiąc rozliczenia musi mieć format RRRR-MM.')
    return month


def _integer(value):
    return type(value) is int and 0 <= value <= 10**8


@dataclass(frozen=True)
class Pricing:
    """Stawki USD za milion tokenów. Iloczyn stawki i tokenów daje mikro-USD."""

    version: str
    rates: dict

    def __post_init__(self):
        if (not isinstance(self.version, str) or not self.version.strip() or len(self.version) > 80
                or not isinstance(self.rates, dict) or set(self.rates) != set(RATE_FIELDS)):
            raise LedgerError('Wymagana wersja i komplet stawek cennika.')
        for value in self.rates.values():
            _decimal(value)

    def estimate(self, input_tokens, max_output):
        maximum = max(_decimal(self.rates[key]) for key in RATE_FIELDS if key != 'output')
        return ceil(input_tokens * maximum + max_output * _decimal(self.rates['output']))

    def cost(self, usage):
        if not isinstance(usage, dict):
            raise LedgerError('Brak wiarygodnego rozbicia zużycia tokenów.')
        try:
            input_tokens, output_tokens = usage['input_tokens'], usage['output_tokens']
            details = usage.get('input_tokens_details') or {}
            cached = details.get('cached_tokens', 0)
            written = details.get('cache_write_tokens', 0)
            writes = details.get('cache_write_tokens_details') or {}
            short, long = writes.get('ttl_30m_tokens', 0), writes.get('ttl_12h_tokens', 0)
        except (KeyError, AttributeError):
            raise LedgerError('Brak wiarygodnego rozbicia zużycia tokenów.') from None
        if (not all(_integer(n) for n in (input_tokens, output_tokens, cached, written, short, long))
                or short + long != written or cached + written > input_tokens):
            raise LedgerError('Niespójne rozbicie zużycia tokenów.')
        counts = (input_tokens - cached - written, cached, output_tokens, short, long)
        return ceil(sum(n * _decimal(self.rates[key]) for n, key in zip(counts, RATE_FIELDS)))


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


class CostLedger:
    def __init__(self, path, *, clock=lambda: datetime.now(timezone.utc)):
        self.path = Path(path)
        self.clock = clock

    @contextmanager
    def _db(self, write=False):
        if any(self.path.with_name(self.path.name + suffix).is_symlink()
               for suffix in ('', '-journal', '-wal', '-shm')):
            raise LedgerError('Pliki księgi kosztów nie mogą być dowiązaniami symbolicznymi.')
        uri = self.path.resolve().as_uri() + '?mode=' + ('rwc' if write else 'ro')
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            owner = db.execute('PRAGMA application_id').fetchone()[0]
            if write and (owner, version) == (0, 0) and not db.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchone():
                db.execute("""CREATE TABLE request (
                    id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, month TEXT NOT NULL,
                    created_at TEXT NOT NULL, model TEXT NOT NULL, pricing TEXT NOT NULL,
                    estimate INTEGER NOT NULL, actual INTEGER, state TEXT NOT NULL,
                    usage TEXT, provider_id TEXT, outcome TEXT, settled_at TEXT, billing_reference TEXT
                )""")
                db.execute('CREATE INDEX request_month ON request(month, state)')
                db.execute('CREATE INDEX request_cache ON request(cache_key, state)')
                db.execute('CREATE TABLE cache (key TEXT PRIMARY KEY, analysis TEXT NOT NULL)')
                db.execute(f'PRAGMA application_id = {APPLICATION_ID}')
                db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif (owner, version) != (APPLICATION_ID, SCHEMA_VERSION):
                raise LedgerError('Nieobsługiwany format księgi kosztów AI.')
            yield db

    @staticmethod
    def _cached(db, key):
        row = db.execute('SELECT analysis FROM cache WHERE key = ?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def lookup(self, key):
        if not self.path.exists() and not self.path.is_symlink():
            return None
        with self._db() as db:
            return self._cached(db, key)

    @staticmethod
    def _budget(db, month):
        # Nierozliczone operacje pozostają obciążeniem także po zmianie miesiąca.
        settled, reserved = db.execute("""
            SELECT COALESCE(SUM(CASE WHEN state = 'settled' AND month = ? THEN actual END), 0),
                   COALESCE(SUM(CASE WHEN state != 'settled' THEN estimate END), 0)
            FROM request
        """, (month,)).fetchone()
        return {'month': month, 'settled': settled, 'reserved': reserved}

    def status(self):
        month = self.clock().astimezone(timezone.utc).strftime('%Y-%m')
        if not self.path.exists() and not self.path.is_symlink():
            return {'month': month, 'settled': 0, 'reserved': 0, 'unresolved': []}
        with self._db() as db:
            return {**self._budget(db, month), 'unresolved': [
                {'id': request_id, 'month': assigned, 'state': state, 'estimate': estimate,
                 'provider_id': provider_id, 'outcome': outcome}
                for request_id, assigned, state, estimate, provider_id, outcome in db.execute(
                    "SELECT id, month, state, estimate, provider_id, outcome FROM request "
                    "WHERE state != 'settled' ORDER BY created_at, id")
            ]}

    def reserve(self, key, model, pricing, estimate):
        if type(estimate) is not int or estimate < 0:
            raise LedgerError('Nieprawidłowa rezerwacja kosztu.')
        with self._db(write=True) as db:
            cached = self._cached(db, key)
            if cached is not None:
                return None, cached, False
            if db.execute("SELECT 1 FROM request WHERE cache_key = ? AND state != 'settled'", (key,)).fetchone():
                raise LedgerError('Ta analiza ma już nierozliczone wywołanie.')
            now = self.clock().astimezone(timezone.utc)
            budget = self._budget(db, now.strftime('%Y-%m'))
            projected = budget['settled'] + budget['reserved'] + estimate
            if projected >= STOP:
                raise LedgerError('Blokada budżetu AI przy 9,60 USD. Nie wysłano płatnego zapytania.')
            request_id = uuid.uuid4().hex
            db.execute("""INSERT INTO request(id, cache_key, month, created_at, model, pricing, estimate, state)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'reserved')""",
                       (request_id, key, budget['month'], now.isoformat(), model,
                        _json({'version': pricing.version, 'rates': pricing.rates}), estimate))
            return request_id, None, projected >= WARNING

    def uncertain(self, request_id, outcome, provider_id=None, usage=None):
        with self._db(write=True) as db:
            row = db.execute("UPDATE request SET state = 'uncertain', outcome = ?, provider_id = ?, usage = ? "
                             "WHERE id = ? AND state = 'reserved'",
                             (outcome, provider_id, _json(usage), request_id))
            if row.rowcount != 1:
                raise LedgerError('Rezerwacja nie jest aktywna.')

    def settle(self, request_id, cost, outcome, *, provider_id=None, usage=None,
               analysis=None, month=None, reference=None):
        if type(cost) is not int or not 0 <= cost <= 10**15:
            raise LedgerError('Nieprawidłowy koszt rozliczenia.')
        if month is not None:
            valid_month(month)
        with self._db(write=True) as db:
            row = db.execute('SELECT cache_key, month, state FROM request WHERE id = ?', (request_id,)).fetchone()
            if row is None or row[2] == 'settled':
                raise LedgerError('Nie znaleziono nierozliczonej rezerwacji.')
            if reference is not None and row[2] == 'reserved':
                # Po awarii operator musi potwierdzić, że proces już nie działa.
                if not reference.strip():
                    raise LedgerError('Wymagany opis rozliczenia.')
            elif row[2] == 'uncertain' and reference is None:
                raise LedgerError('Niepewne rozliczenie wymaga potwierdzenia operatora.')
            db.execute("""UPDATE request SET actual = ?, month = ?, state = 'settled',
                       usage = COALESCE(?, usage), provider_id = COALESCE(?, provider_id),
                       outcome = ?, settled_at = ?, billing_reference = ? WHERE id = ?""",
                       (cost, month or row[1], _json(usage) if usage is not None else None, provider_id,
                        outcome, self.clock().astimezone(timezone.utc).isoformat(), reference, request_id))
            if analysis is not None:
                db.execute('INSERT INTO cache(key, analysis) VALUES (?, ?)', (row[0], _json(analysis)))
