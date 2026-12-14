# Odkrywca — identyfikacja emitentów (etap 2.7)

Odkrywca czyta lokalny `paumotu_universe_working.json` i grupuje
notowania NASDAQ, NYSE i NYSE American według udokumentowanej
tożsamości emitenta. Zapis zachowuje pełne rekordy notowań, w tym
symbole dostawcy, giełdy i klasy akcji. Podobieństwo nazwy lub symbolu
nie stanowi podstawy łączenia.

Program korzysta z istniejącej lokalnej mapy SEC, dopasowując symbol
i giełdę mechanizmem stosowanym przez Analityka. Czyta również zapisane
raporty z potwierdzonym CIK, jeśli odpowiadają dokładnej tożsamości
notowania. Mapa zachowuje datę zapisania w cache. Podgląd nie pobiera
nowszych danych. Jeśli lokalnych dowodów brakuje, notowanie trafia do
kolejki weryfikacyjnej. Sprzeczne identyfikatory pozostają widoczne,
nawet jeśli oba pochodzą z zapisanych źródeł.

## Windows 10 — podgląd i zapis

W folderze z aktualnym kodem otwórz PowerShell i uruchom:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_odkrywca_identity
& $python -B .\odkrywca_identity.py
& $python -B .\odkrywca_identity.py --apply
```

Podgląd wypisze wszystkie liczniki bez zapisów. Ostatnie polecenie
ponownie wyświetli podsumowanie i poprosi o `TAK`. Zapis przesunie
poprzednią migawkę do `odkrywca_issuers.previous.json` i atomowo zapisze
`odkrywca_issuers.json` w `%LOCALAPPDATA%\DzikiRadar\dane`. Pierwszy zapis
nie tworzy kopii. Niezmieniony wynik nie nadpisuje plików. Tryb nie wymaga
sieci ani klucza API i nie zmienia katalogu wejściowego.

Licznik konfliktów obejmuje nierozstrzygnięte notowania ze sprzecznym lub
niejednoznacznym dowodem. Podsumowanie oddziela pokrycie rynku z katalogu
od kompletności identyfikacji. Suma notowań w grupach i w kolejce odpowiada
liczbie notowań wejściowych. Ręczne wpisy bez odpowiednika mają osobny
licznik i nie dodają nowych notowań do katalogu.

## Ręcznie potwierdzone tożsamości

Opcjonalny prywatny plik `odkrywca_identity_review.json` zawiera
powiązania zweryfikowane przez człowieka. `listing` zawiera dokładne
pola tożsamości z katalogu. Dozwolone identyfikatory to
`sec:<CIK>`, `lei:<LEI>` i `local:<UUID-v4>`. Sprawdzenie formatu i sumy
kontrolnej LEI nie potwierdza jego właściciela. Zweryfikowaną podstawę
powiązania należy zapisać osobno wraz ze źródłem, datą i weryfikującym.
UUID można wygenerować lokalnie przez `[guid]::NewGuid()` w PowerShell.
Ten sam trwały UUID stosuje się ponownie wyłącznie dla tego samego
potwierdzonego emitenta.

Przykład syntetyczny:

```json
{
  "schema_version": 1,
  "links": [{
    "listing": {
      "exchange": "NYSE", "listing_symbol": "SYN.A", "share_type": "equity",
      "share_class": "A", "share_series": null
    },
    "identifiers": ["local:f5bee787-94e3-48b0-8d0d-b6796be33a30", "lei:5493001KJTIIGC8Y1R12"],
    "verified": true,
    "reviewed_on": "2026-12-03",
    "reviewed_by": "przykład syntetyczny",
    "source": "Identyfikator dokumentu z oficjalnego rejestru",
    "basis": "Dokument wiąże emitenta z giełdą, symbolem i klasą akcji."
  }]
}
```

Współistnienie identyfikatorów w udokumentowanej tożsamości pozwala np.
połączyć notowanie z CIK z notowaniem mającym potwierdzony LEI. Dwa różne
CIK, LEI lub ręcznie przypisane UUID w jednej grupie są konfliktem.
Jeśli podano potwierdzony UUID, jest kluczem emitenta nawet po dodaniu
CIK. Pozostałe identyfikatory są zachowane jako powiązania.

Format wyniku ma `document_type: "odkrywca_issuer_registry"` i
`schema_version: 1`. Zawiera pochodzenie katalogu, podsumowanie,
`issuers` z dowodami dla każdego notowania i `review_queue` z oryginalnymi
rekordami i przyczynami weryfikacji. Etap nie dodaje kryteriów przesiewu.

## Etap 2.8 — katalog użytkowy

Katalog wyznacza obszar poszukiwań Odkrywcy. Kategorie to **NASDAQ**,
**NYSE**, **NYSE American** i **Światowe wyjątki**. Kolejność na listach
jest alfabetyczna. W obrębie kategorii emitent ma jedną grupę, która
zachowuje wszystkie należące do niej notowania. Jeśli ten sam emitent
ma notowania w kilku kategoriach, zachowuje w nich wspólny identyfikator.
Liczniki kategorii nie służą do wyliczania liczby unikatowych emitentów
przez sumowanie. Nierozstrzygnięte pozycje są widoczne i mają filtr
`--review`. Podsumowanie pokazuje stan pokrycia katalogu bazowego.

### Odbiór offline na Windows 10

W folderze z kodem otwórz PowerShell i uruchom:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_odkrywca_catalogue test_odkrywca_identity
& $python -B .\odkrywca_catalogue.py
& $python -B .\odkrywca_catalogue.py list NASDAQ --page 2
& $python -B .\odkrywca_catalogue.py list NYSE --search "fragment nazwy"
& $python -B .\odkrywca_catalogue.py list AMEX --review
& $python -B .\odkrywca_catalogue.py list WORLD
```

