"""Lokalny import i podgląd pamięci przedsiębiorstwa Dzikiego Analityka."""

import json
import sqlite3

from company_memory import CompanyMemory, CompanyMemoryError, KINDS, validate_cik
from dziki_analityk import AnalysisError, _v1, select_listing
from dziki_analityk_sources import _identity, _report_path
from generate_sector_rotation import _ArgumentParser
from paumotu_integration import WORKING
from paumotu_recovery import _read_optional
from paumotu_universe import EXCHANGES, UniverseError, _private_path


DATABASE = 'dziki_analityk_memory.sqlite3'
IMPORT = 'dziki_analityk_memory_import.json'


def _issuer(args):
    qualifiers = {key: value for key, value in vars(args).items()
                  if key in ('share_class', 'share_series') and value is not None}
    listing = select_listing(_read_optional(_private_path(WORKING)), args.symbol, args.exchange, **qualifiers)
    report = _read_optional(_report_path(listing))
    if not _v1(report) or report.get('listing') != _identity(listing):
        raise CompanyMemoryError('Do wyboru emitenta potrzebny jest lokalny raport SEC dla tego notowania.')
    return validate_cik(report.get('cik'))


def main(argv=None):
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument('symbol')
    parser.add_argument('--exchange', required=True, choices=tuple(EXCHANGES))
    parser.add_argument('--share-class')
    parser.add_argument('--share-series')
    parser.add_argument('--known-on', help='Pokaż stan wiedzy na dzień RRRR-MM-DD.')
    parser.add_argument('--kind', choices=KINDS)
    parser.add_argument('--history', action='store_true', help='Pokaż także zastąpione wpisy.')
    parser.add_argument('--import-records', action='store_true')
    args = parser.parse_args(argv)
    if args.import_records and (args.known_on or args.kind or args.history):
        parser.error('Filtry dotyczą wyłącznie odczytu pamięci.')
    try:
        cik = _issuer(args)
        memory = CompanyMemory(_private_path(DATABASE))
        if args.import_records:
            packet = _read_optional(_private_path(IMPORT))
            if not _v1(packet) or validate_cik(packet.get('cik')) != cik:
                raise CompanyMemoryError('Pakiet pamięci ma inny schemat lub dotyczy innego emitenta.')
            if input('Po sprawdzeniu emitenta i wpisów zatwierdzanych przez człowieka wpisz TAK: ').strip().upper() != 'TAK':
                print('Import anulowany.')
                return 1
            ids = memory.append(cik, packet.get('entries'))
            print(f'Przetworzono {len(ids)} wpisów. Powtórne importy zachowują te same identyfikatory.')
        else:
            report = memory.snapshot(cik, known_on=args.known_on, kind=args.kind, history=args.history)
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (AnalysisError, CompanyMemoryError, UniverseError) as error:
        print(error)
    except (OSError, EOFError, KeyError, ValueError, sqlite3.Error):
        print('Nie udało się odczytać lub zapisać lokalnej pamięci przedsiębiorstwa.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
