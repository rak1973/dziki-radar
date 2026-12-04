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
