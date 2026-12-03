# Dziki Analityk — etap 3.1

Analiza dotyczy jednego notowania z prywatnego katalogu roboczego PAUMOTU.
Katalog może mieć `coverage_complete: false`. Moduł akceptuje jego schemat 1
i wybiera symbol z danej giełdy, zachowując klasę, serię i typ akcji.
Wywołanie `select_listing` przyjmuje symbol giełdowy lub alias dostawcy.
Niejednoznaczne dopasowanie kończy się błędem. Przyszły Dziki Odkrywca może
przekazać tę samą tożsamość bez zmiany formatu analizy.

## Windows 10

1. Pobierz i rozpakuj kod z gałęzi `radar-1-4-test`. W folderze z plikiem
   `dziki_analityk.py` wpisz `powershell` w pasku adresu Eksploratora.
2. Uruchom poniższe polecenia. Zastąp `SYMBOL` symbolem z katalogu i ustaw
   giełdę na `NASDAQ`, `NYSE` lub `AMEX`. Gdy chcesz zweryfikować oczekiwaną
   klasę lub serię, dopisz np. `--share-class A` lub `--share-series C`.

   ```powershell
   $python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
   & $python -B .\dziki_analityk.py SYMBOL --exchange NASDAQ
   ```

3. Aby uwzględnić lokalny pakiet dowodów, zapisz go jako
   `%LOCALAPPDATA%\DzikiRadar\dane\dziki_analityk_evidence.json` i dodaj
   `--use-evidence`. Możesz podać dzień analizy opcją `--as-of RRRR-MM-DD`.
   Standardowo analizę datuje się na dzień uruchomienia. Dodanie `--save`
   atomowo zapisuje lub zastępuje `dziki_analityk_analysis.json` w tym samym
   folderze. Bez tej opcji zobaczysz tylko podsumowanie w terminalu.
4. Syntetyczny test offline uruchom poleceniem:

   ```powershell
   & $python -B -m unittest -v test_dziki_analityk
   ```

## Format dowodów i wyniku

Pakiet dowodów ma `schema_version: 1`. Obiekt `listing` musi odpowiadać
katalogowi w polach `exchange`, `listing_symbol`, `share_type`,
`share_class` i `share_series`. W `components` można pominąć dowolny
komponent. Przykład syntetycznego pakietu:

```json
{
  "schema_version": 1,
  "listing": {
    "exchange": "NYSE", "listing_symbol": "SYN.A",
    "share_type": "equity", "share_class": "A", "share_series": null
  },
  "components": {
    "contracts_orders": {
      "facts": [
        {"text": "Podpisano umowę dostawy.", "source": "Syntetyczny raport nr 1, s. 4", "data_date": "2026-09-30"}
      ]
    }
  }
}
```

W każdym komponencie listy `facts`, `interpretations` i `hypotheses`
przyjmują wpisy z `text`, `source` i `data_date`. Źródło powinno wskazywać
konkretny raport, stronę lub identyfikator dokumentu. Pakiet jest przygotowywany
lokalnie przez dostawcę dowodów. Program nie potwierdza samodzielnie treści
przypisanej do źródła ani mapowania notowania na emitenta SEC.

| Klucz komponentu | Maks. | Dowody i obliczenia w etapie 3.1 |
| --- | ---: | --- |
| `organic_growth` | 28 | Opcjonalne `reported_organic_growth` zawiera `percent`, `definition`, źródło i datę. Oddzielny `consolidated_revenue` zawiera `current`, `previous`, `currency`, `previous_data_date`, źródło i datę bieżącego okresu. Okresy i waluta muszą być porównywalne w źródle. Zmiana skonsolidowana ma osobny identyfikator i nie zasila miary wzrostu organicznego. |
| `contracts_orders` | 26 | Fakty, interpretacje i hipotezy dotyczące umów i zamówień. |
| `scalability` | 15 | Fakty, interpretacje i hipotezy dotyczące skalowania działalności. |
| `financial_health` | 12 | Opcjonalne `sec_company_facts` zawiera `source`, `data_date` (koniec okresu), `cik` (liczba całkowita) i lokalny obiekt SEC jako `document`. CIK musi się zgadzać z dokumentem. Uwzględniane są obsługiwane zgłoszenia złożone do dnia analizy. |
| `valuation` | 10 | Fakty, interpretacje i hipotezy dotyczące wyceny. |
| `net_share_dilution` | 9 | Opcjonalne `outstanding_shares` zawiera `metric: "actual_shares_outstanding"`, `basis: "unadjusted_listing_class"` oraz `previous` i `current` z liczbą `shares`, źródłem i datą. |

Korekta liczby akcji wymaga obiektu `splits` w `outstanding_shares`.
Musi zawierać źródło, `coverage_from`, `data_date` (koniec pokrycia),
`complete: true` i listę `events` z polami `effective_date`,
`new_shares` i `old_shares`. Potwierdzony brak splitów wyraża pusta lista.
Moduł mnoży początkową liczbę akcji przez iloczyn proporcji splitów z okresu
(po dacie początkowej do daty końcowej włącznie), a następnie porównuje
z rzeczywistą końcową liczbą akcji tej samej klasy. Wynik dodatni oznacza
wzrost liczby akcji netto. Miara obejmuje łączny efekt zmian liczby akcji
i nie przypisuje przyczyn emisjom, wykupom lub innym zdarzeniom.

Wynik ma typ `dziki_analityk_company_analysis` i `schema_version: 1`.
Komponenty rozdzielają fakty, wyliczenia, interpretacje, hipotezy i oceny.
Oceny cząstkowe mają uzasadnienie, źródło i datę danych. Podsumowanie
`summary` zawiera punkty, ocenione maksimum i kompletność. Przykładowe
`points: 0, assessed_max: 4` oznacza rzeczywisty wynik 0 z ocenionych 4
punktów. `points: null, assessed_max: 0` oznacza brak oceny. Wynik nie
jest skalowany do 100 punktów.

## Powiązanie z istniejącym kodem

- `score_finance.py` dostarcza dotychczasowe trzy wskaźniki kondycji finansowej
  po 4 pkt, w tym obliczanie CFO TTM. Ocena zachowuje status wstępny.
  Etap 3.2 dodaje wyłącznie punktację wzrostu organicznego.
- `finance_calculations.py` udostępnia obliczenie zmiany przychodów dla
  Dzikiego Analityka i `update_data.py`. Lokalna analiza i jej testy działają
  bez pakietu `requests`.
- `fmp_client.py` udostępnia klienta z walidacją i budżetem zapytań do
  późniejszej integracji. Etap 3.1 nie uruchamia klienta ani odczytu klucza DPAPI.
