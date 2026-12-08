# Obsługiwane raporty finansowe Lightyear

Wersja kontraktu czytników: **1**, zweryfikowana na raportach angielskich
za 2026 r. Odczyt jest niezależny od GUI i nie zapisuje danych. Nazwa pliku
podpowiada konto i okres; w CSV nie ma wewnętrznego identyfikatora konta.
Użytkownik musi sprawdzić go w podglądzie. PDF dodatkowo weryfikuje własne konto
oraz daty. Czas raportu przechowujemy tak, jak podano, bez zgadywania strefy.

## Account statement CSV

Kolumny dokładnie:

```text
Date,Reference,Ticker,ISIN,Type,Quantity,CCY,Price/share,Gross Amount,FX Rate,Fee,Net Amt.,Tax Amt.
```

| Type | Znaczenie | Normalizacja |
| --- | --- | --- |
| Buy | Zakup | gross akcji = Net Amt.; fee = Fee; cash = −Gross Amount |
| Sell | Sprzedaż | gross akcji = Gross Amount; fee = Fee; cash = Net Amt. |
| Conversion | FX | dwa wiersze Reference; cash = Gross Amount każdej strony, exchanged = Net Amt.; koszt strony wychodzącej jest już w cash |
| Dividend / Interest | Dowód przychodu | nie tworzy drugiego przychodu; sprawdzany z Income |
| Deposit / Withdrawal | Przepływ konta | jednoznaczne Gross = Net, znak zgodny z typem |
| Fee | Jawny koszt | osobny koszt tylko dla odrębnej operacji; OR-/CN- to kontrola kosztu powiązanej transakcji |

Walidacja sprawdza datę, ISIN z cyfrą kontrolną, walutę, ilość × cenę,
relacje Gross/Net/Fee i znaki. Przy imporcie BUY/SELL prowizja musi być jawna,
także zero. Nieznany Type lub niewyjaśniona kwota blokuje paczkę. Pozostałe
części identyfikatora Reference są nieinterpretowanym tekstem.

## Income statement CSV

Wspólne kolumny: Type, Date, Reference, Ticker, Name, ISIN, CCY, FX Rate.
Dodatkowo Gross Amount (CCY), Tax Amount (CCY), Net Amount (CCY) oraz te trzy
kolumny dla HUF. CCY w nazwie kolumny oznacza konkretny kod, np. EUR.

Rozpoznane Type: `Dividend payment`, `Interest payment`. Kwota brutto minus
podatek musi odpowiadać netto w walucie oryginalnej. Każde HUF porównywane jest
z kursem z tolerancją niezależnego zaokrąglenia; raportowanych kwot nie
nadpisujemy. Brak ISIN dla dywidendy jest błędem; odsetki mogą dotyczyć konta.

## Capital gains CSV

```text
Date,Ticker,Name,ISIN,Country,Asset Class,Fees (HUF),Quantity,Cost Basis (HUF),Proceeds (HUF),Capital Gains (HUF)
```

Bez Reference. Pasowanie: konto + ISIN + dokładny czas + suma ilości sprzedaży.
Sprawdzana jest arytmetyka Proceeds − Cost Basis = Capital Gains. Dla przykładowego instrumentu kurs
Proceeds/gross z Account pozwala potwierdzić, że Proceeds jest brutto, a Fees
osobno. Kurs jest oznaczony jako wywnioskowany. Nie znamy składu Cost Basis.

Oczekiwanie na Account jest dozwolone. Brak odpowiadającej sprzedaży w
potwierdzonej pełnej historii albo niezgodna ilość/opłata są konfliktem.
Wiele nierozróżnialnych rekordów kontroli tej samej sprzedaży nie jest
arbitralnie sumowane. Raporty z innym sposobem kosztowym wymagają sprawdzenia.
Zapisujemy `AVERAGE_COST`, gdy tak oznaczono plik, albo `UNSPECIFIED`.

## Cost & Charges PDF

Rozpoznany układ `LIGHTYEAR_HUF_EN_PDF_V1`: angielski raport z kontem LY-…,
wewnętrznym okresem, kursami XXX/HUF, Total charges i tabelą Service charges.
Kategorie: ETF, US/UK/EU/Norwegian execution oraz EUR/HUF conversion.
Obsługiwany zapis procentu to również `<0.01%`. Pełny tekst PDF i dane
adresowe nie są przechowywane; zapisujemy hash, metadane oraz pola kontrolne.

Kontrola porównuje koszty rozpoznanych transakcji w danym okresie. Każda
kategoria i łączna suma zaokrąglane są do HUF niezależnie. Bez potwierdzonego
zakresu Account kontrola pozostaje oczekująca. Nie tworzy zdarzeń kosztowych.
Nie ma uniwersalnego czytnika kosztowego CSV ani OCR skanów.

## Identyfikacja, wersje i atomowość

- Liczby są Decimal, w SQLite/JSON jako tekst dziesiętny, nie float. Hash
  ekonomiczny normalizuje zapis liczbowy i pomija zmienne etykiety spółki.
- Klucz grupy: konto + rodzaj + ISIN + Reference; bez Reference używany jest
  również czas i waluta. Same identyczne dane bez jednoznacznej tożsamości nie
  dowodzą, ile rzeczywistych wykonań wystąpiło — taki konflikt wymaga wyjaśnienia.
- Raport ma SHA-256 treści i zachowuje nazwę, okres oraz źródłowe wiersze.
  Zdarzenie ma własny klucz i wersję. Zmieniona znana grupa wymaga powodu i
  wskazania poprzednika albo potwierdzenia odrębnego wykonania BUY/SELL.
- Nowa wersja nigdy nie usuwa poprzedniej. Powtórny stary raport jej nie
  przywraca. Jawna korekta może wrócić do poprzedniej wartości jako kolejna
  wersja. Kontrole brokera również zachowują łańcuch źródeł i uzasadnień.
- Podgląd wiąże raporty ze spójnym stanem bazy. Zapis sprawdza go jeszcze raz
  pod blokadą SQLite. Zmiana wymaga ponownego podglądu. Cała paczka, dowody,
  korekty, raporty i projekcja Position są jedną transakcją.

Testy używają anonimowych struktur CSV w `tests/fixtures/lightyear` oraz
syntetycznego PDF. Skrypt `scripts/validate_lightyear_reports.py` przyjmuje
oryginalne raporty, ale zawsze tworzy wyłącznie bazę tymczasową. Nie przyjmuje
ścieżki właściwej bazy. Dołączony wynik w `docs/test-results` dotyczy takiej
symulacji, nie importu do bazy użytkownika.
