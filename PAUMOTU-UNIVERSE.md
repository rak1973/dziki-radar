# PAUMOTU — lokalny katalog spółek

## Pierwsze uruchomienie na Windows 10

1. Pobierz ZIP aktualnego kodu gałęzi `radar-1-4-test` i rozpakuj. Instalację Dzikiego Radaru pozostaw bez zmian. Katalog korzysta z istniejącego lokalnego Pythona i klucza DPAPI zapisanego dla Twojego konta.
2. Otwórz folder, w którym znajduje się `paumotu_universe.py`. W pasku adresu Eksploratora wpisz `powershell` i naciśnij Enter.
3. Uruchom polecenia:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\paumotu_universe.py --live --max-attempts 30
$LASTEXITCODE
```

Budżet `--max-attempts` można zmniejszyć do 1–30. Standardowy przebieg to 5 prób HTTP: dwa publiczne pliki Nasdaq Trader i po jednym zapytaniu FMP na giełdę. Przy przejściowym błędzie transportu lub wybranych HTTP 5xx moduł może wykonać jedno ponowienie na giełdę. Wszystkie próby z obu źródeł obciążają ten sam budżet. Po HTTP 401 lub 429 z FMP dalsze pobieranie zostaje przerwane.

Jeśli automatyczne pobranie katalogów giełdowych jest niedostępne, pobierz aktualne pliki [nasdaqlisted.txt](https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt) i [otherlisted.txt](https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt) z oficjalnej strony, zachowując oryginalne nazwy. Zapisz je w jednym folderze, np. `Pobrane\NasdaqTrader`, i powtórz polecenie z opcją `--reference-dir` oraz rzeczywistą ścieżką do tego folderu. Pliki muszą pochodzić z tego samego dnia, mieć prawidłowy znacznik końca i spełnić limit wieku 4 dni. Wariant ręczny uwzględnia w liczniku wyłącznie próby wykonane przez moduł.

```powershell
& $python -B .\paumotu_universe.py --live --max-attempts 30 --reference-dir "$HOME\Downloads\NasdaqTrader"
```

## Jak czytać wynik

- Kod wyjścia `0` i `catalogue_written: true` oznaczają atomowy zapis do `%LOCALAPPDATA%\DzikiRadar\dane\paumotu_universe.json`. Wyłącznie ta ścieżka w prywatnym katalogu jest dostępna do zapisu. Program korzysta z DPAPI bez zmiany zapisu klucza. Raport terminala zawiera liczniki i statusy, a dane spółek pozostają w pliku lokalnym.
- `coverage_complete` dotyczy uzgodnienia notowań z katalogami Nasdaq Trader dla NASDAQ, NYSE i NYSE American. Skrót NYSE American w zapytaniu FMP to `AMEX`. Limit screenera `10000` jest wartością z oficjalnego przykładu FMP. Osiągnięcie limitu, braki względem katalogu, niejednoznaczne typy i konflikty symboli blokują zapis. Moduł nie zakłada kompletności na podstawie samego HTTP 200 lub liczby rekordów poniżej limitu. Brak zapisu zachowuje poprzedni plik. [Dokumentacja screenera FMP](https://site.financialmodelingprep.com/developer/docs/stable/search-company-screener) · [Format katalogów Nasdaq Trader](https://www.nasdaqtrader.com/Trader.aspx?id=symboldirdefs)
- `metadata_complete` opisuje odrębnie dane opisowe. Brak pola, m.in. kapitalizacji, sektora, branży lub kraju, jest zapisywany jako `null` i liczony w raporcie. Pole `country` pochodzi z FMP i pozostaje niewypełnione bez wartości źródłowej.
- Jednostką katalogu jest notowanie: ten sam emitent może mieć kilka klas akcji. Moduł zestawia oficjalne warianty tickerów, przechowuje odczytaną klasę lub serię i odrzuca sprzeczne duplikaty. Wyklucza ETF-y, fundusze, notowania testowe oraz rozpoznane warranty, prawa, jednostki pakietowe, papiery dłużne i kwity depozytowe. Akcje uprzywilejowane pozostają odrębnymi notowaniami. Typ jest rozpoznawany na podstawie nazwy instrumentu i flag źródłowych. Przypadek bez dostatecznych informacji pozostaje nieuzgodniony.
- Nie ma filtra według kapitalizacji, branży ani kraju. Przedziały kapitalizacji w USD służą wyłącznie do statystyk: `[0, 50 mln)`, `[50 mln, 300 mln)`, `[300 mln, 2 mld)`, `[2 mld, 10 mld)` i `[10 mld, ∞)`. Dolna granica należy do przedziału. Braki są liczone osobno. Statystyki według giełd, sektorów i branż liczą notowania, bez scalania klas jednego emitenta.