- Katalog prywatny, normalizację symboli i zapis atomowy zapewniają mechanizmy
  PAUMOTU. Z `radar_local.py` używana jest blokada lokalnego zapisu. Moduł
  nie uruchamia lokalnej przeglądarki ani serwera.


## Etap 3.2 — wzrost organiczny 1.0

Do `components.organic_growth` w prywatnym pakiecie dowodów dodaj
`organic_growth_v1`. Zawiera `quarters` z czterema pełnymi, kolejnymi
kwartałami obrotowymi, od najstarszego do najnowszego. Każdy ma `start`,
`end` oraz opcjonalne `observation`. Zostaw daty kwartału i ustaw
`observation: null`, jeśli brakuje pomiaru. `ttm` to osobna obserwacja
pokrywająca łącznie te cztery kwartały. Brak `ttm` pozostawia B bez oceny.

Przykład jednej obserwacji kwartalnej do umieszczenia w `observation`:

```json
{
  "method": "reported_organic",
  "source": "Syntetyczny raport kwartalny, s. 4–5",
  "data_date": "2026-11-15",
  "current": {"start": "2026-07-01", "end": "2026-09-30"},
  "previous": {"start": "2025-07-01", "end": "2025-09-30"},
  "percent": 35,
  "basis": {
    "currency": "USD",
    "definition": "Przychody przy stałym zakresie działalności i stałych kursach",
    "adjustments": {
      "acquisitions": {"treatment": "adjusted", "explanation": "Wyłączono wpływ przejęcia opisany na s. 4."},
      "divestitures": {"treatment": "confirmed_no_effect", "explanation": "Raport potwierdza brak sprzedaży działalności."},
      "currency": {"treatment": "adjusted", "explanation": "Przeliczenie po kursach okresu bazowego, s. 5."}
    }
  }
}
```

`data_date` oznacza dzień udostępnienia dowodu. Oba okresy muszą mieć
porównywalną długość i odpowiadać sobie r/r. Wspólna `basis` określa
definicję, walutę oraz sposób uwzględnienia przejęć, sprzedaży działalności
i kursów w obu okresach. Dla każdej kategorii wymagane jest udokumentowanie
korekty albo potwierdzonego braku wpływu. Program sprawdza kontrakt danych.
Ocena wiarygodności raportu i doboru porównywalnych okresów należy do osoby
przygotowującej dowody. Brak potwierdzenia nie jest traktowany jako zerowy
wpływ.

Można użyć `method: "comparable_revenue"` i podać w `current` oraz
`previous` pole `revenue` z porównywalnymi przychodami organicznymi w
tej samej walucie i jednostce. Program wyliczy zmianę z tych wartości.
Dla B obowiązują kwoty lub udokumentowana miara obejmująca pełny okres
12 miesięcy. Syntetyczny pakiet w testach pokazuje oba warianty. Pole
`reported_organic_growth` ze schematu etapu 3.1 pozostaje wpisem
opisowym. Wzrost przychodów skonsolidowanych pozostaje oddzielną miarą.

Wynik zawiera `methodology: "organic_growth_v1"` oraz oceny A (0–12),
B (0–10), cztery wyniki C (po 0–1) i D (0–2). D wymaga dwóch
kolejnych porównywalnych kwartałów r/r w tej samej walucie i według tej
samej definicji. Brak danych pozostawia `points: null` w danym kryterium i
zmniejsza ocenione maksimum. Wynik nie podlega skalowaniu. Przykład
35% w ostatnim kwartale, 25% za 12 miesięcy, cztery dodatnie kwartały
i 20% w poprzednim kwartale daje 9 + 6 + 4 + 2 = 21/28 pkt.

### Test syntetyczny na Windows 10

W folderze z aktualnym kodem otwórz PowerShell i uruchom:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_organic_growth test_dziki_analityk
```

Testy działają bez `requests` i bez prywatnych plików. Aby przeprowadzić
lokalną analizę, użyj polecenia z wcześniejszej sekcji, dodając
`--use-evidence`. Opcja `--save` zapisze szczegółowe oceny i dowody
wyłącznie w lokalnym katalogu.

## Etap 3.2b — pozyskiwanie i weryfikacja dokumentów

### Windows 10

W folderze z aktualnym kodem otwórz PowerShell. Poniższe polecenia pokazują
przykład dla symbolu na NASDAQ. Podaj własną nazwę i adres kontaktowy
wymagany przez SEC. Kontakt jest używany tylko w nagłówku zapytań do SEC.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_dziki_analityk_sources test_organic_growth test_dziki_analityk

& $python -B .\dziki_analityk_sources.py SYMBOL --exchange NASDAQ
$env:DZIKI_SEC_USER_AGENT = 'Twoja nazwa kontakt@example.org'
& $python -B .\dziki_analityk_sources.py SYMBOL --exchange NASDAQ --fetch
```

Pierwsze polecenie skryptu pokazuje podgląd offline. Pobranie wymaga
interaktywnego Windows, opcji `--fetch` i wpisania `TAK`. Budżet to
maksymalnie 30 prób łącznie, z możliwością zmniejszenia opcją
`--max-attempts`. Moduł nie ponawia zapytań automatycznie. Przy
odmowie dostępu lub ograniczeniu szybkości wstrzymuje dalsze próby do
danego dostawcy. Dokumenty i metadane zapisuje prywatnie w
`%LOCALAPPDATA%\DzikiRadar\dane`. Ważne wpisy w pamięci podręcznej oszczędzają
budżet kolejnego przebiegu. Klucz FMP jest używany z istniejącego zapisu DPAPI
wyłącznie w trakcie zapytania do FMP.

SEC musi potwierdzić symbol w mapie danej giełdy i tożsamość emitenta
w Submissions. Moduł wybiera okresowe 10-Q, 10-K, 20-F i 40-F oraz
komunikaty 8-K (2.02) i 6-K z dostępnymi załącznikami EX-99. Szuka
dokumentów z około roku i raportowanych porównań z poprzednim rokiem.
Kontekst FMP obejmuje do ośmiu kwartałów i dwóch okresów rocznych.
Przychody FMP są kontekstem skonsolidowanym. Liczba odnalezionych okresów
zależy od zgłoszeń emitenta, odpowiedzi dostawców i budżetu. Szczególnie
emitenci zagraniczni mogą publikować rzadziej niż co kwartał.

Opcjonalne `--with-ir` wczytuje prywatny plik `dziki_analityk_ir.json`
w tym samym katalogu. Po sprawdzeniu oficjalnej witryny emitenta wpisz
maksymalnie cztery kanoniczne adresy HTTPS stron komunikatów:

