"""Lokalny rejestr tożsamości emitentów Odkrywcy."""

import hashlib
import json
import re
from collections import defaultdict
from datetime import date
from uuid import UUID

from dziki_analityk import AnalysisError, _v1
from dziki_analityk_sources import SEC_MAP, _cik, _digest, _identity, _report_path, resolve_issuer
from generate_sector_rotation import _ArgumentParser
from paumotu_integration import WORKING
from paumotu_recovery import _read_optional, _timestamp
from paumotu_universe import EXCHANGES, UniverseError, _private_path, _save_json, _symbol
from radar_local import LocalError, _update_lock


OUTPUT = 'odkrywca_issuers.json'
BACKUP = 'odkrywca_issuers.previous.json'
REVIEW = 'odkrywca_identity_review.json'
DOCUMENT = 'odkrywca_issuer_registry'
SEC_FIELDS = ['cik', 'name', 'ticker', 'exchange']


def _digest_json(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode('utf-8')).hexdigest()


def _sec_id(cik):
    return f'sec:{cik:010d}'


def _identifier(value):
    scheme, sep, key = value.partition(':') if isinstance(value, str) else ('', '', '')
    if scheme == 'sec' and sep and _cik(key):
        return _sec_id(_cik(key))
    if scheme == 'local':
        try:
            identifier = UUID(key)
            if identifier.version == 4:
                return f'local:{identifier}'
        except ValueError:
            pass
    if scheme == 'lei' and re.fullmatch(r'[A-Z0-9]{18}[0-9]{2}', key):
        expanded = ''.join(char if char.isdigit() else str(ord(char) - 55) for char in key)
        if int(expanded) % 97 == 1:
            return value
    raise UniverseError('Nieprawidłowy identyfikator emitenta. Użyj SEC CIK, LEI lub lokalnego UUID v4.')


def _lineage(rows, working):
    if (not _v1(working) or working.get('document_type') != 'paumotu_working_universe'
            or type(working.get('coverage_complete')) is not bool
            or not _timestamp(working.get('generated_at')) or not isinstance(rows, list) or not rows):
        raise UniverseError('Wymagany jest aktualny format lokalnego katalogu notowań.')
    by_key = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get('exchange') not in tuple(EXCHANGES)
                or row.get('share_type') not in ('equity', 'preferred')
                or any(key not in row or not isinstance(row[key], (str, type(None)))
                       for key in ('share_class', 'share_series'))
                or not all(_symbol(row.get(key)) for key in ('ticker', 'listing_symbol'))):
            raise UniverseError('Katalog zawiera nieprawidłowy rekord notowania.')
        key = _digest_json(_identity(row))
        if key in by_key:
            raise UniverseError('Katalog zawiera powtórzoną tożsamość notowania.')
        by_key[key] = row
    return by_key


def _manual(document, listings):
    if document is None:
        return {}, []
    if not _v1(document) or not isinstance(document.get('links'), list):
        raise UniverseError('Nieprawidłowy format ręcznej weryfikacji.')
    by_listing, unmatched = defaultdict(list), []
    for item in document['links']:
        if not isinstance(item, dict) or not isinstance(item.get('listing'), dict):
            raise UniverseError('Weryfikacja wymaga dokładnej tożsamości notowania.')
        ids = item.get('identifiers')
        if not isinstance(ids, list) or not ids or item.get('verified') is not True:
            raise UniverseError('Ręczne powiązanie wymaga potwierdzonych identyfikatorów.')
        try:
            reviewed = date.fromisoformat(item['reviewed_on']).isoformat()
        except (ValueError, KeyError, TypeError):
            raise UniverseError('Weryfikacja wymaga daty RRRR-MM-DD.') from None
        if reviewed != item['reviewed_on'] or not all(
            isinstance(item.get(field), str) and item[field].strip() for field in ('source', 'basis', 'reviewed_by')
        ):
            raise UniverseError('Brak źródła, podstawy lub osoby weryfikującej.')
        evidence = {field: item[field] for field in ('source', 'basis', 'reviewed_by')}
        proof = {**evidence, 'method': 'manual_verified', 'reviewed_on': reviewed,
                 'identifiers': sorted({_identifier(identifier) for identifier in ids})}
        key = _digest_json(item['listing'])
        if key in listings and item['listing'] == _identity(listings[key]):
            if proof not in by_listing[key]:
                by_listing[key].append(proof)
        else:
            unmatched.append({'listing': item['listing'], 'reason': 'manual_listing_not_found', 'evidence': [proof]})
    return by_listing, unmatched