Domyślnie strona obejmuje 20 grup lub nierozstrzygniętych pozycji.
`--page-size` pozwala wybrać od 1 do 100. Jeśli katalog został odświeżony
po zbudowaniu rejestru, uruchom ponownie etap 2.7 z `--apply`, aby
odczytać zgodną parę migawek.

### Światowe wyjątki

Przykład ręcznego dodania Quantum eMotion do kategorii **Światowe wyjątki**:

```powershell
& $python -B .\odkrywca_catalogue.py add --ticker QNC --exchange TSXV --name 'Quantum eMotion'
& $python -B .\odkrywca_catalogue.py list WORLD --search QNC
& $python -B .\odkrywca_catalogue.py edit ID_WPISU --name 'Quantum eMotion Corp.'
& $python -B .\odkrywca_catalogue.py remove ID_WPISU
```

Użyj identyfikatora wypisanego po dodaniu lub przy przeglądaniu listy.
Usunięcie wymaga wpisania `TAK`. Przykład QNC nie dodaje rekordu
automatycznie i nie potwierdza aktualności notowania u dostawcy danych.

Opcjonalne `--issuer` z `--basis` zapisuje ręcznie zweryfikowany CIK,
LEI lub lokalny identyfikator z etapu 2.7 oraz podstawę powiązania.
Jeżeli identyfikator występuje jako alias w rejestrze, wyjątek dołącza
do tego samego emitenta. Bez identyfikatora QNC i inne wyjątki pozostają
w kolejce weryfikacyjnej. Zmiana symbolu lub giełdy powiązanego wpisu
wymaga ponownego podania identyfikatora i podstawy. `edit --clear-issuer`
usuwa powiązanie i kieruje wpis do kolejki.

Wyjątki trafiają do `%LOCALAPPDATA%\DzikiRadar\dane\odkrywca_world_exceptions.json`.
Każda zmiana jest zapisywana atomowo, z kopią poprzedniej wersji w
`odkrywca_world_exceptions.previous.json`. Katalog notowań i rejestr
emitentów są używane tylko do odczytu.

## Etap 2.9 — przesiew offline