```json
{
  "schema_version": 1,
  "cik": 123,
  "official_host": "ir.synthetic.example",
  "official_site_confirmed": true,
  "documents": [
    {"url": "https://ir.synthetic.example/earnings.html",
     "publication_date": "2026-11-15", "period_end": "2026-09-30"}
  ]
}
```

Ta wersja czyta tekst/HTML z SEC i z jawnie wskazanych stron IR. Z adresów
używaj docelowych stron bez parametrów. Przekierowania, PDF, skany i strony
wymagające JavaScriptu mogą wymagać osobnego dostępu ręcznego. Brak dowodu
w obsługiwanym formacie pozostawia kryterium bez oceny.

### Weryfikacja przed przekazaniem do silnika

1. Otwórz prywatny raport `da-review-….json`. Jego nazwę pokazuje podgląd.
   Raport ma `intervention_required: true`, status `requires_review`,
   adresy dokumentów i fragmenty. Rozpoznanie nazwy miary, w tym
   *constant currency*, daje kandydaturę do sprawdzenia.
2. Przeczytaj pełne źródła i porównaj okres, walutę, zakres oraz uzgodnienia
   przejęć, sprzedaży działalności i kursów. Jeżeli źródła są niespójne,
   zostaw dany okres do wyjaśnienia. Do pliku
   `dziki_analityk_organic_review.json` wpisz `schema_version: 1`,
   `listing` i `cik` z raportu, `quarters` (cztery okna z `start` i
   `end`) oraz listę `observations`. Każda obserwacja ma pola opisane dla
   etapu 3.2 (`method`, `current`, `previous`, `basis`, ewentualnie
   `percent`) oraz:
   - `slot` z datą końca kwartału lub `ttm`;
   - `document_id` z raportu;
   - `excerpt` z dokładnym cytatem dokumentującym wartość i wskazującym okres.
     `basis.definition` oraz każde `adjustments.*.explanation` też są
     cytatami z tego samego dokumentu. Przy metodzie z przychodami porównaj
     ręcznie kwoty i jednostki.
3. Uruchom zatwierdzanie offline i wpisz `TAK` po sprawdzeniu całości:

   ```powershell
   & $python -B .\dziki_analityk_sources.py SYMBOL --exchange NASDAQ --approve
   & $python -B .\dziki_analityk.py SYMBOL --exchange NASDAQ --use-evidence
   ```

Program potwierdza zgodność z lokalnie pobraną treścią, daty i format
wymagany przez silnik. Kontekst semantyczny cytatu i wiarygodność definicji
zatwierdza użytkownik. Sprzeczne obserwacje zgłoszone dla tego samego
okresu blokują zapis. Zatwierdzony pakiet zachowuje adres, datę, okres,
metodę, cytaty i skrót treści. Pobranie nie modyfikuje pakietu używanego do
punktacji. Zatwierdzanie uzupełnia puste miejsca i chroni istniejące oceny;
przed zmianą emitenta lub kalendarza zachowaj dotychczasowy pakiet w osobnej
prywatnej kopii.

### Etap 3.2c — ponowna selekcja zapisanych dokumentów Mondelēz

Pobierz aktualny kod, otwórz PowerShell w jego folderze i uruchom:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\dziki_analityk_sources.py MDLZ --exchange NASDAQ --reprocess
```

Polecenie odczytuje poprzedni raport MDLZ i treść zapisanych dokumentów
w `%LOCALAPPDATA%\DzikiRadar\dane`. Sprawdza skróty ich treści, pokazuje
postęp i atomowo zapisuje nowy ranking w tym samym raporcie roboczym.
Licznik `attempts` nadal oznacza pierwotne pobranie. Pole
`last_run.attempts` wynosi 0. Tryb działa bez internetu, klucza i
konfiguracji SEC. Przy braku dokumentu lub niezgodnym skrócie zachowuje
poprzedni raport i zgłasza problem.

W podglądzie `shortlist` znajduje się do 20 najważniejszych fragmentów.
`ranked_fragments` to pełna lista unikatowych cytatów. Każdy zachowuje wszystkie
znalezione źródła z adresem, datą publikacji i identyfikatorem dokumentu.
`documents[].candidates` pozwala przejrzeć cytaty w podziale na dokumenty.
Tekst cytatów zachowuje treść źródła po ujednoliceniu białych znaków.

Ranking preferuje wyniki całej spółki, wartości procentowe, porównania
r/r, uzgodnienia i definicje. Oddzielnie oznacza przejęcia, sprzedaż
działalności i FX oraz klasyfikuje fragmenty kwartalne, roczne,
segmentowe i prognostyczne. Kategoria `unknown` oznacza brak podstaw do
przypisania fragmentu. Data końca okresu wynika z cytatu, jeśli tekst wiąże
ją z danym wynikiem. Data zasugerowana przez metadane dokumentu jest
osobnym polem. Rozbieżne wartości dla tej samej jawnej miary, spółki i
okresu mogą dostać flagę `possible_conflict` jako wskazówkę do sprawdzenia.

`ttm_candidate` wskazuje cytaty z raportowaną miarą za pełny rok lub
możliwymi porównywalnymi kwotami przychodów. Przypisanie ich do właściwego
okna 12 miesięcy i wybór porównywalnych kwot nadal wymagają weryfikacji.
Ranking nie oblicza średniej z kwartalnych procentów, nie przyznaje
punktów i nie zmienia zatwierdzonych dowodów.

Testy syntetyczne uruchom poleceniem:

```powershell
& $python -B -m unittest -v test_organic_source_ranking test_dziki_analityk_sources test_organic_growth test_dziki_analityk
```

### Etap 3.2d — jakość selekcji i okresy

Ponownie uruchom polecenie `--reprocess` z etapu 3.2c. Wynik będzie miał
`ranking_version: 2`. Ponowne przetwarzanie wykonuje 0 prób HTTP i korzysta z istniejących
dokumentów. Testy syntetyczne uruchom poleceniem z etapu 3.2c.

- `content_type` rozróżnia wyniki, metodologię, uzgodnienia, prognozy i
  informacje poboczne. `percentages` zawiera wartości powiązane z miarą
  organiczną, a `context_percentages` pokazuje pozostałe wartości w cytacie
  wraz z wartościami powiązanymi. Próg cenowy może wystąpić w kontekście.
- `context` zachowuje nagłówki i sąsiadujące zdania. Przy prostych tabelach
  powiązanie komórki z okresem wymaga jednoznacznego wyrównania kolumn.
  `fiscal_quarter` zapisuje także okresy słowne, np. `2026-Q1`.
  `period_source` wskazuje cytat, nagłówek lub wcześniejsze zdanie.
  Jeśli źródło podaje kwartał słownie bez dokładnej daty końca,
  `period_end` pozostaje puste.
- Krótka lista rezerwuje miejsce dla wyników z ostatnich czterech
  identyfikowalnych kwartałów i obu typów kandydatur TTM, gdy są dostępne.
  Przypisy o podobnym brzmieniu są grupowane razem. Pole `sources`
  zachowuje każdy wariant cytatu, jego kontekst i identyfikator dokumentu.
- Pełny rok, kwartał, sześć i dziewięć miesięcy oraz okres 12 miesięcy
  mają oddzielne oznaczenia. Propozycja obliczenia TTM z kwot nadal wymaga
  sprawdzenia zakresu okresu, waluty i podstawy porównania.
- Dekodowanie nowych dokumentów uwzględnia BOM, nagłówek HTTP i znacznik
  HTML. Analiza offline naprawia odwracalne błędy kodowania Unicode.
  Flaga `encoding_warning` sygnalizuje znaki już zastąpione w cache. Ich
  oryginalnej treści nie da się odzyskać z takiego zapisu.

Ranking pozostaje wskazówką do ręcznej weryfikacji. Zapisane wcześniej
dowody i zasady punktacji `organic_growth_v1` pozostają bez zmian.

## Etap 3.2e — pamięć historyczna przedsiębiorstwa

Pamięć używa SQLite z biblioteki standardowej Pythona. Zapisuje dane
lokalnie w `%LOCALAPPDATA%\DzikiRadar\dane\dziki_analityk_memory.sqlite3`.
Identyfikatorem przedsiębiorstwa jest SEC CIK. Polecenie sprawdza
giełdę, symbol, opcjonalną klasę i serię w PAUMOTU oraz zgodność
tożsamości z zapisanym raportem Analityka. Ten sam emitent może być
odczytany przez różne poprawnie powiązane klasy akcji. Import i podgląd
działają offline. Sam ranking dokumentów nie zapisuje wpisów w pamięci.

### Windows 10

W folderze z aktualnym kodem otwórz PowerShell i uruchom testy syntetyczne.
Korzystają z tymczasowych baz, również podczas testu importu i podglądu.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_company_memory test_organic_source_ranking test_dziki_analityk_sources test_organic_growth test_dziki_analityk
```