def _sec_map(cache):
    if cache is None:
        return {}, None
    if not isinstance(cache, dict) or not _timestamp(cache.get('fetched_at')):
        raise UniverseError('Nieprawidłowy zapis lokalnej mapy SEC.')
    try:
        table = json.loads(cache['payload'])
    except (ValueError, KeyError, TypeError):
        raise UniverseError('Nie można odczytać lokalnej mapy SEC.') from None
    if not isinstance(table, dict) or table.get('fields') != SEC_FIELDS or not isinstance(table.get('data'), list):
        raise UniverseError('Nieobsługiwany format lokalnej mapy SEC.')
    index = defaultdict(list)
    for row in table['data']:
        if not isinstance(row, list) or len(row) != 4:
            raise UniverseError('Lokalna mapa SEC zawiera nieprawidłowy rekord.')
        venue = row[3].strip().upper() if isinstance(row[3], str) else None
        if not any(venue in aliases for aliases in EXCHANGES.values()):
            continue
        if type(row[0]) is not int or not _cik(row[0]) or not _symbol(row[2]):
            raise UniverseError('Lokalna mapa SEC zawiera nieprawidłowy rekord obsługiwanej giełdy.')
        index[venue, _symbol(row[2])].append(row)
    return index, cache['fetched_at']


def _listing_evidence(row, index, fetched, report_for):
    aliases = {_symbol(row[key]) for key in ('ticker', 'listing_symbol')}
    matches = [item for venue in sorted(EXCHANGES[row['exchange']]) for symbol in sorted(aliases)
               for item in index.get((venue, symbol), ())]
    evidence, problems = [], []
    if matches:
        try:
            cik, ticker = resolve_issuer(row, {'fields': SEC_FIELDS, 'data': matches})
        except AnalysisError:
            problems.append('ambiguous_sec_map')
            evidence.append({'method': 'sec_map_ambiguous', 'source': SEC_MAP, 'cached_at': fetched,
                             'candidates': [{'identifier': _sec_id(item[0]), 'ticker': item[2],
                                             'exchange': item[3]} for item in matches]})
        else:
            evidence.append({'method': 'sec_map_exact_exchange_and_symbol', 'source': SEC_MAP,
                             'cached_at': fetched, 'matched_ticker': ticker, 'identifiers': [_sec_id(cik)]})
    name, report = report_for(row)
    if report is not None:
        if (not _v1(report) or report.get('listing') != _identity(row) or not _cik(report.get('cik'))):
            problems.append('listing_report_mismatch')
            evidence.append({'method': 'invalid_listing_report', 'source': name})
        else:
            evidence.append({'method': 'sec_confirmed_listing_report', 'source': name,
                             'identifiers': [_sec_id(_cik(report['cik']))]})
    return evidence, problems


def _cached_report(row):
    path = _report_path(row)
    try:
        return path.name, _read_optional(path)
    except ValueError:
        return path.name, {}


