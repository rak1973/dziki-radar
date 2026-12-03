"""Lokalne pozyskiwanie i jawne zatwierdzanie dowodów wzrostu organicznego."""

import codecs
import hashlib
import http.client
import json
import os
import re
import time
from document_context import cell_geometry, table_header
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from dziki_analityk import AnalysisError, EVIDENCE, IDENTITY, _date, _v1, analyze, select_listing
from fmp_client import FMPClient, FMPError, FMPHTTPError
from generate_sector_rotation import _ArgumentParser
from organic_growth import ADJUSTMENTS, VERSION
from organic_source_ranking import TERMS, candidate_fragments, rank_documents
from paumotu_integration import WORKING
from paumotu_probe import _stored_key
from paumotu_recovery import _read_optional
from paumotu_universe import Budget, EXCHANGES, UniverseError, _private_path, _save_json, _symbol
from paumotu_verify import _live_allowed
from radar_local import LocalError, _update_lock


SEC_MAP = 'https://www.sec.gov/files/company_tickers_exchange.json'
SEC_DATA = 'https://data.sec.gov/submissions/'
ARCHIVE = 'https://www.sec.gov/Archives/edgar/data/'
IR_CONFIG = 'dziki_analityk_ir.json'
REVIEW = 'dziki_analityk_organic_review.json'
LIMIT = 30
MAX_BODY = 12 * 1024 * 1024
PERIODIC = {'10-Q', '10-K', '20-F', '40-F'}
CURRENT = {'8-K', '6-K'}



def _identity(listing):
    return {key: listing[key] for key in IDENTITY}


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _normalize(text):
    return ' '.join(text.split())


def _url(value):
    if (not isinstance(value, str) or not value.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in value) or '\\' in value):
        raise AnalysisError('Wymagany kanoniczny adres HTTPS dokumentu.')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.netloc != parsed.hostname
            or parsed.query or parsed.fragment or not parsed.path.startswith('/')
            or not re.fullmatch(r'[a-z0-9][a-z0-9.-]*\.[a-z]{2,}', parsed.hostname)):
        raise AnalysisError('Wymagany kanoniczny adres HTTPS dokumentu bez parametrów.')
    return parsed


class DocumentHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.rows = []
        self.row = None
        self.hidden = None
        self.heading = None
        self.structure = {}
        self.table_headings = []
        self.table_row = 0
        self.table_number = 0
        self.table_has_data = False
        self.table_level = 0
        self.cells = None
        self.cell = None
        self.row_start = None
        self.bold = None

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'ix:hidden'):
            self.hidden = tag
        if self.hidden:
            return
        if re.fullmatch(r'h[1-6]', tag):
            self.parts.append('\n')
            self.heading = (tag, len(self.parts))
        if tag in ('b', 'strong') and self.table_level == 0 and self.heading is None and self.bold is None:
            self.bold = (tag, len(self.parts), self.getpos())
        if tag == 'table':
            self.table_level += 1
            self.table_headings = []
            self.table_row = 0
            self.table_has_data = False
            self.table_number += 1
        if tag == 'tr':
            self.row = ([], [])
            self.cells = []
            self.parts.append('\n')
            self.row_start = len(self.parts)
            self.table_row += 1
            self.row_position = self.getpos()
        if tag in ('td', 'th') and self.cells is not None:
            self.cell = (tag, dict(attrs), len(self.parts))
        if tag == 'a' and self.row is not None:
            href = dict(attrs).get('href')
            if href:
                self.row[1].append(href)
        if tag in ('td', 'th'):
            self.parts.append(' ')
        elif tag in ('tr', 'p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        if self.hidden:
            return
        if self.heading and tag == self.heading[0]:
            start = self.heading[1]
            self.structure[start] = (len(self.parts), {'heading': int(tag[1])})
            self.heading = None
            self.parts.append('\n')
        if self.bold and tag == self.bold[0]:
            _, start, position = self.bold
            text = _normalize(''.join(self.parts[start:]))
            if text and len(text) <= 140 and not re.search(r'[%!?]', text) and re.search(
                r'\b(?:results|outlook|guidance|quarter|months|year|segment|markets)\b', text, re.I
            ):
                self.structure[start] = (len(self.parts), {'bold_heading': True, 'html_position': position})
            self.bold = None
        if self.cell and tag == self.cell[0]:
            _, attrs, start = self.cell
            self.cells.append((_normalize(''.join(self.parts[start:])), attrs))
            self.cell = None
        if tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            if self.table_level == 1 and self.cells:
                cells = cell_geometry(self.cells)
                info = {'table': self.table_number, 'row': self.table_row, 'html_position': self.row_position}
                if cells and table_header(cells):
                    if self.table_has_data or self.table_headings and len(self.table_headings[-1][0]) != len(cells):
                        self.table_headings = []
                    self.table_headings.append((cells, self.table_row))
                    self.table_has_data = False
                    info['table_header'] = True
                elif (self.table_headings and cells and len(cells) == len(self.table_headings[-1][0])
                      and all(attrs.get('colspan', '1') == '1' for _, attrs in self.cells)):
                    info.update(label=cells[0], columns=[
                        (' '.join(dict.fromkeys(headers[column] for headers, _ in self.table_headings if headers[column])),
                         cells[column]) for column in range(1, len(cells))
                    ], column_basis=[
                        [{'text': headers[column], 'table': self.table_number, 'row': row, 'column': column + 1}
                         for headers, row in self.table_headings if headers[column]]
                        for column in range(1, len(cells))
                    ])
                    self.table_has_data = True
                else:
                    self.table_headings = []
                    info['unmapped_table'] = True
                self.structure[self.row_start] = (len(self.parts), info)
            self.row = self.cells = self.cell = None
        if tag == 'table':
            self.table_level = max(0, self.table_level - 1)
            self.table_headings = []
        if tag in ('td', 'th'):
            self.parts.append(' ')
        elif tag in ('tr', 'p', 'div', 'li', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.row is not None:
                self.row[0].append(data)

    @property
    def passages(self):
        headings = {}
        offset = 0
        block = 0

        def paragraph(text, **info):
            nonlocal block
            block += 1
            return {'text': text, 'headings': [entry['text'] for entry in headings.values()],
                    'heading_basis': list(headings.values()),
                    'locator': {'block': block, **{key: info[key] for key in ('table', 'row', 'html_position')
                                                   if key in info}}, **info}

        for start, (end, info) in sorted(self.structure.items()):
            if start < offset:
                continue
            before = ''.join(self.parts[offset:start])
            text = _normalize(''.join(self.parts[start:end]))
            after = ''.join(self.parts[end:end + 2])
            bold_line = ('bold_heading' in info and not before.rsplit('\n', 1)[-1].strip()
                         and (not after or not after.split('\n', 1)[0].strip()))
            if 'bold_heading' in info and not bold_line:
                continue
            for line in before.splitlines():
                if line.strip():
                    yield paragraph(line)
            if 'heading' in info or bold_line:
                block += 1
                level = info.get('heading', 7)
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = {'text': text, 'block': block}
                if 'html_position' in info:
                    headings[level]['html_position'] = info['html_position']
            elif text and not info.get('table_header'):
                yield paragraph(text, **info)
            offset = end
        for line in ''.join(self.parts[offset:]).splitlines():
            if line.strip():
                yield paragraph(line)

    @property
    def text(self):
        return _normalize(''.join(self.parts))


# Naprawa odwracalnych sekwencji UTF-8 zapisanych jako Windows-1252 w dawnym cache.
MOJIBAKE = re.compile(r'(?:[\u00c2-\u00df][^\x00-\x7f]|â[^\x00-\x7f]{2}|ð[^\x00-\x7f]{3})')


def _repair_mojibake(text):
    def repair(match):
        try:
            return match[0].encode('cp1252').decode('utf-8')
        except UnicodeError:
            return match[0]
    return MOJIBAKE.sub(repair, text)


def _decode_document(payload, content_type):
    for bom, encoding in ((codecs.BOM_UTF32_LE, 'utf-32'), (codecs.BOM_UTF32_BE, 'utf-32'),
                          (codecs.BOM_UTF8, 'utf-8-sig'), (codecs.BOM_UTF16_LE, 'utf-16'),
                          (codecs.BOM_UTF16_BE, 'utf-16')):
        if payload.startswith(bom):
            return payload.decode(encoding)
    header = re.search(r'charset\s*=\s*["\']?([\w.-]+)', content_type, re.I)
    meta = re.search(rb'<meta\b[^>]*?charset\s*=\s*["\']?([\w.-]+)', payload[:4096], re.I)
    charset = header[1] if header else meta[1].decode('ascii') if meta else None
    if charset:
        if charset.lower() in ('iso-8859-1', 'latin1', 'latin-1', 'us-ascii') and 'html' in content_type.lower():
            charset = 'cp1252'
        try:
            return payload.decode(charset)
        except (UnicodeError, LookupError):
            pass
    try:
        return payload.decode('utf-8')
    except UnicodeError:
        return payload.decode('cp1252', errors='replace')


def _parse_html(body):
    parser = DocumentHTML()
    parser.feed(_repair_mojibake(body))
    parser.close()
    return parser


def _get(url, agent):
    parsed = _url(url)
    with closing(http.client.HTTPSConnection(parsed.hostname, timeout=15)) as connection:
        connection.set_debuglevel(0)
        connection.request('GET', parsed.path, headers={'User-Agent': agent, 'Accept-Encoding': 'identity'})
        with connection.getresponse() as response:
            if response.status != 200:
                return response.status, None
            payload = response.read(MAX_BODY + 1)
            if len(payload) > MAX_BODY:
                return 413, None
            content_type = response.getheader('Content-Type', '')
            mime = content_type.split(';')[0].strip().lower()
            if mime not in ('application/json', 'text/html', 'text/plain', 'application/xhtml+xml'):
                return 415, None
            return 200, _decode_document(payload, content_type)


class Collection:
    def __init__(self, budget, agent, *, get=_get, now=None, progress=None):
        self.budget = budget
        self.agent = agent
        self.get = get
        self.progress = progress or (lambda message: None)
        self.now = now or datetime.now(timezone.utc)
        self.halted = set()
        self.statuses = []
        self.last_sec_attempt = None

    def _cached(self, path, days):
        cached = _read_optional(path)
        if cached is not None:
            try:
                date_saved = datetime.fromisoformat(cached['fetched_at'])
                age = self.now - date_saved
                if timedelta(0) <= age <= timedelta(days=days):
                    return cached['payload']
            except (KeyError, TypeError, ValueError):
                pass
        return None

    def fetch(self, url, *, days, provider):
        _url(url)
        path = _private_path(f'da-source-{_digest(url)}.json')
        cached = self._cached(path, days)
        if isinstance(cached, str):
            return cached
        if provider in self.halted or self.budget.attempts >= self.budget.limit:
            return None
        if provider == 'SEC' and self.last_sec_attempt is not None:
            time.sleep(max(0, .3 - (time.monotonic() - self.last_sec_attempt)))
        if provider == 'SEC':
            self.last_sec_attempt = time.monotonic()
        try:
            self.progress(f'Pobieranie {provider} • próba {self.budget.attempts + 1}/{self.budget.limit}')
            status, body = self.budget.call(self.get, url, self.agent if provider == 'SEC' else 'DzikiRadar/1.0')
        except (OSError, ValueError, http.client.HTTPException):
            status, body = 'transport_error', None
        if status in (401, 403, 429, 503):
            self.halted.add(provider)
        if body is None:
            self.statuses.append({'provider': provider, 'status': status})
            return None
        _save_json(path, {'fetched_at': self.now.isoformat(), 'payload': body})
        return body

    def financial_context(self, listing, cik, client_factory):
        rows = []
        client = None
        for period, limit in (('quarter', 8), ('annual', 2)):
            path = _private_path(f"da-fmp-{_digest(str(cik) + ':' + listing['ticker'] + ':' + period)}.json")
            cached = self._cached(path, 1)
            if isinstance(cached, list):
                rows.extend(cached)
                continue
            if 'FMP' in self.halted or self.budget.attempts == self.budget.limit:
                break
            try:
                if client is None:
                    client = client_factory()
                self.progress(f'Pobieranie FMP • próba {self.budget.attempts + 1}/{self.budget.limit}')
                payload = self.budget.call(lambda: client.income_statement(listing['ticker'], period=period, limit=limit))
                if any(row.get('cik') is not None and _cik(row['cik']) != cik for row in payload):
                    self.statuses.append({'provider': 'FMP', 'status': 'issuer_mismatch'})
                    self.halted.add('FMP')
                    continue
                context = [
                    {**{k: row[k] for k in ('date', 'period', 'fiscalYear', 'reportedCurrency', 'revenue') if k in row},
                     'source': 'FMP Stable income-statement', 'url': 'https://financialmodelingprep.com/stable/income-statement',
                     'publication_date': _optional_date(row.get('filingDate') or row.get('fillingDate')),
                     'retrieved_date': self.now.date().isoformat(),
                     'status': 'consolidated_context'}
                    for row in payload
                ]
            except (FMPError, OSError, RuntimeError, ValueError, KeyError) as error:
                status = error.status_code if isinstance(error, FMPHTTPError) else 'unavailable'
                self.statuses.append({'provider': 'FMP', 'status': status})
                if status in (401, 403, 429, 'unavailable'):
                    self.halted.add('FMP')
                continue
            _save_json(path, {'fetched_at': self.now.isoformat(), 'payload': context})
            rows.extend(context)
        return rows


def _optional_date(value):
    try:
        return _date(value).isoformat()
    except AnalysisError:
        return None


def _cik(value):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r'[0-9]{1,10}', value)):
        number = int(value)
        if 0 < number < 10**10:
            return number
    return None


