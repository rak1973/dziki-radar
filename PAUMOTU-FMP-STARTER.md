# PAUMOTU — rozpoznanie FMP Stable

Stan dokumentacji na 1 grudnia 2026 r. Tabela opisuje deklarowany dostęp w planach FMP. Faktycznego dostępu konta Starter do endpointów spółek jeszcze nie sprawdzono. Wcześniejszy test ETF-ów dotyczył innego endpointu.

## Dostępność według dokumentacji

| Obszar | Starter | Premium | Ultimate | Co sprawdzić lokalnie |
|---|---|---|---|---|
| Uniwersum giełd i spółek | `stock-list` i `company-screener` dla giełd USA. Słowniki giełd, sektorów i branż są dostępne. | Lista i screener dla USA, Wielkiej Brytanii i Kanady. | Lista i screener globalne. | Kody NASDAQ, NYSE i NYSE American. W zapytaniu testujemy alias `AMEX`. Sprawdzić kompletność oddzielnie od wyniku próby. |
| Filtry i kapitalizacja | Screener z polami sektora, branży i kapitalizacji. `market-capitalization`, wariant zbiorczy `market-capitalization-batch` i historia dla USA. | Te same rodzaje danych dla USA, Wielkiej Brytanii i Kanady. | Globalnie. | Łączne działanie filtrów, wartości graniczne, limit rekordów, zasady dzielenia rynku i rozmiar paczki kapitalizacji. |
| Przychody roczne i kwartalne | `income-statement` dla USA. API dokumentuje okresy `annual` i `quarter`. Osobne sprawozdania TTM są poza Starter. | Rachunek wyników dla USA, Wielkiej Brytanii i Kanady. | Globalnie, w tym osobne sprawozdania TTM. | Minimum 2 raporty roczne i 5 kwartalnych dla próbki. Głębokość historii, walutę i ciągłość sprawdzić także na mniejszych emitentach. |
| Dynamika przychodów | `income-statement-growth` dla USA. | USA, Wielka Brytania i Kanada. | Globalnie. | Oba okresy, kompletność `growthRevenue` i zgodność okresu porównania z własnym obliczeniem. |
| Marże, zadłużenie i gotówka | Rachunek wyników i bilans dla USA. `ratios` ograniczone do rocznych, osobny `ratios-ttm` dostępny. Marże kwartalne można wyprowadzić z rachunku wyników. | USA, Wielka Brytania i Kanada. Roczne ograniczenie `ratios` z tabeli Starter nie występuje. | Globalnie. | Marże roczne i pola bilansu kwartalnego, w tym gotówka oraz dług. Sprawdzić różnice definicji między typami emitentów. |
| Akcje i rozwodnienie | `shares-float`, średnia ważona podstawowa i rozwodniona z rachunku wyników oraz `splits` dla USA. | USA, Wielka Brytania i Kanada. | Globalnie. | Pokrycie pól, historia i podstawa korekty splitów. Float, stan na konkretną datę i średnie ważone to trzy osobne miary. |
| Finansowe endpointy bulk | Brak. | Brak. | Dostępne m.in. dla rachunku wyników i bilansu. | Na Starter oprzeć estymację o wywołania per spółka. |