Odkrywca ocenia emitentów z lokalnego katalogu użytkowego etapu 2.8.
Wynik wskazuje kandydatów do dalszej analizy i nie stanowi rekomendacji
inwestycyjnej. Przesiew odczytuje zgodną parę
`paumotu_universe_working.json` i `odkrywca_issuers.json` oraz opcjonalny
plik światowych wyjątków. Wspólny identyfikator emitenta łączy jego
notowania ze wszystkich kategorii. Powiązane światowe wyjątki zachowują
zasady etapu 2.8, w tym dopasowanie przez alias rejestru. Nierozstrzygnięte
notowania pozostają w kolejce weryfikacyjnej wraz z przyczynami.

- **Szeroki** (`--mode broad`, domyślny) kwalifikuje wszystkich
  zidentyfikowanych emitentów dostępnych w katalogu.
- **Ukierunkowany** (`--mode targeted`) pozwala powtórzyć opcje
  `--sector` i `--industry`. Kwalifikacja wymaga przynajmniej jednej
  zgodnej klasyfikacji z wybranych sektorów lub branż. Porównanie całej
  etykiety pomija wielkość liter i nadmiarowe odstępy. Etykiety pochodzą
  z lokalnej migawki, np. `Healthcare` i `Biotechnology`.
- Emitent wypada poza zakres, gdy w każdym wybranym polu ma znaną,
  jednoznaczną klasyfikację spoza listy. Gdy nic się nie zgadza, a
  któreś wybrane pole jest puste, nieznane lub sprzeczne między
  notowaniami, emitent wymaga uzupełnienia danych. Jedna znana wartość
  na powiązanym notowaniu może wystarczyć, gdy inne notowania nie mają
  wartości w tym polu.

Przesiew odczytuje tylko zapisane pola `sector` i `industry`. Odzyskane
notowania oraz ręczne wyjątki mogą nie mieć klasyfikacji. Data migawki
katalogu określa czas powstania danych bazowych. Dokładna data pomiaru
poszczególnych klasyfikacji ani data zapisu światowych wyjątków nie są
dostępne w tych plikach. Raport zachowuje dostępne źródła i daty, w tym
datę lokalnej mapy SEC, jeśli podano ją w rejestrze. Brak wartości źródła
lub daty zapisuje jako `null`. W trybie ukierunkowanym uzasadnienia podają
pola i użyte wartości z oznaczeniem notowań.

Klasyfikacja działa bez zapytań sieciowych, kluczy API, progów finansowych
i usług AI. W przyszłości można przekazać wybrane etykiety jako kryteria
z Rotacji Kapitału po uzgodnieniu mapowania między jej kodami GICS a
etykietami lokalnego katalogu.

### Raport dla kolejki Analityka

Konsola pokazuje liczniki, kryteria oraz pochodzenie migawek. Opcja
`--details` pokazuje przyczyny przy każdym emitencie. JSON o typie
`odkrywca_screening` (wersja schematu 1) udostępnia pola `summary`,
`criteria`, `sources`, `issuers`, `candidate_queue` i `review_queue`.
`issuers` zawiera statusy `candidate`, `excluded` i `needs_data`, dowody
klasyfikacji oraz wszystkie dostępne rekordy notowań. `candidate_queue`
zawiera identyfikatory zakwalifikowanych emitentów i ewentualne podpowiedzi
symboli FMP z lokalnego katalogu bazowego. Przyszłe wzbogacanie danych
może wybrać notowanie z tego wyniku i użyć istniejącego klienta FMP z
limitem zapytań. Podpowiedź nie potwierdza bieżącej dostępności symbolu.

Podgląd jest tylko do odczytu. `--apply` wymaga wpisania `TAK` i zapisuje
raport atomowo w prywatnym katalogu `%LOCALAPPDATA%\DzikiRadar\dane` pod
nazwą `odkrywca_screening-<SHA256>.json`. SHA256 zależy od treści raportu,
więc ten sam wynik zachowuje dotychczasowy plik, a zmieniony wynik
otrzymuje osobną nazwę. Blokada zapisu działa między procesami. Katalog,
rejestr i światowe wyjątki służą wyłącznie jako dane wejściowe.