def resolve_issuer(listing, data):
    if not isinstance(data, dict) or data.get('fields') != ['cik', 'name', 'ticker', 'exchange']:
        raise AnalysisError('Brak prawidłowej mapy notowań SEC.')
    aliases = {_symbol(listing[key]) for key in ('ticker', 'listing_symbol')}
    matches = {
        (row[0], row[2]) for row in data.get('data', [])
        if isinstance(row, list) and len(row) == 4 and type(row[0]) is int
        and _symbol(row[2]) in aliases and isinstance(row[3], str)
        and row[3].strip().upper() in EXCHANGES[listing['exchange']]
    }
    if len(matches) != 1 or not _cik(next(iter(matches))[0]):
        raise AnalysisError('Notowania i klasy akcji nie udało się jednoznacznie przypisać do SEC.')
    return next(iter(matches))


def _filings(rows):
    if not isinstance(rows, dict) or not isinstance(rows.get('form'), list):
        return []
    result = []
    for index, form in enumerate(rows['form']):
        try:
            accession, primary, published, end = [rows[key][index] for key in (
                'accessionNumber', 'primaryDocument', 'filingDate', 'reportDate')]
            items = rows.get('items', [])
            earnings = index < len(items) and bool(re.search(r'\b2\.02\b', items[index]))
        except (IndexError, KeyError, TypeError, AttributeError):
            continue
        base_form = form.removesuffix('/A') if isinstance(form, str) else ''
        if (base_form in PERIODIC | CURRENT and isinstance(accession, str) and isinstance(primary, str)
                and re.fullmatch(r'[0-9]{10}-[0-9]{2}-[0-9]{6}', accession)
                and re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:html?|txt)', primary) and _optional_date(published)):
            result.append((accession, primary, published, _optional_date(end), base_form, earnings))
    return result


