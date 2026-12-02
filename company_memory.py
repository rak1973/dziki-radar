"""Trwała pamięć przedsiębiorstwa. Odczyt i zapis nie używają sieci."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit


SCHEMA_VERSION = 1
APPLICATION_ID = 0x44524144
KINDS = ('acquisition', 'divestiture', 'structure_change', 'segment_change',
         'revenue_impact', 'organic_methodology', 'scope_comparability')
STATUSES = {
    'fact': ('verified',),
    'candidate': ('pending', 'rejected'),
    'interpretation': ('pending', 'reviewed', 'rejected'),
    'unknown': ('unknown',),
}

SCHEMA = (
    """CREATE TABLE entry (
        id TEXT PRIMARY KEY, cik INTEGER NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
        knowledge_date TEXT NOT NULL, payload TEXT NOT NULL, recorded_at TEXT NOT NULL,
        supersedes TEXT REFERENCES entry(id) UNIQUE
    )""",
    "CREATE INDEX entry_timeline ON entry (cik, knowledge_date, kind, id)",
    "CREATE TABLE source (id TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    """CREATE TABLE citation (
        entry_id TEXT NOT NULL REFERENCES entry(id),
        source_id TEXT NOT NULL REFERENCES source(id),
        PRIMARY KEY (entry_id, source_id)
    )""",
)


class CompanyMemoryError(ValueError):
    """Przewidywalny błąd danych lub formatu pamięci."""


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _identity(value):
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def validate_cik(value):
    if type(value) is not int or not 1 <= value < 10**10:
        raise CompanyMemoryError('Wymagany prawidłowy identyfikator SEC CIK.')
    return value


def _day(value):
    if not isinstance(value, str):
        raise CompanyMemoryError('Wymagana data RRRR-MM-DD.')
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise CompanyMemoryError('Wymagana data RRRR-MM-DD.') from None
    if result.isoformat() != value:
        raise CompanyMemoryError('Wymagana data RRRR-MM-DD.')
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise CompanyMemoryError('Wymagane pole tekstowe.')
    return value.strip()


def _mapping(value):
    if not isinstance(value, dict):
        raise CompanyMemoryError('Wymagany obiekt JSON.')
    return value


def _window(value):
    value = _mapping(value)
    start, end = _day(value.get('start')), _day(value.get('end'))
    if end < start:
        raise CompanyMemoryError('Koniec okresu poprzedza początek.')
    return {'start': start, 'end': end}


def _details(kind, data, assertion):
    data = _mapping(data)
    if kind in ('acquisition', 'divestiture'):
        transaction = {'counterparty_or_business': _text(data.get('counterparty_or_business'))}
        keys = ('announced_on', 'closed_on', 'consolidation_on', 'deconsolidation_on')
        milestones = {key: _day(data[key]) if data.get(key) is not None else None for key in keys}
        announced, closed = (milestones[key] for key in keys[:2])
        # Skuteczność księgowa może różnić się od daty prawnej finalizacji.
        if announced and closed and closed < announced:
            raise CompanyMemoryError('Finalizacja poprzedza datę ogłoszenia transakcji.')
        return {**transaction, **milestones}
    if kind in ('structure_change', 'segment_change', 'organic_methodology'):
        result = {key: _text(data[key]) if data.get(key) is not None else None
                  for key in ('previous', 'new')}
        effective = data.get('effective_from')
        end = data.get('effective_until')
        if assertion == 'fact' and result['new'] is None:
            raise CompanyMemoryError('Potwierdzona zmiana wymaga opisu nowego stanu.')
        result.update(effective_from=_day(effective) if effective is not None else None,
                      effective_until=_day(end) if end is not None else None)
        if effective and end and end < effective:
            raise CompanyMemoryError('Nieprawidłowy okres obowiązywania zmiany.')
        return result
    if kind == 'scope_comparability':
        current, previous = (_window(data.get(key)) for key in ('current', 'previous'))
        assessment = data.get('assessment')
        if (previous['end'] >= current['end']
                or assessment not in ('comparable', 'not_comparable', 'unknown')
                or (assertion == 'unknown' and assessment != 'unknown')
                or (assertion == 'fact' and assessment == 'unknown')):
            raise CompanyMemoryError('Nieprawidłowe okresy lub status porównywalności.')
        return {'current': current, 'previous': previous, 'assessment': assessment}

    value = data.get('value')
    if value is not None and (not isinstance(value, str)
                              or not re.fullmatch(r'[+-]?\d+(?:\.\d+)?', value)):
        raise CompanyMemoryError('Wpływ liczbowy podaj jako zapis dziesiętny lub null.')
    unit = data.get('unit')
    if (value is None and (unit is not None or assertion == 'fact')
            or value is not None and (assertion == 'unknown' or not isinstance(unit, str)
                                      or not re.fullmatch(r'(?:[A-Z]{3}|percent|pp)', unit))):
        raise CompanyMemoryError('Wpływ liczbowy wymaga jednostki i ustalonego statusu.')
    return {'transaction_subject': _text(data.get('transaction_subject')),
            'period': _window(data.get('period')), 'value': str(Decimal(value)) if value is not None else None,
            'unit': unit}


def _source(data, knowledge):
    data = _mapping(data)
    url = _text(data.get('url'))
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or any(ord(char) <= 32 for char in url) or parsed.query or parsed.fragment):
        raise CompanyMemoryError('Źródło wymaga adresu publicznego dokumentu HTTPS bez parametrów.')
    published = _day(data.get('published_on'))
    if published > knowledge:
        raise CompanyMemoryError('Źródło opublikowano po dacie dostępności wpisu.')
    result = {'url': url, 'published_on': published, 'quote': _text(data.get('quote'))}
    for key in ('locator', 'document_id'):
        if data.get(key) is not None:
            result[key] = _text(data[key])
    return result


def _normalize(data):
    data = _mapping(data)
    kind, assertion, status = (data.get(key) for key in ('kind', 'assertion', 'status'))
    if kind not in KINDS or assertion not in tuple(STATUSES) or status not in STATUSES[assertion]:
        raise CompanyMemoryError('Nieprawidłowa kategoria, typ twierdzenia lub status weryfikacji.')
    knowledge = _day(data.get('knowledge_date'))
    details = _details(kind, data.get('details'), assertion)
    citations = data.get('sources', [])
    if not isinstance(citations, list) or (assertion in ('fact', 'candidate') and not citations):
        raise CompanyMemoryError('Fakty i kandydatury wymagają co najmniej jednego źródła.')
    sources = {}
    for item in citations:
        source = _source(item, knowledge)
        sources[_identity(source)] = source
    payload = {
        'kind': kind, 'subject': _text(data.get('subject')), 'assertion': assertion,
        'status': status, 'knowledge_date': knowledge, 'summary': _text(data.get('summary')),
        'details': details,
    }
    validation = data.get('review')
    if status in ('verified', 'reviewed', 'rejected'):
        validation = _mapping(validation)
        reviewed = _day(validation.get('on'))
        if reviewed > knowledge or any(source['published_on'] > reviewed for source in sources.values()):
            raise CompanyMemoryError('Data weryfikacji musi uwzględniać dostępność źródeł.')
        payload['review'] = {'on': reviewed, 'by': _text(validation.get('by')),
                             'reason': _text(validation.get('reason'))}
    elif validation is not None:
        raise CompanyMemoryError('Ten status nie zawiera decyzji weryfikującego.')
    supersedes = data.get('supersedes')
    if supersedes is not None and (not isinstance(supersedes, str) or not re.fullmatch('[a-f0-9]{64}', supersedes)):
        raise CompanyMemoryError('Nieprawidłowy identyfikator zastępowanego wpisu.')
    return {**payload, 'supersedes': supersedes}, sources


class CompanyMemory:
    """Wersjonowane wpisy po SEC CIK. Różne twierdzenia współistnieją do jawnej rewizji."""

    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _connection(self, write):
        if any(self.path.with_name(self.path.name + suffix).is_symlink()
               for suffix in ('', '-journal', '-wal', '-shm')):
            raise CompanyMemoryError('Pliki pamięci SQLite nie mogą być dowiązaniami symbolicznymi.')
        location = self.path.resolve().as_uri() + '?mode=' + ('rwc' if write else 'ro')
        with closing(sqlite3.connect(location, uri=True)) as connection, connection:
            connection.execute('PRAGMA foreign_keys = ON')
            connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            application = connection.execute('PRAGMA application_id').fetchone()[0]
            if write and (application, version) == (0, 0) and not connection.execute(
                'SELECT 1 FROM sqlite_schema LIMIT 1'
            ).fetchone():
                for statement in SCHEMA:
                    connection.execute(statement)
                connection.execute(f'PRAGMA application_id = {APPLICATION_ID}')
                connection.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif (application, version) != (APPLICATION_ID, SCHEMA_VERSION):
                raise CompanyMemoryError('Nieobsługiwany format bazy pamięci przedsiębiorstwa.')
            yield connection

    def append(self, cik, entries):
        """Atomowo zapisz pakiet. Powtórny import identycznego wpisu zwraca to samo ID."""
        validate_cik(cik)
        if not isinstance(entries, list) or not entries:
            raise CompanyMemoryError('Pakiet pamięci wymaga niepustej listy wpisów.')
        normalized = [_normalize(entry) for entry in entries]
        recorded = datetime.now(timezone.utc).isoformat()
        ids = []
        with self._connection(write=True) as db:
            for payload, sources in normalized:
                entry_id = _identity([cik, payload, sorted(sources)])
                ids.append(entry_id)
                if db.execute('SELECT 1 FROM entry WHERE id = ?', (entry_id,)).fetchone():
                    continue
                parent = payload['supersedes']
                if parent is not None:
                    self._check_revision(db, cik, parent, payload)
                db.execute(
                    'INSERT INTO entry VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (entry_id, cik, payload['kind'], payload['subject'], payload['knowledge_date'],
                     _canonical(payload), recorded, parent),
                )
                for key, source in sources.items():
                    db.execute('INSERT OR IGNORE INTO source VALUES (?, ?)', (key, _canonical(source)))
                    db.execute('INSERT INTO citation VALUES (?, ?)', (entry_id, key))
        return ids

    @staticmethod
    def _check_revision(db, cik, parent, payload):
        row = db.execute('SELECT cik, payload FROM entry WHERE id = ?', (parent,)).fetchone()
        if row is None or row[0] != cik:
            raise CompanyMemoryError('Rewizja wskazuje nieznany wpis emitenta.')
        original = json.loads(row[1])
        if (any(original[key] != payload[key] for key in ('kind', 'subject'))
                or payload['knowledge_date'] < original['knowledge_date']
                or db.execute('SELECT 1 FROM entry WHERE supersedes = ?', (parent,)).fetchone()):
            raise CompanyMemoryError('Rewizja nie odpowiada historii tematu lub wpis już zastąpiono.')
        if original['status'] in ('verified', 'reviewed') and 'review' not in payload:
            raise CompanyMemoryError('Zmiana wcześniej zweryfikowanego wpisu wymaga decyzji człowieka.')

    def snapshot(self, cik, *, known_on=None, kind=None, history=False):
        """Zwróć dane do odczytu przez dowolne kryterium, także wpisy niezweryfikowane."""
        validate_cik(cik)
        cutoff = _day(known_on) if known_on is not None else date.today().isoformat()
        if kind is not None and kind not in KINDS:
            raise CompanyMemoryError('Nieznana kategoria pamięci.')
        result = {'schema_version': SCHEMA_VERSION, 'cik': cik, 'known_on': cutoff, 'entries': []}
        if not self.path.exists() and not self.path.is_symlink():
            return result
        with self._connection(write=False) as db:
            rows = db.execute("""
                SELECT e.id, e.payload, e.recorded_at, s.id, s.payload
                FROM entry e LEFT JOIN citation c ON c.entry_id = e.id
                LEFT JOIN source s ON s.id = c.source_id
                WHERE e.cik = ? AND e.knowledge_date <= ? AND (? IS NULL OR e.kind = ?)
                  AND (? OR NOT EXISTS (
                      SELECT 1 FROM entry r WHERE r.supersedes = e.id AND r.knowledge_date <= ?
                  ))
                ORDER BY e.knowledge_date, e.id, s.id
            """, (cik, cutoff, kind, kind, history, cutoff))
            entries = {}
            for entry_id, payload, recorded, source_id, source in rows:
                if entry_id not in entries:
                    entries[entry_id] = {'id': entry_id, 'recorded_at': recorded, **json.loads(payload), 'sources': []}
                if source_id is not None:
                    entries[entry_id]['sources'].append({'id': source_id, **json.loads(source)})
            result['entries'] = list(entries.values())
        return result