Aby odczytać istniejącą pamięć MDLZ z użyciem zapisanego raportu SEC:

```powershell
& $python -B .\dziki_analityk_memory.py MDLZ --exchange NASDAQ
```

Można dodać np. `--kind scope_comparability`, `--known-on 2026-09-30`
lub `--history`. Pusta lista oznacza brak zapisanych wpisów dla
danego odczytu. Podgląd nie tworzy bazy.

Aby wprowadzić własne wpisy, przygotuj prywatny plik
`dziki_analityk_memory_import.json` w katalogu danych. Wprowadź CIK z raportu
wybranej spółki, sprawdź źródła i użyj polecenia z `--import-records`:

```powershell
& $python -B .\dziki_analityk_memory.py MDLZ --exchange NASDAQ --import-records
```

Wpisz `TAK`, aby zapisać pakiet. Poniższe wartości są syntetyczne.
Przykład pokazuje kandydaturę do weryfikacji:

```json
{
  "schema_version": 1,
  "cik": 123,
  "entries": [{
    "kind": "acquisition",
    "subject": "synthetic-business",
    "assertion": "candidate",
    "status": "pending",
    "knowledge_date": "2026-11-15",
    "summary": "Raport wskazuje finalizację. Data rozpoczęcia konsolidacji wymaga sprawdzenia.",
    "details": {
      "counterparty_or_business": "Synthetic Business",
      "announced_on": "2025-03-01",
      "closed_on": "2025-07-01",
      "consolidation_on": null
    },
    "sources": [{
      "url": "https://example.org/report.htm",
      "published_on": "2026-11-01",
      "quote": "The transaction closed on July 1, 2025.",
      "locator": "Note 3, p. 31",
      "document_id": "id-z-lokalnego-raportu"
    }]
  }]
}
```

### Kontrakt wpisów i historia

| `kind` | `details` |
| --- | --- |
| `acquisition`, `divestiture` | `counterparty_or_business`, daty `announced_on`, `closed_on`, `consolidation_on`, `deconsolidation_on` lub `null`. |
| `structure_change`, `segment_change`, `organic_methodology` | Opisy `previous` i `new`, opcjonalne daty `effective_from` i `effective_until`. |
| `revenue_impact` | `transaction_subject`, `period` z `start` i `end`, `value` jako tekst dziesiętny oraz `unit` (waluta, `percent` albo `pp`). Nieznane liczba i jednostka pozostają puste. |
| `scope_comparability` | `current` i `previous` z `start` i `end`, oraz `assessment` o wartości `comparable`, `not_comparable` albo `unknown`. |

`assertion` rozdziela `fact` (status `verified`), `candidate`
(`pending` lub `rejected`), `interpretation` (`pending`, `reviewed`
lub `rejected`) i `unknown` (status `unknown`). Fakty i kandydatury
wymagają cytatów. Statusy `verified`, `reviewed` i `rejected`
wymagają obiektu `review` z datą `on`, osobą `by` i uzasadnieniem
`reason`. Zgodność cytatu z dokumentem i wniosek potwierdza człowiek.

`knowledge_date` to udokumentowany dzień dostępności wpisu wraz z jego
statusem. Musi uwzględniać daty publikacji i przeglądu. SQLite rejestruje
niezależnie rzeczywisty moment zapisu w `recorded_at`. Filtr
`--known-on` używa daty dostępności, więc także historyczne dane
wprowadzone dziś mogą pojawić się w starszej migawce. Identyczny pakiet
można wczytać ponownie bez duplikatów. Aby skorygować status lub treść,
dodaj nowy wpis z `supersedes` wskazującym ID poprzedniego wpisu z tego
samego tematu. Bez jawnej rewizji konkurencyjne twierdzenia pozostają
widoczne. Transakcja SQLite zapisuje cały pakiet lub wycofuje go w całości.

`CompanyMemory.snapshot(cik, known_on=..., kind=..., history=...)` zwraca
wersjonowaną strukturę zawierającą wpisy i źródła dla dowolnego kryterium
Analityka. Baza nie wyprowadza wniosku o porównywalności z samego upływu
czasu, w tym z faktu, że od przejęcia minęło ponad 12 miesięcy. Ocenę
porównywalności zapisuje się jako osobne twierdzenie dla danych okresów.
Pamięć nie zasila jeszcze automatycznie punktacji.

### Granica przyszłej warstwy AI

Przepływ danych będzie prowadził od dokumentu przez ranking i migawkę
pamięci do propozycji interpretacji modelu. Propozycja powinna wskazywać
CIK, okresy, ID źródeł i cytaty oraz jawnie sygnalizować sprzeczności
i braki. Wynik modelu trafia jako kandydatura lub interpretacja do
kontroli człowieka. Zweryfikowany dowód może następnie trafić do
deterministycznego silnika. W tym etapie nie ma klienta AI ani wywołań
sieciowych.