### Odbiór offline na Windows

Uruchom w PowerShell w katalogu zawierającym zmiany etapu 2.9.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_odkrywca_identity test_odkrywca_catalogue test_odkrywca_screening
& $python -B -m unittest discover -v
& $python -B .\odkrywca_screening.py
& $python -B .\odkrywca_screening.py --mode targeted --sector Healthcare
& $python -B .\odkrywca_screening.py --mode targeted --industry Biotechnology --details
& $python -B .\odkrywca_screening.py --mode targeted --industry Biotechnology --apply
```

Ostatnie polecenie wykonuje zapis tylko po wpisaniu `TAK`. Do regresji
JavaScript potrzebne są Node.js, Playwright i Chromium. Jeśli lokalna
instalacja Playwright ma już swoją przeglądarkę, pomiń ustawianie
`$env:CHROMIUM`. Poniższe polecenia wykorzystują istniejący Edge jako
przeglądarkę zgodną z Chromium, gdy Playwright nie ma własnej.

```powershell
$env:PYTHON = $python
$env:CHROMIUM = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
node --test .\test_sector_rotation_ui.js
```

Weryfikacja etapu 2.9 na Linuksie objęła 264 przypadki Python (263 zaliczone
oraz 1 pominięty test DPAPI dostępny na Windows) i 7 zaliczonych testów
JavaScript w Chromium. Przesiew sprawdzono na danych syntetycznych.
Odbiór na lokalnych migawkach Windows i test rzeczywistego DPAPI pozostają
do wykonania. Pokrycie katalogu i identyfikacja notowań pozostają niepełne.

## Zakładka Odkrywca w Radarze

W lokalnym Radarze kliknij **Odkrywca** obok **Rotacji kapitału**.
Wybierz zapisany plik `odkrywca_screening-….json` z folderu
`%LOCALAPPDATA%\DzikiRadar\dane`. Wyszukaj spółkę po nazwie lub symbolu,
np. `TXG`, i rozwiń wiersz, aby zobaczyć notowania oraz uzasadnienie.
Raport jest odczytywany przez przeglądarkę bez wysyłania pliku.

Na Windows uruchom `Install-Radar.cmd` z rozpakowanej paczki.
Instalator dodaje skrót **Dziki Odkrywca** na pulpicie. Zakładkę można
również otworzyć przez stronę główną Radaru.

### Odświeżanie i ranking marży

W zakładce wybierz sektor lub branżę, wpisz etykietę z katalogu oraz limit
łącznej liczby prób HTTP, a następnie kliknij **Odśwież i przesiej**.
Do uruchomienia na Windows użyj zaktualizowanego folderu z całym kodem i
istniejącego klucza FMP zabezpieczonego przez DPAPI:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\radar_local.py discovery
```

Polecenie lub plik `Otworz-Odkrywce.cmd` otwiera zakładkę bezpośrednio.
Zostaw okno poleceń otwarte na czas pracy.
Katalog z bieżącego pobrania jest uzgadniany z Nasdaq Trader w pamięci, a
identyfikacja emitentów wykorzystuje lokalne dowody. Jedna próba pobrania
dwóch kwartałów przypada na kandydata z jednoznacznym symbolem FMP.
Przerwa 0,3 s między próbami pobrania sprawozdań zostawia zapas wobec
limitu planu Starter. Pełny przebieg może potrwać kilka minut. Gdy
budżet jest zbyt mały, ranking obejmuje tylko sprawdzone spółki, a
pozostałe mają osobny powód. Kolejność pobierania wynika z identyfikatora,
więc częściowy ranking nie ocenia całej branży.

Ranking porównuje marże operacyjne w punktach procentowych. Daty końca
obu kwartałów, przychody, wynik operacyjny i dostępny link do sprawozdania
widać po rozwinięciu wyniku. **Pobierz raport JSON** zapisuje kopię przez
przeglądarkę. Można ją ponownie otworzyć w zakładce. Aktualizacja
katalogu i rejestru dla tego przesiewu nie zapisuje lokalnych migawek.
