"""Kalendarz regularnych sesji akcyjnych NYSE Arca z bieżącej strony NYSE."""

import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


NYSE_URL = "https://www.nyse.com/trade/hours-calendars"
MARKET = ZoneInfo("America/New_York")
HOLIDAYS = {
    "new year's day", "martin luther king, jr. day", "washington's birthday",
    "good friday", "memorial day", "juneteenth national independence day",
    "independence day", "labor day", "thanksgiving day", "christmas day",
}


class CalendarError(ValueError):
    """Nie udało się potwierdzić aktualnego kalendarza."""


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.text = []
        self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(_normalize(' '.join(self.cell)))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = self.cell = None

    def handle_data(self, data):
        self.text.append(data)
        if self.cell is not None:
            self.cell.append(data)


def _normalize(text):
    return ' '.join(text.replace('’', "'").split())


_MONTHS = {name: index for index, name in enumerate(
    'January February March April May June July August September October November December'.split(), 1
)}
# Archiwalna końcówka roku do pierwszych tygodni stycznia, gdy bieżąca
# strona NYSE przestaje pokazywać rok poprzedni. Tylko zamknięte lata.
# https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/
_ARCHIVE = {
    2026: (('2026-11-26', '2026-12-25'), ('2026-11-27', '2026-12-24')),
    2027: (('2027-11-25', '2027-12-24'), ('2027-11-26',)),
    2028: (('2028-11-23', '2028-12-25'), ('2028-11-24',)),
}
_DATE = re.compile(r"\b(" + '|'.join(_MONTHS) + r")\s+(\d{1,2})(?:,?\s+(20\d\d))?\b")


def _parse_schedule(html, years, *, archived_after=None):
    page = _Page()
    page.feed(html)
    headers = [
        index for index, row in enumerate(page.rows)
        if row and row[0].lower() == 'holiday' and all(re.fullmatch(r'20\d\d', cell) for cell in row[1:])
    ]
    if len(headers) != 1:
        raise CalendarError("Nie rozpoznano tabeli świąt na stronie NYSE.")
    index = headers[0]
    published = tuple(map(int, page.rows[index][1:]))
    missing_years = years - set(published)
    if len(set(published)) != len(published) or any(
        archived_after is None or year != archived_after.year or archived_after.month < 10
        or year == max(years) or year not in _ARCHIVE
        for year in missing_years
    ):
        raise CalendarError("NYSE nie opublikowała wszystkich potrzebnych lat w kalendarzu.")
    rows = page.rows[index + 1:index + 1 + len(HOLIDAYS)]
    if {row[0].lower() for row in rows if row} != HOLIDAYS or any(len(row) != 1 + len(published) for row in rows):
        raise CalendarError("Tabela świąt NYSE jest niekompletna.")

    closures = set()
    for row in rows:
        for year, cell in zip(published, row[1:]):
            match = _DATE.search(cell)
            if match:
                month, day, explicit_year = match.groups()
                closures.add(date(int(explicit_year or year), _MONTHS[month], int(day)))
            elif row[0].lower() != "new year's day" or not re.fullmatch(r'[—–-]+\s*\**', cell):
                raise CalendarError("Nie rozpoznano daty święta NYSE.")

    shortened = set()
    text = _normalize(' '.join(page.text))
    for section in re.findall(
        r'close early at 1:00 p\.m\.\s*(?:\([^)]*\)\s*)?on\s+([^.;]+)', text, re.IGNORECASE
    ):
        for month, day, year in _DATE.findall(section):
            if year:
                shortened.add(date(int(year), _MONTHS[month], int(day)))
    # Publikacja musi zawierać co najmniej skrócenie po Thanksgiving dla
    # każdego potrzebnego roku. Zapobiega cichej utracie przypisów do tabeli.
    for year in missing_years:
        closed, early = _ARCHIVE[year]
        closures.update(map(date.fromisoformat, closed))
        shortened.update(map(date.fromisoformat, early))
    for year in years:
        thanksgiving = next((day for day in closures if day.year == year and day.month == 11), None)
        if thanksgiving is None or thanksgiving + timedelta(days=1) not in shortened:
            raise CalendarError("Nie udało się potwierdzić skróconych sesji NYSE.")
    return closures, shortened


def load_calendar(now):
    """Pobierz świeżą publikację i zwróć kalendarz z zapasem dla 40 sesji."""
    today = now.astimezone(MARKET).date()
    # Bufor obejmuje także poprzedni rok przy przełomie grudnia i stycznia.
    start = today - timedelta(days=75)
    years = set(range(start.year, today.year + 1))
    try:
        request = Request(NYSE_URL, headers={'User-Agent': 'Mozilla/5.0 DzikiRadar', 'Cache-Control': 'no-cache'})
        with urlopen(request, timeout=15) as response:
            if response.geturl().split('?', 1)[0].rstrip('/') != NYSE_URL:
                raise CalendarError("Kalendarz został przekierowany poza zatwierdzoną stronę NYSE.")
            html = response.read(4_000_001)
        if len(html) > 4_000_000:
            raise CalendarError("Publikacja kalendarza NYSE przekracza limit rozmiaru.")
        closures, shortened = _parse_schedule(html.decode('utf-8'), years, archived_after=start)
    except CalendarError:
        raise
    except (OSError, ValueError):
        raise CalendarError("Nie udało się pobrać lub zweryfikować kalendarza NYSE.") from None

    sessions = []
    for offset in range((today - start).days + 1):
        day = start + timedelta(days=offset)
        if day.weekday() < 5 and day not in closures:
            close = time(13 if day in shortened else 16)
            if datetime.combine(day, close, MARKET) <= now:
                sessions.append({'date': day.isoformat(), 'close_et': close.isoformat(timespec='minutes')})
    if len(sessions) < 40:
        raise CalendarError("Kalendarz NYSE nie obejmuje 40 zakończonych sesji.")
    return {'sessions': sessions[-40:]}
