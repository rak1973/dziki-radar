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