FMP podaje ogólne limity 300/750/3000 wywołań na minutę odpowiednio dla Starter/Premium/Ultimate. Limity transferu w ruchomym oknie 30 dni to 20/50/150 GB. Zakres historyczny i limity odpowiedzi zależą od endpointu, a uprawnienie do endpointu nie gwarantuje obecności każdego symbolu i pola. [Porównanie planów FMP](https://site.financialmodelingprep.com/pricing-plans)

[Indeks endpointów Stable](https://site.financialmodelingprep.com/developer/docs) · [Screener](https://site.financialmodelingprep.com/developer/docs/stable/search-company-screener) · [Rachunek wyników](https://site.financialmodelingprep.com/developer/docs/stable/income-statement) · [Dynamika](https://site.financialmodelingprep.com/developer/docs/stable/income-statement-growth) · [Bilans](https://site.financialmodelingprep.com/developer/docs/stable/balance-sheet-statement)

## Jednorazowe sprawdzenie konta Starter

Otwórz PowerShell w katalogu pobranego kodu zawierającym `paumotu_probe.py`. Na tym samym koncie Windows, na którym zapisano klucz przez funkcję aktualizacji Radaru, wykonaj:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'DzikiRadar\python\Scripts\python.exe'
& $python -B .\paumotu_probe.py --live
```

Program korzysta z istniejącego pliku `%LOCALAPPDATA%\DzikiRadar\fmp-key.dpapi`. Wymaga jawnego `--live` i interaktywnego terminala Windows, a tryb CI blokuje. Przy braku zapisanego klucza kończy pracę przed wywołaniem API. Nie zmienia pliku DPAPI i nie tworzy raportu na dysku.

Budżet to 15 prób HTTP w jednym przebiegu, po jednej na pozycję i bez ponowień. Próby sprawdzają katalog giełd i symboli, screener trzech giełd, wspólny filtr sektora, branży i kapitalizacji, kapitalizację zbiorczą, przychody i dynamikę w obu okresach, bilans kwartalny na NYSE American, marże roczne na NYSE, akcje w obrocie i splity. AAPL, KO, UEC i NVDA są próbkami technicznymi. Raport pokazuje status, liczbę rekordów, liczbę użytecznych rekordów, liczniki pól liczbowych i ewentualny kod HTTP. Przy 401 lub 429 kolejne pozycje są pomijane. `partial` może oznaczać brak pola, inny okres albo brak oczekiwanej giełdy lub symbolu. `empty` oznacza pustą odpowiedź. Skrypt nie pokazuje wartości finansowych, treści odpowiedzi ani pełnych adresów HTTP.

## Propozycja dwustopniowego przesiewania

1. **Uniwersum i tani filtr.** Pobierz listę aktywnych instrumentów dla trzech giełd. Zachowaj dokładną giełdę notowania, rozróżnij klasy akcji i odfiltruj ETF-y, fundusze oraz instrumenty niebędące akcjami według przyjętej definicji. Użyj kapitalizacji i klasyfikacji sektora lub branży do ograniczenia próby. Zachowaj także listę braków i sprawdź pokrycie wobec niezależnych list giełdowych. **3 wywołania screenera** to dolna granica przy kompletnych odpowiedziach po jednej na giełdę. Przy ograniczeniach odpowiedzi szacunek roboczy to **12–60 wywołań**, np. po podziale na rozłączne zakresy kapitalizacji. Rzeczywisty koszt zależy od limitu wyników, pokrycia i filtrów. Granice przedziałów oraz firmy bez kapitalizacji wymagają jawnej kontroli, by uniknąć luk.
2. **Fundamenty dla kandydatów.** Dla każdego z `N` kandydatów pobierz rachunek roczny, kwartalny i najnowszy użyteczny bilans. To **3 × N zapytań**, czyli **150 dla 50 spółek**. Z tego wylicz wzrost raportowany rok do roku, marże oraz porównaj zadłużenie i gotówkę. Dla `K` finalistów dołóż po potrzebie cash flow, stan akcji i historię splitów: **do 3 × K dodatkowych zapytań**, czyli do **30 dla 10 finalistów**. Przy 50 kandydatach, 10 finalistach i podziale screenera przykładowy przebieg to **162–240 prób** przed ponowieniami i dodatkowymi uzgodnieniami pokrycia. Buforuj wyniki lokalnie według emitenta, klasy akcji i okresu. Przy kolejnych uruchomieniach pobieraj brakujące lub zmienione okresy, stosuj wspólny budżet oraz wstrzymanie po 429.

Porównuj te same kwartały w kolejnych latach obrotowych, tę samą walutę i zakres konsolidacji. Gdy baza jest zerowa lub okresy są nieporównywalne, zwróć brak wyniku. Marża to wynik podzielony przez przychód za ten sam okres. Średnia rozwodniona służy obliczaniu rozwodnionego EPS, a emisje w czasie wymagają porównania zgodnych stanów akcji. Przed normalizacją sprawdź, czy dostawca skorygował już serię o splity.

**Wzrost raportowanych przychodów nie jest automatycznie wzrostem organicznym.** Wzrost organiczny może wymagać uzgodnienia wpływu akwizycji, sprzedaży działalności, walut i zmian zakresu konsolidacji na podstawie raportów spółki. Bez tego pozostaje nieustalony. Przyszłe dane Rotacji kapitału mogą stanowić osobny kontekst sektora, po sprawdzeniu mapowania klasyfikacji FMP na GICS.