def build_registry(working, sec_cache=None, review=None, *, report_for=lambda row: ('', None)):
    rows = working.get('companies') if isinstance(working, dict) else None
    listings = _lineage(rows, working)
    manual, unmatched = _manual(review, listings)
    index, fetched = _sec_map(sec_cache)
    pending = []
    eligible = []
    for key, row in listings.items():
        evidence, problems = _listing_evidence(row, index, fetched, report_for)
        evidence.extend(manual.get(key, ()))
        ids = {identifier for proof in evidence for identifier in proof.get('identifiers', ())}
        if _competing(ids):
            problems.append('conflicting_identifiers')
        if problems or not ids:
            pending.append({'listing': row, 'reason': problems or ['unidentified'], 'evidence': evidence})
        else:
            eligible.append((row, evidence, ids))

    # Krawędź istnieje tylko wtedy, gdy identyfikatory mają dowód dla tego samego notowania.
    parents = {}

    def root(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for _, _, ids in eligible:
        ordered = sorted(ids)
        for key in ordered:
            parents.setdefault(key, key)
            parents[root(key)] = root(ordered[0])
    groups = defaultdict(list)
    for row, evidence, ids in eligible:
        groups[root(min(ids))].append((row, evidence, ids))
    issuers = []
    for group in groups.values():
        combined = set().union(*(ids for _, _, ids in group))
        if _competing(combined):
            for row, evidence, _ in group:
                pending.append({'listing': row, 'reason': ['conflicting_issuer_group'],
                                'evidence': evidence, 'group_identifiers': sorted(combined)})
            continue
        identifiers = sorted(combined, key=lambda identifier: (
            ('local', 'sec', 'lei').index(identifier.split(':')[0]), identifier
        ))
        issuers.append({'issuer_id': identifiers[0], 'identifiers': identifiers,
                        'listings': [{'listing': row, 'evidence': evidence} for row, evidence, _ in group]})
    issuers.sort(key=lambda item: item['issuer_id'])
    complete = working['coverage_complete']
    return {
        'schema_version': 1, 'document_type': DOCUMENT,
        'catalogue': {'generated_at': working['generated_at'], 'sha256': _digest_json(working),
                      'coverage_complete': complete},
        'sources': {'sec_map_cached_at': fetched, 'manual_review_sha256': _digest_json(review) if review is not None else None},
        'summary': {'input_listings': len(rows), 'identified_issuers': len(issuers),
                    'multi_listing_issuers': sum(len(item['listings']) > 1 for item in issuers),
                    'unresolved_listings': len(pending),
                    'conflicting_listings': sum(item['reason'] != ['unidentified'] for item in pending),
                    'unmatched_manual_links': len(unmatched), 'coverage_complete': complete,
                    'identity_complete': not pending and not unmatched},
        'issuers': issuers, 'review_queue': pending, 'unmatched_manual_links': unmatched,
    }


def _competing(identifiers):
    return len({key.split(':')[0] for key in identifiers}) != len(identifiers)


def _plan(working=None):
    if working is None:
        working = _read_optional(_private_path(WORKING))
    return build_registry(working,
                          _read_optional(_private_path(f'da-source-{_digest(SEC_MAP)}.json')),
                          _read_optional(_private_path(REVIEW)), report_for=_cached_report)


def _publish(plan):
    target = _private_path(OUTPUT)
    previous = _read_optional(target)
    if target.exists() and (not _v1(previous) or previous.get('document_type') != DOCUMENT
                            or not isinstance(previous.get('issuers'), list)):
        raise UniverseError('Istniejąca migawka ma nieobsługiwany format. Zachowano plik.')
    if previous is not None:
        previous_stamp = _timestamp(previous.get('catalogue', {}).get('generated_at'))
        if not previous_stamp or _timestamp(plan['catalogue']['generated_at']) < previous_stamp:
            raise UniverseError('Katalog wejściowy jest starszy od zapisanej migawki albo jej data jest błędna.')
    if previous == plan:
        return False
    if previous is not None:
        _save_json(_private_path(BACKUP), previous)
    _save_json(target, plan)
    return True


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Zapisz lokalną migawkę po podglądzie.')
    args = parser.parse_args(argv)
    try:
        plan = _plan()
        summary = plan['summary']
        labels = (('input_listings', 'Notowania wejściowe'), ('identified_issuers', 'Zidentyfikowani emitenci'),
                  ('multi_listing_issuers', 'Emitenci z wieloma notowaniami'),
                  ('unresolved_listings', 'Notowania nierozstrzygnięte'),
                  ('conflicting_listings', 'Konflikty lub niejednoznaczne powiązania'),
                  ('unmatched_manual_links', 'Ręczne wpisy bez odpowiednika w katalogu'))
        for key, label in labels:
            print(f'{label}: {summary[key]}')
        print('Pokrycie katalogu: ' + ('kompletne' if summary['coverage_complete'] else 'niepełne'))
        print('Identyfikacja notowań: ' + ('kompletna' if summary['identity_complete'] else 'niepełna'))
        if args.apply:
            if input('Aby zapisać migawkę Odkrywcy, wpisz TAK: ').strip().upper() != 'TAK':
                return 1
            with _update_lock(_private_path('odkrywca_identity.lock')):
                if _plan() != plan:
                    raise UniverseError('Dane wejściowe zmieniły się podczas podglądu.')
                print('Zapisano migawkę Odkrywcy.' if _publish(plan) else 'Migawka Odkrywcy jest aktualna.')
        return 0
    except (UniverseError, LocalError) as error:
        print(error)
    except (OSError, EOFError, ValueError, TypeError, KeyError):
        print('Nie udało się odczytać danych lub zapisać migawki Odkrywcy.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