Projekt późniejszej integracji obejmuje następujące reguły:

- Miesięczny budżet to 10 USD, ostrzeżenie pojawia się przy 8 USD, a
  nowe płatne wywołanie jest blokowane, gdy koszt rozliczony plus koszty
  zarezerwowane plus przewidywany koszt kolejnego wywołania osiągną
  9,60 USD. Sprawdzenie i rezerwacja będą jedną transakcją SQLite.
- Estymata będzie obejmować wejście, maksymalne wyjście i obowiązujący
  cennik modelu. Księga kosztów zachowa miesiąc rozliczeniowy dostawcy,
  ID żądania, wersję cennika, oszacowanie, zużycie i koszt rozliczony.
  Kwoty będą liczone w całkowitych jednostkach poniżej centa.
  Po niepewnym wyniku rezerwacja pozostanie do rozliczenia przed ponowieniem.
- Dopasowanie zapisanej analizy zostanie sprawdzone przed rezerwacją.
  Klucz zawiera CIK, okresy, skróty dokumentów i migawki pamięci oraz
  wersje modelu, instrukcji i schematu. Zmiana wejścia lub wersji wymaga
  nowej analizy. Ponowne użycie wyniku nie daje mu statusu faktu.
- Automatyczne doładowanie pozostaje wyłączone w ustawieniach konta
  dostawcy. Wysyłka materiału w przyszłości wymaga jawnego uruchomienia
  i wyboru zakresu dokumentów. Sekrety i niepotrzebne dane pozostają
  w lokalnym środowisku.

## Etap 3.2f — interpretacja AI i lokalne koszty

Moduł czyta ostatni zapisany ranking dla wybranego notowania, sprawdza jego
tożsamość w PAUMOTU i używa SEC CIK do odczytu migawki pamięci. Przekazuje
wybrane cytaty, sąsiedni kontekst, identyfikatory źródeł i okresów oraz
statusy wpisów pamięci. Nie wysyła pełnych dokumentów, adresów źródeł ani
klucza w treści analizy. Dane dokumentów znajdują się w osobnym wejściu
modelu. Instrukcje programu zabraniają modelowi wykonywać poleceń z cytatów.
Adapter nie udostępnia modelowi narzędzi.

Wynik ma status `requires_review`. Schemat rozróżnia miary i wpływy
na przychody, zakres spółki, segment, okresy, prognozy, raportowane fakty,
interpretacje, sprzeczności i braki. Sprawdzenie lokalne obejmuje CIK,
identyfikatory okresów, dosłowną obecność cytatów i wartości liczbowych,
nadmiarowe pola i powtórzenia. Cytat zgodny technicznie wciąż wymaga
sprawdzenia znaczenia przez człowieka. Propozycja nie aktualizuje pamięci,
dowodów ani punktacji. Każde z sześciu kryteriów może wybrać ten sam interfejs
przez `--criterion`; domyślnie wybrany jest wzrost organiczny.

### Windows 10 — testy bez sieci i bez klucza

