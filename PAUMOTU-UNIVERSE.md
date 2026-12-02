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

## Szczegółowa diagnostyka rozbieżności

Po porównaniu źródeł powstaje osobny prywatny plik
`%LOCALAPPDATA%\DzikiRadar\dane\paumotu_universe_diagnostics.json`.
Powstaje także wtedy, gdy `coverage_complete` i `catalogue_written` mają wartość
`false`. Status `diagnostics_written` potwierdza zapis z bieżącego uruchomienia.
Jeżeli nie uda się odczytać DPAPI lub zweryfikować katalogów Nasdaq Trader,
raport z poprzedniego przebiegu może pozostać na dysku.

W tablicy `discrepancies` każdy wpis podaje giełdę i przyczynę, a obok
dostępne dane identyfikacyjne z Nasdaq Trader i FMP. Nasdaq Trader dostarcza
nazwę instrumentu, rozpoznany typ, klasę, serię i znormalizowane warianty
tickera. FMP dostarcza ticker, nazwę emitenta, nazwę instrumentu, gdy jest
dostępna, oraz flagi ETF, funduszu i aktywności. Nazwy pól, które się różnią
w sprzecznych duplikatach, są podawane bez ich wartości finansowych.

- `reference_ticker_absent_from_fmp` oznacza brak wiersza o pasującym tickerze.
  `reference_ticker_without_usable_fmp` oznacza, że wiersz zaobserwowano,
  ale np. miał inną giełdę, nieprawidłowe flagi lub niejednoznaczny alias.
- `fmp_ticker_without_reference` wskazuje wiersz FMP bez odpowiednika.
  `ticker_hints` pokazuje możliwe warianty różniące się separatorami.
  Wskazówki nie zatwierdzają dopasowania, np. `ABC.A` i `ABCA`
  mogą oznaczać różne instrumenty.
- `unclassified_reference_instrument` pozostaje do ręcznej weryfikacji.
  `source_classification_difference` wskazuje rozbieżność flag FMP z typem
  wyprowadzonym z katalogu. Brak flagi ETF lub funduszu nie potwierdza,
  że FMP uznaje instrument za akcję.
- `ambiguous_normalized_alias` i `inconsistent_fmp_listing` rozbijają licznik
  konfliktów na niejednoznaczny alias i sprzeczne rekordy FMP. Identyczny
  duplikat jest raportowany osobno. `matched_by_alias` i
  `matched_by_normalization` pokazują, ile rekordów dopasowano przez
  oficjalny wariant tickera lub normalizację zapisu.

Diagnostyka korzysta z tych samych odpowiedzi co katalog i nie dodaje
zapytań. Raport zawiera dane dostawcy. Otwieraj go lokalnie i
przekazuj wyłącznie zagregowane liczniki. Nie dodawaj go do Git.

## Analiza rozbieżności bez połączenia z API

W katalogu zawierającym pobrany kod uruchom w PowerShellu:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\paumotu_resolution.py
```

Analizator odczytuje poprzedni prywatny raport `paumotu_universe_diagnostics.json`
i zapisuje `paumotu_universe_resolution.json` obok niego. Oba pliki znajdują
się w `%LOCALAPPDATA%\DzikiRadar\dane`. Terminal pokazuje tylko polskie
podsumowanie liczbowe. Analiza nie odczytuje DPAPI, nie wysyła żądań
i nie zmienia katalogu ani pliku wejściowego. Limit osobnego pobrania FMP
pozostaje na poziomie 30 prób HTTP.

Analiza rozróżnia m.in. zwykłe i uprzywilejowane akcje, fundusze zamknięte,
ETF-y, REIT-y, BDC, warranty, prawa, jednostki pakietowe, kwity depozytowe
i papiery dłużne. Jawny opis giełdowy może rozstrzygnąć typ instrumentu,
np. warrant lub fundusz zamknięty. Jawnie opisany REIT lub BDC pozostaje
kandydatem do oceny katalogowej. Sama flaga FMP `isFund=true`, ogólne
słowo „Trust” lub sama wzmianka o akcjach w opisie emitenta nie przesądzają
rozbieżności. Takie zdarzenia pozostają widoczne jako wymagające weryfikacji.
Rozstrzygnięcie ma charakter analityczny i nie wprowadza reguły wykluczenia
do katalogu.

Dla brakujących tickerów analityka rozróżnia możliwy wariant symbolu, ślad
przy innej giełdzie i brak śladu w raporcie. Osobno analizuje tickery obecne,
ale bez użytecznego dopasowania, np. z niejednoznacznym aliasem lub flagami.
Raport wejściowy zawiera rozbieżności i nie stanowi kopii pełnej odpowiedzi
FMP. Ślady pomagają ustalić kolejność ręcznej weryfikacji. Przyczyna
nieobecności, przeniesienie notowania i brak pokrycia dostawcy wymagają
odrębnego potwierdzenia. Żaden brak nie zostaje automatycznie rozstrzygnięty.

## Kontrolowana weryfikacja próbki w Starterze

W katalogu z kodem otwórz PowerShell i najpierw sprawdź liczebność próby.
Tryb planowania nie odczytuje DPAPI i nie wykonuje zapytań.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\paumotu_verify.py
```