def _exhibits(body, base):
    urls = []
    for cells, links in _parse_html(body).rows:
        if not re.search(r'\bEX-99(?:\.\d+)?\b', ' '.join(cells), re.I):
            continue
        for link in links:
            url = urljoin(base, link)
            if (url.startswith(base) and re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:html?|txt)', url[len(base):])
                    and url not in urls):
                urls.append(url)
    return urls[:2]


def _document(collection, url, provider, published, period, form):
    body = collection.fetch(url, days=90, provider=provider)
    if body is None:
        return None
    parsed = _parse_html(body)
    if not parsed.text:
        return None
    return {'id': _digest(url), 'url': url, 'sha256': _digest(body), 'source': provider,
            'publication_date': published, 'period_end_hint': period, 'form': form,
            'encoding_warning': '\ufffd' in parsed.text,
            'candidates': candidate_fragments(parsed.passages)}

def _ir_links(config, cik):
    if config is None:
        return []
    if not _v1(config) or _cik(config.get('cik')) != cik or not isinstance(config.get('documents'), list):
        raise AnalysisError('Konfiguracja relacji inwestorskich dotyczy innego emitenta.')
    host = config.get('official_host')
    entries = []
    for item in config['documents']:
        if len(entries) == 4:
            raise AnalysisError('Można wskazać najwyżej 4 oficjalne dokumenty IR na przebieg.')
        url = item['url']
        if (_url(url).hostname != host or config.get('official_site_confirmed') is not True
                or host in ('www.sec.gov', 'data.sec.gov')):
            raise AnalysisError('Wymagana potwierdzona, oficjalna domena inwestorska emitenta.')
        entries.append((url, _date(item['publication_date']).isoformat(), _optional_date(item.get('period_end'))))
    return entries