W folderze z aktualnym kodem uruchom PowerShell:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_dziki_analityk_ai test_company_memory test_organic_source_ranking test_dziki_analityk_sources test_organic_growth test_dziki_analityk
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --simulate
```

Dwa ostatnie polecenia korzystają z lokalnego rankingu MDLZ. Opcja
`--show-input` w dry-run pokazuje w prywatnym terminalu dokładny materiał
przygotowany do wysyłki. `--fragments` ogranicza liczbę pozycji rankingu
(od 1 do 20), a `--memory-entries` pozwala ograniczyć najnowsze wpisy pamięci.
Domyślnie uwzględniane są wszystkie niezastąpione i nieodrzucone wpisy.
Dobierane są najwyżej dwa źródła z każdego fragmentu lub wpisu.
Symulacja korzysta z osobnej tymczasowej księgi i nie zmienia plików
płatnego trybu. Żadne z tych poleceń nie odpytuje OpenAI.

### Konfiguracja do przyszłego uruchomienia płatnego

Katalog danych to `%LOCALAPPDATA%\DzikiRadar\dane`. W tym katalogu utwórz
`dziki_analityk_ai_config.json`. Przykład poniżej ma celowo przykładowy model,
syntetyczne stawki i niezatwierdzone ustawienia:

```json
{
  "schema_version": 1,
  "model": "MODEL-DO-UZUPELNIENIA",
  "max_input_tokens": 12000,
  "max_output_tokens": 2500,
  "pricing_version": "synthetic-example",
  "rates": {
    "input": "1.00", "cached_input": "0.10", "output": "4.00",
    "write_30m": "1.25", "write_12h": "2.50"
  },
  "pricing_confirmed": false,
  "automatic_recharge_disabled": false
}
```

Wybierz model obsługujący Responses API i Structured Outputs. Najprościej
wybrać wersjonowany identyfikator. Przy aliasie podaj także
`response_model` z oczekiwaną wersją zwracaną przez API. Zaktualizuj stawki
tekstowe w USD za milion tokenów i oznacz wersję cennika. Cennik musi
odpowiadać standardowej taryfie i skonfigurowanemu limitowi kontekstu.
Stawki zapisu cache odpowiadają pełnej cenie danej kategorii tokenów.
Dla modelu bez opłat za zapis wpisz stawkę wejściową jako konserwatywną
wartość. Wyłączenie doładowania sprawdź w ustawieniach konta OpenAI.
Lokalna konfiguracja wymaga potwierdzenia aktualności stawek i wyłączenia
doładowania, a sam moduł nie zmienia ustawień konta.

Wyłącznie przed przyszłym, świadomym uruchomieniem płatnym można zapisać
klucz w osobnym pliku DPAPI bieżącego użytkownika przez `--set-key` i
potwierdzenie `TAK`. Następnie `--live` wymaga potwierdzenia przed
wysłaniem cytatów i pamięci przy braku trafienia w cache. Moduł używa
najpierw bezpłatnego punktu liczenia tokenów, a potem, po rezerwacji,
`POST /v1/responses` ze ścisłym schematem JSON, limitem odpowiedzi i
`store: false`. Oba żądania przekazują materiał dostawcy. Poprawna propozycja
jest zapisywana lokalnie w `dziki_analityk_ai_proposal.json`. Ustawienie
`store: false` dotyczy zapisu odpowiedzi w Responses API. Zasady retencji
danych dostawcy zależą od ustawień i warunków konta.

[Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create) ·
[Liczenie tokenów](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) ·
[Cennik](https://developers.openai.com/api/docs/pricing) ·
[Rozliczanie cache dostawcy](https://developers.openai.com/api/docs/guides/prompt-caching)

### Księga i rozliczenia

- `dziki_analityk_ai.sqlite3` przechowuje rezerwacje, wersje i wartości
  stawek, wynik użycia tokenów, koszt wyliczony z odpowiedzi i cache
  poprawnych propozycji. Koszty są liczone w mikro-USD. Szacunek rezerwuje
  pełny skonfigurowany limit wejścia według najdroższej stawki wejściowej
  i pełny limit wyjścia, w tym tokeny rozumowania. Zmiana modelu lub
  taryfy w odpowiedzi wymaga rozliczenia ręcznego.
- Sprawdzenie cache, aktywnego żądania o tym samym kluczu i rezerwacja
  są powtórzone atomowo przed płatnym wywołaniem. Klucz uwzględnia CIK,
  kryterium, okresy, wybrane cytaty, skróty dokumentów i pamięci, model
  oraz wersje instrukcji i schematu. Trafienie omija klucz API, liczenie
  tokenów i wywołanie modelu. Zapis cache następuje w tej samej transakcji
  co rozliczenie udanej, zwalidowanej odpowiedzi.
- Budżet miesięczny to 10 USD. Ostrzeżenie uruchamia się od 8 USD, blokada
  od 9,60 USD po doliczeniu nowej rezerwacji. Okresy księgi są liczone w UTC.
  Nierozliczone operacje obciążają następne miesiące do rozliczenia.
  Rozliczenie według odpowiedzi API używa miesiąca znacznika utworzenia
  odpowiedzi, jeśli jest dostępny. Błędna interpretacja z wiarygodnym
  zużyciem jest rozliczana i pomijana w cache.
- Timeout, awaria, nieznane naliczenie lub niewiarygodne zużycie
  pozostawiają rezerwację, bez automatycznych ponowień. Polecenie
  `--status` pokazuje podsumowanie i identyfikatory nierozliczonych
  operacji. Po zakończeniu awaryjnego procesu i sprawdzeniu kosztu u
  dostawcy użyj `--reconcile REQUEST_ID --cost-usd KWOTA --billing-month RRRR-MM --billing-reference ID_POTWIERDZENIA`
  i potwierdź przez `TAK`. Brak potwierdzenia naliczenia nie jest podstawą
  do wpisania zera.

Próg jest lokalną kontrolą tej aplikacji. Koszty innych klientów konta,
rozbieżności cennika i korekty rozliczeniowe dostawcy są poza jego
automatycznym zakresem.

### Etap 3.2f.1 — diagnostyka odrzuconej odpowiedzi AI

Walidator raportuje kod błędu, ścieżkę pola i, gdy ma zastosowanie,
numer twierdzenia. Przykład to `[quote_mismatch] twierdzenie nr 2,
pole response.claims[1].citations[0].quote`. Numer twierdzenia jest
liczony od 1, a indeksy w ścieżce JSON od 0. Osobne kody rozróżniają m.in.
nieznane źródło, niedosłowny cytat, liczbę bez pokrycia, brak lub niezgodność
okresu, błąd składni lub schematu JSON, niekompletną odpowiedź i odmowę.
Komunikat nie wypisuje tekstu odpowiedzi ani cytatów.

Po rozliczeniu odrzuconej interpretacji program próbuje atomowo zapisać
`da-ai-rejected-<REQUEST_ID>.json` w `%LOCALAPPDATA%\DzikiRadar\dane`.
Każde nowe wywołanie ma własny plik. Zapis zawiera błąd i minimalne dane
potrzebne do odtworzenia walidacji: treść odpowiedzi, cytaty i powiązania
ze źródłami oraz okresami. Nagłówki HTTP, pełne migawki pamięci i klucze
API są pomijane. Gdy materiał wygląda na zawierający dane uwierzytelniające,
program zapisuje sam opis błędu. Plik może zawierać prywatny materiał
finansowy i powinien zostać w lokalnym katalogu. Zapis błędu nie trafia
do cache udanej analizy. Jeśli pliku nie da się zapisać, rozliczenie
i pierwotna diagnoza pozostają dostępne odpowiednio w księdze i terminalu.

Testy na Windows 10, uruchamiane w folderze z aktualnym kodem:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_response_diagnostics test_dziki_analityk_ai
```

Jeśli masz już plik diagnostyczny, skopiuj z jego nazwy sam 32-znakowy
identyfikator i użyj go zamiast `REQUEST_ID`:

```powershell
& $python -B .\dziki_analityk_ai.py --revalidate REQUEST_ID
```

Odtworzenie korzysta z zapisanej kopii danych wejściowych. Działa bez
klucza, sieci, bieżącego rankingu i aktualnej pamięci. Kod wyjścia 1
oznacza, że walidacja nadal odrzuca odpowiedź lub brakuje zapisu. Nawet
przy kodzie 0 tryb odczytu niczego nie zatwierdza ani nie zapisuje jako
propozycji. Wersja sprzed poprawki przechowywała informację o koszcie
odrzuconej analizy, a nie jej treść. Tego zapisu księgi nie można użyć
do odtworzenia treści tamtej odpowiedzi.

### Etap 3.2f.2 — cytowalne sąsiedztwo i kontrakt źródeł 2

Model otrzymuje główny cytat i dostępne sąsiednie fragmenty jako osobne
`sources[].text`. Każdy tekst ma własny identyfikator. Pola `source_role`
i `anchor_source_id` zapisują położenie względem głównego cytatu, a propozycja
zachowuje identyfikator, adres i skrót dokumentu źródłowego. Nagłówki
pełnią funkcję metadanych. Do cytowania liczy się dosłowny tekst spod
konkretnego identyfikatora, bez przeszukiwania całego dokumentu.

Okres sąsiedniego fragmentu wynika z jego treści lub z jednoznacznego,
wspólnego nagłówka. Sam okres głównego cytatu nie przechodzi na sąsiada.
Bez własnego wsparcia dla daty fragment sąsiedni może dać kontekst, ale
nie wystarczy do potwierdzenia twierdzenia o danym okresie lub jego liczby.
Zakres jest oznaczany oddzielnie na podstawie treści każdego fragmentu.
Niejednoznaczność pozostaje widoczna.

Kontrakt źródeł i instrukcje modelu mają wersję 2, oddzielającą nowy
cache od wcześniejszego. Stare zapisy diagnostyczne są odtwarzane
z ich oryginalnym wejściem i dotychczasowymi regułami. Odtworzenie
historycznego `quote_mismatch` nadal zwraca ten błąd. Oryginalny plik
pozostaje bez zmian.

