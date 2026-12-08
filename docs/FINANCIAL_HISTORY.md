# Historia finansowa — pierwsza wersja

## Początek pracy

1. Zrób własną kopię bazy. Przy pierwszym uruchomieniu rozszerzenia aplikacja
   dodatkowo zapisze spójną kopię SQLite w `data/backups`. Migracja zachowa
   wszystkie pozycje i rewizje. Nie zamknie samoczynnie instrumentu.
2. Wybierz **Import raportów Lightyear…**. Możesz jednocześnie wybrać Account,
   Income i Capital gains CSV oraz Cost & Charges PDF. Sprawdź konto widoczne
   przy każdym raporcie. Jeśli nazwa pliku nie zawiera konta, podaj je jawnie.
3. Przejrzyj zakładki **Operacje**, **Wpływ na pozycje** i **Uzgodnienie raportów**.
   Zaznaczenie wiersza pokazuje dokładne dane i źródło, bez zaokrąglania zapisu.
4. Przy pierwszym uzgodnieniu użyj Account od otwarcia konta. Zaznacz osobno
   potwierdzenie pełnej historii oraz uzgodnienie pozycji. Podgląd pokaże m.in.
   zamknięcie przykładowej pozycji (`ilość → 0 / CLOSED`). Istniejący rekord zostanie zachowany. Zakupy nie
   zostaną dodane po raz drugi do dotychczasowych ilości.
5. Potwierdź sprawdzenie podglądu i **Zapisz paczkę**. Anulowanie niczego nie
   zapisuje. Nierozpoznane wiersze, konflikty i brakujące strony FX blokują
   cały import. Zapis wszystkich wybranych raportów jest atomowy.
6. Otwórz **Historię finansową**, także z menu kontekstowego zamkniętej pozycji.
   Wyczyść filtr ISIN, aby zobaczyć również FX, wpłaty i inne przepływy konta.

Bez potwierdzenia kompletności można zapisać znane fakty. Nie oznacza to
przejęcia stanu starego portfela ani potwierdzenia całego wyniku inwestycji.
Później ponownie otwórz komplet raportów i zatwierdź uzgodnienie. Import
fundamentów i rzeczywiste rewizje nadal działają osobno; import finansowy nie
zmienia ich terminów, ocen, notatek ani zachowanych snapshotów.

## Co pokazują wyniki

- **Zrealizowany cenowy**: sprzedaż minus przypadający średni koszt samych akcji.
- **Prowizje kupna/sprzedaży**: informacja o kosztach zapisanych w transakcjach.
  Nie odejmuje się ich ponownie od wyniku netto.
- **Zrealizowany netto**: wpływy sprzedaży po prowizji minus przypadający
  średni koszt pieniężny zakupu, już z prowizją zakupu.
- **Dywidendy netto**: otrzymane brutto minus potrącony podatek.
- **Niezrealizowany netto**: ręczna bieżąca wycena minus pozostały koszt pieniężny.
- **Łącznie przed FX**: zrealizowany netto + niezrealizowany netto + dywidendy
  netto − rozpoznane osobne koszty instrumentu. Zawiera koszt nadal posiadanych
  akcji i ich obecną wartość; nie sumuje walut.

Dla zamkniętej ekspozycji pozostała wycena wynosi zero. Przy otwartej pozycji
brak aktualnej ceny oznacza brak kompletnego wyniku; aplikacja nie podstawia
ceny zakupu jako dzisiejszej wyceny. Brak prowizji w ręcznym wpisie również nie
staje się zerem. Pozycje bez uzgodnionej historii nie pokazują wyniku jako
potwierdzonego. Dane szczegółowe pozostają dostępne do sprawdzenia.
Jeśli Account potwierdza dywidendę, ale nie wczytano jej jeszcze z Income,
ilość może już być uzgodniona, a łączny wynik pozostaje niepełny i pusty.

Przykład obliczeniowy na syntetycznych danych:

| Składnik | EUR |
| --- | ---: |
| Wartość kupionych akcji | 200,00 |
| Koszt zakupu z prowizją | 201,00 |
| Sprzedaż brutto | 250,00 |
| Wpływ po prowizji sprzedaży | 249,00 |
| Zysk cenowy | 50,00 |
| Zysk transakcyjny netto | 48,00 |
| Dywidenda netto | 4,00 |
| Łącznie | **52,00** |