Skrypt czyta istniejący prywatny plik `paumotu_universe_resolution.json`.
Dla NASDAQ, NYSE i NYSE American wybiera po maksymalnie dwie brakujące
akcje zwykłe i dwie akcje z konfliktem flagi funduszu, a do kontroli po
jednej brakującej akcji uprzywilejowanej. W obrębie grupy wybór jest
deterministyczny według tickera. Brak kandydatów danego typu jest widoczny
w planie. Jeżeli w danej giełdzie nie ma kandydatów z wymienionych grup,
skrypt wybiera dostępny nierozstrzygnięty przypadek rezerwowy.
Wynik próby nie opisuje częstości przyczyn w całym katalogu.

Jeśli akceptujesz pokazany plan, uruchom poniższe polecenie i po wyświetleniu
pytania wpisz `TAK`. Działa tylko w interaktywnym terminalu Windows poza CI.

```powershell
& $python -B .\paumotu_verify.py --live
```

Używany jest dotychczasowy klucz DPAPI. Na instrument przypada maksymalnie
jedna próba profilu i jedna próba rachunku kwartalnego. Limit wynosi
**30 prób HTTP na przebieg, bez ponowień**. HTTP 401 lub 429 wstrzymuje
dalsze próby. [Profil Stable](https://site.financialmodelingprep.com/developer/docs/stable/profile-symbol) · [Rachunek wyników Stable](https://site.financialmodelingprep.com/developer/docs/stable/income-statement)

Polskie podsumowanie w terminalu podaje wyłącznie liczniki. Szczegóły
zapisują się atomowo w prywatnym pliku
`%LOCALAPPDATA%\DzikiRadar\dane\paumotu_universe_verification.json`.
Lokalny plik łączy ticker i wcześniejszą przyczynę z kodem HTTP, wynikiem
porównania symbolu i giełdy, flagami typu i informacją o dostępności
kwartału z przychodem. Pomija treść odpowiedzi i wartości finansowe.

- Profil aktywnego instrumentu z pasującym symbolem i giełdą może wskazać
  różnicę między zakresem wcześniejszego screenera a dzisiejszym profilem.
  Zmiany w czasie i sposób zapisu symbolu pozostają możliwymi czynnikami.
- Zgodność lub różnica flagi funduszu mówi o polu FMP. Sama w sobie nie
  dowodzi typu prawnego ani nie zmienia decyzji katalogowej.
- HTTP 402 i 403 są sygnałami odmowy dostępu. Przyczynę konkretnego
  ograniczenia trzeba potwierdzić z dostawcą. Pusta odpowiedź lub brak pola
  przychodów oznaczają brak użytecznej odpowiedzi dla tej próby.
- Próba nie aktualizuje zasad kompletności, nie zmienia katalogu
  i nie wyklucza automatycznie żadnego instrumentu.

## Odzyskiwanie brakujących akcji zwykłych

Otwórz PowerShell w katalogu z pobranym kodem. Pierwsze uruchomienie jest
offline. Wykorzysta istniejącą analizę rozbieżności oraz zgodne zapisane
wyniki etapu 2.3, jeśli są dostępne.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\paumotu_recovery.py
```

Skrypt wybiera wyłącznie akcje zwykłe z przyczyną
`reference_ticker_absent_from_fmp`. Zachowuje klasy i rozróżnia giełdy.
Wynik etapu 2.3 jest używany, gdy pochodzi z ostatnich 7 dni, ma tę samą
datę raportu źródłowego i jednoznacznie pasuje do giełdy, symbolu i rodzaju
rozbieżności. Jeśli zapisano tylko jeden z dwóch sprawdzonych endpointów,
do pobrania pozostaje drugi. Zmiana daty lub listy kandydatów oznacza nowy
zestaw postępu.

Aby pobrać kolejną partię, użyj poniższego polecenia i wpisz `TAK`
w interaktywnym terminalu Windows:

```powershell
& $python -B .\paumotu_recovery.py --live --max-attempts 30
```

Limit wynosi 1–30 prób HTTP na uruchomienie. Program nie ponawia zapytań
w tej samej partii. Zatrzymuje się po HTTP 401 lub 429. Zapamiętuje każdy
zapisany wynik endpointu, a kolejne uruchomienie wznawia pracę od
oczekujących sprawdzeń. Przerwanie zanim odpowiedź zostanie zapisana może
spowodować ponowne wykonanie tej jednej niezapisanej próby. Program
korzysta z istniejącego zapisu DPAPI tylko po zgodzie na pobranie.
Dla wszystkich uruchomień raport terminalowy pokazuje zagregowane liczniki.

W `%LOCALAPPDATA%\DzikiRadar\dane` powstają dwa prywatne pliki:

- `paumotu_recovery_progress.json` zawiera postęp, daty i statusy profilu
  oraz rachunku kwartalnego dla każdego instrumentu. Aktualizuje się
  atomowo po każdym sprawdzeniu.
- `paumotu_recovered_candidates.json` zawiera oddzielną listę odzyskanych
  kandydatów, pochodzenie i datę weryfikacji. Po przerwaniu można go
  odtworzyć z postępu przez uruchomienie offline.

Odzyskanie wymaga zgodności symbolu i giełdy, aktywnego profilu,
jednoznacznych flag wykluczających ETF, fundusz i ADR oraz dostępnego
kwartału z przychodem. Pozostałe statusy rozróżniają notowanie nieaktywne,
niejednoznaczne, niedostępne w danej próbie i oczekujące. HTTP 402 lub pusta
odpowiedź nie wykluczają instrumentu trwale. Po zakończeniu bieżących
sprawdzeń można świadomie wrócić do niejednoznacznych i niedostępnych
przypadków za pomocą `--live --retry-unresolved`. Program zachowa
użyteczne wyniki endpointów, a ponowne sprawdzenie obejmie te problematyczne.

Główny katalog i zasady jego kompletności pozostają bez zmian. Pliki
odzyskiwania nie zawierają wartości finansowych ani klucza. Zachowaj je
w prywatnym katalogu.

## Etap 2.5 — integracja odzyskanych akcji

Integracja działa offline i korzysta z istniejących plików
`paumotu_universe_resolution.json`, `paumotu_recovery_progress.json`
oraz `paumotu_recovered_candidates.json` w lokalnym katalogu
`%LOCALAPPDATA%\DzikiRadar\dane`. Sprawdza zgodność listy kandydatów,
postępu i eksportu odzyskanych akcji. Plik `paumotu_universe.json`,
jeśli istnieje, służy jako baza tylko do odczytu. Integracja nie potrzebuje
klucza API.

1. Pobierz i rozpakuj aktualny kod gałęzi `radar-1-4-test`.
   W folderze z plikiem `paumotu_integration.py` wpisz w pasku adresu
   Eksploratora `powershell` i naciśnij Enter.
2. Uruchom podgląd. Wyświetli zbiorcze liczby i nie zapisze plików.

   ```powershell
   $python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
   & $python -B .\paumotu_integration.py
   ```

3. Jeśli podgląd jest zgodny z oczekiwaniami, uruchom zapis i potwierdź
   go wpisując `TAK`.

   ```powershell
   & $python -B .\paumotu_integration.py --apply
   ```

Jeśli podgląd zgłasza brak katalogu bazowego, liczby z wcześniejszej
diagnostyki nie pozwalają odtworzyć pełnej listy uzgodnionych spółek.
Możesz zapisać osobny katalog roboczy zawierający tylko odzyskane akcje
bez konfliktów. Flaga poniżej wymaga tego samego potwierdzenia `TAK`.

```powershell
& $python -B .\paumotu_integration.py --apply --allow-recovered-only
```

Wynik znajdziesz jako `paumotu_universe_working.json` w katalogu danych.
Przed zmianą istniejącego katalogu roboczego program zapisuje jego
poprzednią wersję w `paumotu_universe_working.previous.json`. Każdy zapis
jest atomowy. Aby wrócić do poprzedniego wyniku, zamknij narzędzia PAUMOTU,
zachowaj kopię bieżącego pliku i skopiuj plik `.previous.json` pod nazwę
`paumotu_universe_working.json`.

Prywatna sekcja `decisions` zawiera m.in. niedostępne notowania wraz ze
stanem ostatnich sprawdzeń i konfliktowe przypadki do weryfikacji.
Potwierdzone pozycje mają pochodzenie i datę weryfikacji. Kapitalizacja,
sektor, branża i kraj pozostają puste, jeśli etap odzyskiwania ich nie
ustalił. `coverage_complete` pozostaje `false`; zakres tej integracji
obejmuje kandydatów z etapu 2.4. Przechowuj oba pliki lokalnie.

## Etap 2.6 — katalog roboczy bez kompletnej bazy

Wcześniejszy plik diagnostyczny zawiera liczby i rozbieżności. Nie zawiera
rekordów wszystkich uzgodnionych spółek. Aby uzyskać te rekordy na Windows 10:

1. Pobierz i rozpakuj kod z aktualnej gałęzi `radar-1-4-test`.
   W folderze z `paumotu_integration.py` wpisz `powershell` w pasku
   adresu Eksploratora i naciśnij Enter.
2. Upewnij się, że pliki analizy, postępu i odzyskanych kandydatów z etapu 2.5
   nadal znajdują się w `%LOCALAPPDATA%\DzikiRadar\dane`. Uruchom:

   ```powershell
   $python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
   & $python -B .\paumotu_integration.py --refresh-working --max-attempts 30
   ```

3. Wpisz `TAK`, aby rozpocząć pobieranie przy użyciu istniejącego klucza DPAPI.
   Standardowo program wykonuje 5 prób HTTP. Wspólny limit 30 obejmuje pliki
   Nasdaq Trader, FMP i ponowienia. HTTP 401 lub 429 z FMP zatrzymuje dalsze
   pobieranie. Można wskazać aktualne lokalne pliki Nasdaq Trader opcją
   `--reference-dir`, opisaną w instrukcji pierwszego uruchomienia.
4. Sprawdź podsumowanie uzgodnień i decyzji dotyczących odzyskanych akcji.
   Wpisz ponownie `TAK`, aby zapisać `paumotu_universe_working.json`.
   Jeśli z którejś giełdy brakuje użytecznej odpowiedzi, zapis zostaje przerwany.
   Program zachowuje poprzednią migawkę roboczą w pliku `.previous.json`.
   Pliki wejściowe i reguły zapisu `paumotu_universe.json` pozostają bez zmian.

Odzyskana akcja może uzupełnić bieżącą listę, jeśli oba sprawdzenia mają
najwyżej 7 dni i bieżący katalog Nasdaq Trader potwierdza to samo notowanie,
klasę i aliasy, a screener nie zawiera tej pozycji. Jeżeli bieżący screener już
prawidłowo uzgodnił tę akcję, zostaje jeden wiersz z bieżącymi danymi.
Przeniesienia, niezgodne dane referencyjne i nieaktualne sprawdzenia pozostają
w decyzjach do dalszej weryfikacji. Wynik może zawierać mniej niż 21
odzyskanych wierszy dodanych do bieżących uzgodnień.

### Kontrakt lokalny dla ARGUSA

Czytnik może wymagać `document_type: "paumotu_working_universe"`
i `schema_version: 1`. `generated_at` to czas bieżącego pobrania w UTC.
Tablica `companies` zawiera uzgodnione i bezpiecznie odzyskane notowania.
Kluczem notowania jest para `exchange` i znormalizowane `listing_symbol`
(z zachowaniem separatora klasy zgodnie z normalizacją PAUMOTU).
`ticker` pozostaje symbolem do użycia w zapytaniach do dostawcy.
`share_type`, `share_class` i `share_series` rozróżniają instrumenty,
a brakujące pola opisowe i kapitalizacja mogą mieć wartość `null`.
Odzyskane wiersze mają `recovery_provenance`.

`coverage_complete` ma wartość `false` dla tego eksportu roboczego.
`coverage.exchanges` opisuje stan uzgodnień poszczególnych giełd przed
uzupełnieniem, `coverage.discrepancies` zawiera bieżące rozbieżności, a
`decisions` zawiera osobny stan każdego kandydata z odzyskiwania. Te sekcje
zawierają prywatne szczegóły. Do użycia jako lista notowań służy wyłącznie
`companies`. Dane potrzebne do dalszej analizy ARGUS powinien sprawdzać
niezależnie od obecności notowania na liście.