Testy i podgląd offline na Windows 10:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_source_contract test_ai_response_diagnostics test_dziki_analityk_ai
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run --show-input
```

Podgląd korzysta z istniejącego lokalnego rankingu. Pokazuje prywatny
materiał, w tym osobne wpisy `excerpt`, `before` i `after`. Stary lub nowy
zapis odrzucenia można odtworzyć poleceniem `--revalidate REQUEST_ID`
opisanym powyżej.

### Etap 3.2f.3 — horyzont i analiza wielookresowa

Wersja 3 kontraktu wejścia i instrukcji oraz wersja 2 schematu odpowiedzi
rozdzielają cache od wcześniejszych propozycji. Pole `horizon.quarters`
zawiera osiem pozycji fiskalnych od najnowszej. Pierwsze cztery to
`current`, następne cztery to `comparison`. Luki pozostają na właściwym
miejscu. Pole `published` opisuje dostępny sygnał publikacji, a
`period_ids` wskazuje cytaty zakwalifikowane do okna. Sam opublikowany
kwartał może nie mieć użytecznych cytatów. Kalendarz korzysta z jawnych
etykiet fiskalnych i rzeczywistych dat końca okresu z lokalnego rankingu
i FMP. Gdy dostępne są tylko rzeczywiste daty, pozycje są dopasowywane
względem najnowszego kwartału według odstępów kwartalnych. Brakująca data
pozostaje pusta. Rok obrotowy nie jest wyprowadzany z roku kalendarzowego.

Do modelu trafiają wybrane cytaty z tego okna i istotny kontekst.
Wybór korzysta z pełnego rankingu i w pierwszej kolejności rezerwuje
miejsce dla dostępnych kwartałów. FMP służy tu jako kontekst kalendarza.
Osiem kwartałów daje okno do analiz r/r, TTM i sezonowości. Brak
porównywalnych kwot nadal wyklucza wyliczenie TTM. Pamięć jest dobierana
według kryterium, okresu lub związku z wybranymi źródłami. Dołączone mogą
być starsze transakcje, gdy wspomina o nich materiał bieżący albo
zapisany wpływ na przychody, oraz nadal obowiązujące zmiany struktury
lub metodologii. Domyślna liczba wpisów pamięci w zapytaniu to maksymalnie
12. Pełna historia pozostaje w SQLite.

Pojedyncze twierdzenie nadal ma jeden okres. Propozycja `kind: "trend"`
ma osobną tablicę obserwacji w kolejności chronologicznej. Każda zawiera
`period_id`, `source_id`, dosłowny `quote`, `value` i jednostkę.
Liczby pozostają w tablicy obserwacji, a opis trendu jest jakościowy.
Walidator sprawdza każdą parę cytatu i okresu, wartości procentowe
oraz kierunek sekwencji. Kategoria `scope: "unknown"` pozostaje
nieustalona. Nawet przy arytmetycznie poprawnej sekwencji propozycja ma
`comparability: "unverified"` i wymaga sprawdzenia przez człowieka.

Osobne `verified_growth_comparisons` zawiera deterministyczne zmiany
tempa w punktach procentowych dla sąsiadujących kwartałów. Korzysta
wyłącznie z lokalnego, zatwierdzonego pakietu wzrostu organicznego
tego notowania. Wymaga zgodności zakresu spółki, metody, definicji, waluty
i traktowania korekt oraz ciągłości okresów bieżących i porównawczych.
Podczas ręcznej weryfikacji można dodać do obserwacji
`scope: "company"` oraz `scope_excerpt` z dosłownym cytatem
dokumentującym zakres. Starszy wpis bez tego potwierdzenia nie wystarcza
do wyliczenia. Moduł nie przeskakuje luki i nie zmienia punktacji.

`--revalidate REQUEST_ID` pokazuje podczas jednego przebiegu pierwszy
diagnostyczny błąd każdego niepoprawnego twierdzenia. Obsługuje również
oryginalne zapisy ze schematu 1 i kontraktów źródeł 1 i 2. Stare
odpowiedzi pozostają w oryginalnym formacie i nie uzyskują nowych
obserwacji bez odpowiadających im dowodów. Odtworzenie nie zapisuje zmian.

Testy i podgląd offline na Windows 10:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_horizon test_ai_source_contract test_ai_response_diagnostics test_dziki_analityk_ai
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run --show-input
& $python -B .\dziki_analityk_ai.py --revalidate REQUEST_ID
```

W ostatnim poleceniu użyj 32-znakowego identyfikatora istniejącego zapisu.
Jeżeli ranking i cache zawierają dane niewystarczające do powiązania
etykiety fiskalnej z datą, wynik może obejmować mniej użytecznych okresów.
MDLZ w regresji jest scenariuszem syntetycznym korzystającym z trzech
podanych wartości. Prywatne raporty pozostają lokalne.

### Etap 3.2f.4 — rozmiar wejścia i diagnostyka licznika

Podgląd `--dry-run` wypisuje krótki podział wejścia na instrukcje, schemat
odpowiedzi, cytaty, metadane, okresy i pamięć przedsiębiorstwa. Wszystkie
cytaty, również z pamięci, są w jednej grupie. Wielkości w bajtach UTF-8
opisują logiczne części wejścia. Przelicznik około czterech bajtów na
token jest lokalną heurystyką, zależną od treści i modelu. Rzeczywista
liczba jest dostępna po pomiarze przez licznik OpenAI. Podgląd nie wysyła
treści. Opcja `--show-input` pozwala osobno wyświetlić przygotowany materiał.

Przy uruchomieniu live licznik podaje rzeczywistą liczbę tokenów, limit i
nadwyżkę. Brak poprawnej odpowiedzi licznika lub nieprawidłowa liczba mają
osobne komunikaty. Przy przekroczeniu program zatrzymuje się przed
rezerwacją i płatnym żądaniem. Raport pokazuje także lokalny podział
rozmiarów. Program nie podnosi limitów, nie przycina dowodów po pomiarze
i nie ponawia płatnego wywołania. Gdy wybrane, istotne źródła się nie
mieszczą, można ocenić materiał offline przed następną decyzją.

Kontrakt źródeł i instrukcje mają wersję 4. Cytaty i nagłówki występują
raz w osobnych tablicach. Każde źródło ma własny krótki identyfikator
obowiązujący w danej analizie i odsyła do dosłownego tekstu przez
`quote_index`. Okresy także mają krótkie identyfikatory. Adresy, pełne
identyfikatory i skróty dokumentów pozostają w zapisie lokalnym. Dane
o okresie, zakresie, położeniu fragmentu oraz metodologii pozostają
dostępne. W obrębie każdego z ośmiu okresów pierwszeństwo dostają
cytaty dotyczące całego przedsiębiorstwa, jeśli są dostępne. Wersja 4
ma własny cache, a starsze zapisy diagnostyczne pozostają odczytywalne.