def collect(listing, collection, ir_config, client_factory):
    mapping = json.loads(collection.fetch(SEC_MAP, days=1, provider='SEC') or 'null')
    cik, sec_ticker = resolve_issuer(listing, mapping)
    submissions = json.loads(collection.fetch(f'{SEC_DATA}CIK{cik:010d}.json', days=1, provider='SEC') or 'null')
    if (not isinstance(submissions, dict) or _cik(submissions.get('cik')) != cik
            or sec_ticker not in submissions.get('tickers', [])):
        raise AnalysisError('SEC Submissions nie potwierdza tożsamości emitenta.')
    ir = _ir_links(ir_config, cik)
    financials = collection.financial_context(listing, cik, client_factory)
    filings = submissions.get('filings', {})
    records = _filings(filings.get('recent'))
    if len({record[3] for record in records if record[4] in PERIODIC and record[3]}) < 4:
        for index in filings.get('files', [])[:2]:
            name = index.get('name')
            if isinstance(name, str) and re.fullmatch(fr'CIK{cik:010d}-submissions-[0-9]+\.json', name):
                records.extend(_filings(json.loads(collection.fetch(SEC_DATA + name, days=7, provider='SEC') or 'null')))
    cutoff = collection.now.date() - timedelta(days=400)
    records = sorted({row[0]: row for row in records if cutoff <= _date(row[2]) <= collection.now.date()}.values(),
                     key=lambda row: row[2], reverse=True)
    documents = []

    def add(url, provider, published, period, form):
        doc = _document(collection, url, provider, published, period, form)
        if doc is not None:
            documents.append(doc)
            collection.progress(f'Przetworzono dokument {len(documents)} • {provider}')

    for url, published, period in ir:
        if _date(published) <= collection.now.date():
            add(url, 'IR', published, period, None)
    periodic = []
    ends = set()
    for row in records:
        if row[4] in PERIODIC and (row[3] or row[0]) not in ends:
            ends.add(row[3] or row[0])
            periodic.append(row)
    earnings = [row for row in records if row[4] in CURRENT and (row[5] or row[4] == '6-K')]
    # Najpierw rozłóż komunikaty w czasie. Serie 6-K mogą zawierać wiele publikacji z jednego tygodnia.
    buckets = set()
    spaced, remaining = [], []
    for row in earnings:
        bucket = (_date(row[2]).year, (_date(row[2]).month - 1) // 3)
        (remaining if bucket in buckets else spaced).append(row)
        buckets.add(bucket)
    periodic, earnings = periodic[:6], (spaced + remaining)[:6]
    for accession, primary, published, period, form, _ in periodic + earnings:
        base = f'{ARCHIVE}{cik}/{accession.replace("-", "")}/'
        if form in PERIODIC:
            add(base + primary, 'SEC', published, period, form)
            continue
        index = collection.fetch(base + accession + '-index.htm', days=90, provider='SEC')
        exhibits = _exhibits(index, base) if index else []
        for url in exhibits or [base + primary]:
            add(url, 'SEC', published, period, form)
    return {'schema_version': 1, 'listing': _identity(listing), 'cik': cik,
            'documents': documents, 'financial_context': financials,
            'attempts': collection.budget.attempts, 'provider_statuses': collection.statuses,
            'intervention_required': True, 'status': 'requires_review', **rank_documents(documents)}


def _report_path(listing):
    identity = json.dumps(_identity(listing), sort_keys=True)
    return _private_path(f'da-review-{_digest(identity)[:20]}.json')


def _cached_document(doc):
    _url(doc['url'])
    if _digest(doc['url']) != doc['id']:
        raise AnalysisError('Identyfikator dokumentu nie odpowiada jego adresowi.')
    body = _read_optional(_private_path(f"da-source-{doc['id']}.json"))
    if not isinstance(body, dict) or _digest(body['payload']) != doc['sha256']:
        raise AnalysisError('Treść dokumentu zmieniła się od pobrania. Powtórz podgląd.')
    return _parse_html(body['payload'])



def _context_quality(documents):
    rows = [candidate for doc in documents for candidate in doc['candidates']]
    return {
        'fragments': len(rows),
        'with_period': sum(bool(row.get('period_end') or row.get('fiscal_quarter')) for row in rows),
        'with_scope': sum(row.get('scope', 'unknown') != 'unknown' for row in rows),
        'with_location': sum(bool(row.get('source_map', {}).get('excerpt', {}).get('locator')) for row in rows),
    }

def reprocess(listing, report, progress):
    if (not _v1(report) or report.get('listing') != _identity(listing)
            or not isinstance(report.get('documents'), list) or not report['documents']):
        raise AnalysisError('Brak zapisanego raportu z dokumentami dla tego notowania.')
    documents = []
    for index, doc in enumerate(report['documents'], 1):
        progress(f"Przetwarzanie offline • dokument {index}/{len(report['documents'])}")
        parsed = _cached_document(doc)
        documents.append({**doc, 'encoding_warning': '\ufffd' in parsed.text,
                          'candidates': candidate_fragments(parsed.passages)})
    return {**report, 'documents': documents, **rank_documents(documents),
            'context_quality': {'before': _context_quality(report['documents']), 'after': _context_quality(documents)},
            'last_run': {'mode': 'offline_reprocess', 'attempts': 0}}


def _verified_observation(candidate, documents, as_of):
    doc = documents.get(candidate.get('document_id'))
    if doc is None or _date(doc['publication_date']) > as_of:
        raise AnalysisError('Dowód nie ma dostępnego dokumentu w podglądzie.')
    text = _cached_document(doc).text

    def fragment(value):
        if not isinstance(value, str) or not _normalize(value) or _normalize(value) not in text:
            raise AnalysisError('Przytoczonego fragmentu nie ma w zapisanym dokumencie.')
        return _normalize(value)

    excerpt = fragment(candidate.get('excerpt'))
    basis = candidate.get('basis')
    if not isinstance(basis, dict) or not isinstance(basis.get('adjustments'), dict):
        raise AnalysisError('Weryfikacja wymaga definicji, waluty i opisania korekt.')
    definition = fragment(basis.get('definition'))
    adjustments = {}
    for key in ADJUSTMENTS:
        item = basis['adjustments'].get(key, {})
        adjustments[key] = {'treatment': item.get('treatment'),
                            'explanation': fragment(item.get('explanation'))}
    method = candidate.get('method')
    if method == 'reported_organic' and not any(
        re.search(TERMS[key], excerpt + ' ' + definition, re.I) for key in ('organic', 'comparable')
    ):
        raise AnalysisError('Fragment nie dokumentuje rozpoznanej miary wzrostu przychodów.')
    result = {key: candidate[key] for key in ('method', 'current', 'previous')}
    if method == 'reported_organic':
        percent = candidate.get('percent')
        amounts = re.findall(r'(?<![\w.,])[+−-]?[0-9]+(?:[.,][0-9]+)?(?=\s*%)', excerpt)
        if type(percent) not in (int, float) or not any(
            Decimal(value.replace('−', '-').replace(',', '.')) == Decimal(str(percent))
            for value in amounts
        ):
            raise AnalysisError('Podanej wartości procentowej nie ma w przytoczonym fragmencie.')
        result['percent'] = percent
    result.update(source=f"{doc['source']} {doc['url']}", data_date=doc['publication_date'],
                  basis={'definition': definition, 'currency': basis.get('currency'),
                         'adjustments': adjustments},
                  verification={'status': 'user_verified', 'document_sha256': doc['sha256'],
                                'document_url': doc['url'], 'excerpt': excerpt})
    if candidate.get('scope') is not None:
        if candidate['scope'] not in ('company', 'segment', 'unknown'):
            raise AnalysisError('Nieprawidłowy zakres weryfikowanej obserwacji.')
        result['scope'] = candidate['scope']
        if candidate['scope'] != 'unknown':
            result['verification']['scope_excerpt'] = fragment(candidate.get('scope_excerpt'))
    return result


def build_verified(listing, report, review, as_of):
    if (not _v1(report) or not _v1(review) or report.get('listing') != _identity(listing)
            or review.get('listing') != _identity(listing)
            or not _cik(report.get('cik')) or review.get('cik') != report['cik']):
        raise AnalysisError('Pliki weryfikacji nie dotyczą wybranego emitenta i notowania.')
    documents = {doc['id']: doc for doc in report['documents']}
    quarters = review.get('quarters')
    claims = review.get('observations')
    if (not isinstance(quarters, list) or not isinstance(claims, list)
            or any(not isinstance(quarter, dict) for quarter in quarters)):
        raise AnalysisError('Podaj kalendarz kwartałów i listę ocenionych fragmentów.')
    calendar = [{key: quarter.get(key) for key in ('start', 'end')} for quarter in quarters]
    periods = [quarter['end'] for quarter in calendar]
    accepted = {key: [] for key in ('ttm', *periods)}
    for claim in claims:
        if not isinstance(claim, dict) or claim.get('slot') not in accepted:
            raise AnalysisError('Dowód nie wskazuje kwartału lub TTM.')
        accepted[claim['slot']].append(_verified_observation(claim, documents, as_of))

    def select(group):
        if not group:
            return None
        # Zachowaj różnice wartości, okresów i definicji jako nierozstrzygnięte.
        def signature(item):
            return {key: item.get(key) for key in ('method', 'current', 'previous', 'percent')} | {
                'definition': item['basis']['definition'], 'currency': item['basis']['currency'],
                'scope': item.get('scope'),
            }

        if any(signature(item) != signature(group[0]) for item in group[1:]):
            raise AnalysisError('Sprzeczne dowody dla tego samego okresu wymagają rozstrzygnięcia.')
        return group[0]

    evidence = {'quarters': [{**slot, 'observation': select(accepted[slot['end']])} for slot in calendar],
                'ttm': select(accepted['ttm'])}
    packet = {'schema_version': 1, 'listing': _identity(listing),
              'components': {'organic_growth': {VERSION: evidence}}}
    # Silnik potwierdza każde deklarowane wejście przez ocenę A/C lub B.
    result = analyze(listing, packet, as_of=as_of.isoformat())
    rows = result['components']['organic_growth']['evaluations']
    if (not claims or (evidence['ttm'] is not None and rows[1]['points'] is None)
            or any(slot['observation'] is not None and row['points'] is None
                   for slot, row in zip(evidence['quarters'], rows[2:6]))):
        raise AnalysisError('Dowody są niekompletne lub nieporównywalne. Zapis anulowany.')
    return evidence


def _merge_verified(listing, existing, evidence, as_of):
    if existing is None:
        existing = {'schema_version': 1, 'listing': _identity(listing), 'components': {}}
    analyze(listing, existing, as_of=as_of.isoformat())
    old_component = existing['components'].get('organic_growth', {})
    old = old_component.get(VERSION)
    if old is not None:
        if [{k: row[k] for k in ('start', 'end')} for row in old['quarters']] != [
            {k: row[k] for k in ('start', 'end')} for row in evidence['quarters']
        ]:
            raise AnalysisError('Istniejące dowody obejmują inny kalendarz. Zachowaj je w osobnej kopii.')
        for slot, new in zip(old['quarters'], evidence['quarters']):
            new['observation'] = _preserve(slot.get('observation'), new.get('observation'))
        evidence['ttm'] = _preserve(old.get('ttm'), evidence['ttm'])
    packet = {**existing, 'components': {**existing['components'],
                                         'organic_growth': {**old_component, VERSION: evidence}}}
    analyze(listing, packet, as_of=as_of.isoformat())
    return packet


def _preserve(old, new):
    if old is not None and new is not None and old != new:
        raise AnalysisError('Nowy dowód różni się od wcześniej zapisanego. Nie zmieniono pliku dowodów.')
    return old if old is not None else new


def _stored_client():
    key = _stored_key()

    class StoredClient:
        def income_statement(self, symbol, **kwargs):
            previous = os.environ.get('FMP_API_KEY')
            try:
                os.environ['FMP_API_KEY'] = key
                return FMPClient(max_requests=1, max_retries=0).income_statement(symbol, **kwargs)
            finally:
                if previous is None:
                    os.environ.pop('FMP_API_KEY', None)
                else:
                    os.environ['FMP_API_KEY'] = previous
    return StoredClient()


def _progress(message):
    print(message, flush=True)


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('symbol')
    parser.add_argument('--exchange', required=True, choices=tuple(EXCHANGES))
    parser.add_argument('--share-class')
    parser.add_argument('--share-series')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--fetch', action='store_true')
    modes.add_argument('--approve', action='store_true')
    modes.add_argument('--reprocess', action='store_true', help='Przelicz ranking z lokalnego cache bez sieci.')
    parser.add_argument('--with-ir', action='store_true')
    parser.add_argument('--max-attempts', type=int, default=LIMIT)
    args = parser.parse_args(argv)
    if not 1 <= args.max_attempts <= LIMIT:
        parser.error('Budżet musi wynosić od 1 do 30 prób HTTP.')
    if args.fetch and not _live_allowed():
        print('Pobieranie wymaga interaktywnego terminala Windows poza CI.')
        return 2
    try:
        qualifiers = {key: value for key, value in vars(args).items()
                      if key in ('share_class', 'share_series') and value is not None}
        listing = select_listing(_read_optional(_private_path(WORKING)), args.symbol, args.exchange, **qualifiers)
        path = _report_path(listing)
        with _update_lock(_private_path('dziki_analityk.lock')) if args.fetch or args.approve or args.reprocess else nullcontext():
            if args.fetch:
                if input('Aby pobrać dokumenty tej spółki, wpisz TAK: ').strip().upper() != 'TAK':
                    return 1
                agent = os.environ.get('DZIKI_SEC_USER_AGENT', '').strip()
                if not re.fullmatch(r'[ -~]+ [^ @]+@[^ @]+\.[^ @]+', agent):
                    raise AnalysisError('Ustaw DZIKI_SEC_USER_AGENT na nazwę i kontakt wymagany przez SEC.')
                config = _read_optional(_private_path(IR_CONFIG)) if args.with_ir else None
                if args.with_ir and config is None:
                    raise AnalysisError('Brak lokalnej konfiguracji oficjalnych relacji inwestorskich.')
                report = collect(listing, Collection(Budget(args.max_attempts), agent, progress=_progress),
                                 config, _stored_client)
                _save_json(path, report)
                print(f"Próby HTTP: {report['attempts']}/{args.max_attempts}.")
            else:
                report = _read_optional(path)
            if args.reprocess:
                report = reprocess(listing, report, _progress)
                _save_json(path, report)
                for label, key in (('Przed', 'before'), ('Po', 'after')):
                    quality = report['context_quality'][key]
                    print(f"{label}: fragmenty {quality['fragments']}, z okresem {quality['with_period']}, "
                          f"z zakresem {quality['with_scope']}, z położeniem {quality['with_location']}.")
                print('Ponowna analiza offline • 0 prób HTTP.')
            if args.approve:
                today = date.today()
                assessment = build_verified(listing, report, _read_optional(_private_path(REVIEW)), today)
                destination = _private_path(EVIDENCE)
                packet = _merge_verified(listing, _read_optional(destination), assessment, today)
                if input('Po porównaniu dowodów i wyjaśnieniu sprzeczności wpisz TAK: ').strip().upper() != 'TAK':
                    return 1
                _save_json(destination, packet)
                print('Zapisano zatwierdzone dowody w lokalnym pliku Analityka.')
                return 0
            count = len(report['documents']) if report else 0
            fragments = sum(len(doc['candidates']) for doc in report['documents']) if report else 0
            print(f'Dokumenty: {count}. Fragmenty do sprawdzenia: {fragments}. Wymagana interwencja.')
            if report:
                if 'shortlist' in report:
                    conflicts = sum(row.get('possible_conflict', False) for row in report['ranked_fragments'])
                    print(f"Krótka lista: {len(report['shortlist'])}. Unikatowe fragmenty: "
                          f"{len(report['ranked_fragments'])}. Możliwe sprzeczności: {conflicts}.")
                print(f'Prywatny podgląd: {path.name}.')
            return 0
    except (AnalysisError, LocalError, UniverseError) as error:
        print(error)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        print('Nie udało się przetworzyć prywatnych źródeł. Dotychczasowe dowody zostały zachowane.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
