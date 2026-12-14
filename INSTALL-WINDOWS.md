# Dziki Radar na Windows 10

## Instalacja

1. Pobierz zatwierdzony ZIP kodu Dziki Radar z GitHuba. Jeśli we właściwościach ZIP-u jest pole **Odblokuj**, zaznacz je przed rozpakowaniem. Rozpakuj ZIP. Uruchomienie instalatora z wnętrza archiwum może pominąć część plików.
2. W rozpakowanym katalogu kliknij dwukrotnie **Install-Radar.cmd**. Instaluj ze swojego zwykłego konta Windows. Przy aktualizacji instalator używa istniejącego środowiska. Przy pierwszej instalacji domyślnie używa Pythona 3.14 przez `py.exe` i pobiera `tzdata` z PyPI, jeśli danych strefy czasowej brakuje. Jeśli instalacja się nie powiedzie, okno pozostanie otwarte z komunikatem.
3. Na pulpicie pojawią się **Dziki Radar**, **Dziki Odkrywca** i **Aktualizuj Radar**. Kod i środowisko są kopiowane do `%LOCALAPPDATA%\DzikiRadar`. Po instalacji można zamknąć okno i usunąć rozpakowane źródła.

Instalator zachowuje zapisany klucz FMP, raporty i katalogi Odkrywcy oraz istniejącą migawkę w `%LOCALAPPDATA%\DzikiRadar\dane\sector_rotation.json` i ogranicza uprawnienia znanych plików prywatnych do konta użytkownika i SYSTEM. Katalog danych powinien znajdować się poza repozytorium i synchronizacją chmurową. Instalator sprawdza typowe lokalizacje OneDrive.

## Codzienna obsługa

- **Dziki Radar** otwiera mapę oraz automatycznie czyta ostatnią migawkę, także bez internetu. Po ponownym wczytaniu tej samej karty lub po wygaśnięciu lokalnego serwera kliknij ponownie skrót. Przycisk **Wczytaj lokalny JSON** nadal działa.
- **Dziki Odkrywca** otwiera zakładkę bezpośrednio. Zostaw okno poleceń otwarte na czas pracy. Wybierz branżę i limit prób, a następnie kliknij **Odśwież i przesiej**.
- **Aktualizuj Radar** sprawdza kalendarz NYSE online i pobiera dane FMP Starter. Jeśli klucz nie jest zapisany, wpisz go w ukrytym polu. Po pierwszej udanej aktualizacji naciśnij Enter, żeby pominąć zapis klucza, lub wpisz `t`, żeby zapisać go przez DPAPI dla swojego konta Windows. Na końcu otworzy się świeża mapa. W przypadku niepełnej aktualizacji poprzednia migawka zostanie zachowana. Okno błędu pokaże, co zrobić dalej.
- Aby usunąć zapis klucza, otwórz PowerShell i wklej poniższe polecenie. Kolejna aktualizacja zapyta o klucz ponownie.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'DzikiRadar'
& (Join-Path $root 'python\Scripts\python.exe') -B (Join-Path $root 'program\radar_local.py') forget-key
```

Odczyt działa przez krótkotrwały serwer wyłącznie na `127.0.0.1`. Pierwszy odczyt migawki wymaga jednorazowego tokenu, po którym przeglądarka usuwa token z adresu. Dostęp z innych urządzeń nie jest włączony.

Przy każdej aktualizacji kalendarz regularnych sesji jest pobierany z oficjalnej bieżącej strony NYSE. Uwzględnia święta i skrócone sesje, a czas zamknięcia jest sprawdzany w strefie Nowego Jorku. Gdy bieżąca tabela nie zawiera potrzebnych dat, aktualizacja zatrzyma się przed FMP. Dla końcówek lat 2026–2028 potrzebnych na przełomie roku dostępne są daty z oficjalnego archiwum. [Kalendarz NYSE](https://www.nyse.com/trade/hours-calendars) · [Komunikat archiwalny NYSE/ICE](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/)