Kontrola: `249,00 + 4,00 - 201,00 = 52,00 EUR`.

## Powtórzenia, korekty i omyłki

Nowe pobranie raportu albo inna nazwa pliku nie tworzą drugiej operacji.
Pokrywające się okresy są porównywane na poziomie zdarzeń. Reference grupuje
operacje; nie jest uniwersalnym unikalnym identyfikatorem każdego wiersza.
Zmiana znanego zdarzenia wymaga wskazania aktywnego ID i uzasadnienia korekty
w podglądzie. Dla dodatkowego wykonania zlecenia BUY/SELL istnieje osobne
potwierdzenie. Dane kontrolne brokera również mają jawne wersjonowane korekty.

Menu uzgodnionej pozycji rejestruje rzeczywistą sprzedaż lub nowy zakup.
Historia finansowa umożliwia też wpis ręczny, korektę i cofnięcie/przywrócenie
omyłkowego wpisu z podaniem przyczyny. Poprzednie wersje zostają w bazie.
Ręczna korekta nie przejmuje automatycznie niezweryfikowanych starych kwot HUF.
Operacja sprzeczna z istniejącym raportem kontrolnym wymaga spójnego
uzgodnienia tych źródeł; samo cofnięcie statusu nie omija kontroli.

Dotychczasowy importer pozycji pozostaje w menu. Po zapisaniu pierwszych
zdarzeń finansowych jest blokowany w tej bazie, aby nie naliczyć ilości drugi
raz. Dalsze raporty importuj nowym mechanizmem. Ręczna edycja tez, progów,
aktualnej ceny i terminów rewizji pozostaje dostępna; stan finansowy uzgodnionej
pozycji wynika ze zdarzeń.

## Waluty i kontrole

Income zachowuje każde pole HUF i kurs Lightyear. HUF brutto, podatek i netto
mogą być zaokrąglone niezależnie — nie poprawiamy netto na różnicę dwóch
pozostałych kolumn. Capital gains nie tworzy sprzedaży i nie jest drugim
źródłem gotówkowego zysku. Skład Cost Basis wykazywany przez brokera nie został potwierdzony.
Dlatego aplikacja nie przedstawia pełnego zysku netto HUF jako ustalonego.

Cost & Charges PDF porównuje już zapisane koszty, używając kursów raportu.
Nie dopisuje obciążeń. Suma zaokrąglonych kategorii może różnić się o 1 HUF od
niezależnie zaokrąglonej sumy; nie tworzymy z tego dodatkowej opłaty.

FX pozostaje osobnym zdarzeniem dwóch walut. Koszt wymiany nie jest
automatycznie przypisywany do instrumentu. Opcjonalne powiązanie FX z BUY
wymaga uzasadnienia i ma charakter informacyjny, bez zmiany wyniku.

## Świadome granice

Obsługiwane układy opisuje [specyfikacja raportów](LIGHTYEAR_REPORTS.md).
Nie dostarczono Cost & Charges CSV, więc jego struktura nie jest zgadywana.
Inny język lub układ PDF, splity, transfery, transakcje krótkie, nierozróżnialne
wykonania, ułamkowy Position i wiele kont dla jednej pozycji wymagają osobnej
obsługi. Historia instrumentu obejmuje kolejne okresy posiadania; nie dodano
odrębnego systemu tez ani cykli inwestycyjnych. Przeglądy pozostają przy tym
samym rekordzie dziennika.
Całkowite anulowanie pozycji utworzonej omyłkowo, po wycofaniu jej jedynego
nabycia, jest blokowane: obecny Position nie ma stanu anulowania bez sprzedaży.
Nie zastępuj takiej operacji fikcyjnym zakupem lub sprzedażą. Korekty
rzeczywistych transakcji oraz cofnięcie błędnej sprzedaży pozostają dostępne,
o ile zachowana historia i raporty kontrolne są spójne.

Jeśli zapisany wcześniej zakup poprzedza pierwsze nabycie w raportach,
uzgodnienie zostanie zatrzymane mimo zaznaczenia pełnej historii. Nie zastępuj
brakujących transakcji fikcyjnym zakupem ani prowizją zero. Możesz najpierw
zachować otrzymane fakty jako nieuzgodnione i uzupełnić starsze źródła.