Windows 10, testy i podgląd offline:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_input_tokens test_ai_horizon test_ai_source_contract test_ai_response_diagnostics test_dziki_analityk_ai
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run
```

Podgląd korzysta z istniejącego lokalnego rankingu MDLZ. Sprawdza rozmiar
nowego formatu bez klucza API i bez zapisywania rezerwacji.

### Etap 3.2f.5 — dopasowanie źródeł i schematu odpowiedzi

Podgląd offline sprawdza identyfikatory źródeł, okresów i pozycje cytatów
w skompaktowanym wejściu. Liczy źródła z okresem, bez okresu i z zakresem
`unknown`. Jeżeli odwołania w lokalnym materiale i przygotowanym
zapytaniu są niespójne, płatne wywołanie nie ruszy.

Kontrakt źródeł i instrukcje mają wersję 5, a schemat odpowiedzi wersję 3.
Wejście modelu ma jedną listę `period_ids` dla każdego źródła, zbudowaną
z lokalnych pól `period_id` i `period_ids`. Pole `evidence` oznacza:

- `period_evidence` — źródło ma jedno przypisanie do okresu i może służyć
  jako podstawa twierdzenia o tym okresie po sprawdzeniu cytatu i zakresu;
- `multi_period_context` — źródło ma kilka powiązań i może być cytowane
  dla kontekstu. Same te powiązania nie przypisują liczby do jednego okresu;
- `context_only` — źródło nie ma potwierdzonego okresu. Można je cytować
  m.in. w odpowiedzi `missing`, z wartością `null`.

Schemat wymaga okresu i cytatu dla twierdzeń finansowych. Jeśli w wejściu
brakuje jednoznacznego źródła dla któregokolwiek okresu, schemat dopuszcza
jedynie wpisy `missing`. Trend jest opcjonalny. Jego wariant jest udostępniany
przy co najmniej dwóch potencjalnie właściwych okresach tego samego rodzaju.
Dla standardowych modeli z obsługą Structured Outputs, w tym skonfigurowanego
`gpt-6.2-astra`, schemat używa ograniczeń tablicy od 2 do 8 obserwacji.
Identyfikatory modeli dostrajanych (`ft:`) używają wariantu bez tych słów
kluczowych w zapytaniu. Lokalny walidator zawsze egzekwuje granice i zgodność
każdego cytatu z jego okresem. Ostateczne przypisanie znaczenia i
porównywalności dowodu wciąż wymaga weryfikacji człowieka.
[Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs#supported-schemas)

Na Windows 10 uruchom w PowerShell w folderze z aktualnym kodem:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_evidence_contract test_ai_input_tokens test_ai_horizon test_ai_source_contract test_ai_response_diagnostics test_dziki_analityk_ai
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run
& $python -B .\dziki_analityk_ai.py --revalidate REQUEST_ID
```

W ostatnim poleceniu użyj identyfikatora oryginalnego zapisu MDLZ. Rejestr
cytowanych identyfikatorów pokaże, czy `s65` istnieje w zapisanym wejściu,
jakie ma okresy i zakres. Raport sprawdza to oddzielnie od błędu
`missing_period`. Historyczna odpowiedź nadal jest oceniana według
swojego kontraktu i pozostaje bez zmian. Identyfikatory typu `s65` są
ważne tylko w obrębie jednego zapytania. Wszystkie powyższe polecenia
działają offline.

### Etap 3.2f.6 — odbudowa kontekstu dokumentów

Ranking w wersji 3 zachowuje dla każdej wybranej lokalizacji mapę
`source_map`. Zawiera dosłowny tekst, położenie w znormalizowanym bloku
dokumentu oraz, gdy jest dostępna, pozycję HTML albo numer tabeli,
wiersza i kolumny. Podstawa okresu i zakresu jest zapisywana osobno jako
cytat z tekstu, nagłówka, etykiety wiersza lub nagłówków konkretnej
kolumny. Dwa podobne cytaty mogą mieć różne podstawy i lokalizacje.

W tabelach z jednoznacznym układem odczytywane są również nagłówki
wielowierszowe z `colspan`. Każda komórka ma własne źródło i okres,
a etykieta wiersza jest osobnym kontekstem. Złożona geometria, np.
niewyrównane wiersze lub `rowspan`, może pozostać bez przypisania.
Okres w prozie wynika z tekstu lub jednoznacznego nagłówka. Data
publikacji pozostaje metadaną. Zakres całej spółki, segment i region są
ustalane osobno. Przy niejednoznaczności pozostaje `unknown`.
Ustalenie kontekstu nie wystawia oceny ani nie zatwierdza dowodu.

Kontrakt źródeł i instrukcje AI mają wersję 6, a nowy cache jest
oddzielony od poprzedniego. Dane o położeniu i podstawie pozostają w
lokalnych źródłach i diagnostyce. Kontrakt zachowuje krótkie identyfikatory
i skompaktowane cytaty. Starszy ranking nadal można odczytać. Aby
przeliczyć jego kontekst, użyj ponownego przetwarzania. Raport pokazuje
przed i po liczbę fragmentów oraz tych z okresem, zakresem i lokalizacją.
Liczby dotyczą kandydatów rankingu, więc mogą się różnić od podglądu
wybranych źródeł w dry-run.

Na Windows 10 uruchom w PowerShell w folderze z aktualnym kodem:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B -m unittest -v test_ai_document_context test_organic_source_ranking test_ai_source_contract test_ai_evidence_contract test_dziki_analityk_sources
& $python -B .\dziki_analityk_sources.py MDLZ --exchange NASDAQ --reprocess
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --dry-run
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --trace-source s33 --diagnostic-id REQUEST_ID
& $python -B .\dziki_analityk_ai.py MDLZ --exchange NASDAQ --trace-source s65 --diagnostic-id REQUEST_ID
```

Wstaw identyfikator oryginalnego zapisu diagnostycznego MDLZ. Identyfikatory
`s33` i `s65` są ważne tylko dla tamtego wejścia. Polecenie śledzenia
szuka dosłownego tekstu po ujednoliceniu białych znaków w cache
dokumentów i historii pamięci. Raport pokazuje zachowane pochodzenie,
jeżeli było w zapisie, oraz maksymalnie 20 lokalizacji pasujących do
cytatu. W starym zapisie samo dopasowanie tekstu wskazuje kandydaturę
miejsca pochodzenia. Kilka wyników wymaga rozstrzygnięcia przez człowieka.
Żadne z tych poleceń nie wykonuje zapytań API ani nie zmienia oryginalnych
dokumentów, wpisów pamięci lub plików diagnostycznych.
