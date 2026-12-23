# Choinka w domku pupili („Ubierz choinkę”) — projekt (krótki)

Data: 2026-12-23 · Zamawia: Karolina · Termin: działa w Wigilię 24.12.2026

## Po co
Świąteczna niespodzianka w świecie pupili: w domku stoi choinka, klientki codziennie wieszają
na niej bombkę i choinka z dnia na dzień robi się pełniejsza. Powód, żeby wracać do pupila w święta.

## Co widzi klientka
- W domku pupili (pełny pokój, nie widget na dashboardzie) między regałem a koszem z zabawkami
  stoi choinka z gwiazdą i migającymi lampkami (mocniej świecą w nocy i w ciemnym motywie).
- Pierwsze wejście: „na dobry początek” wiszą 3 bombki. Potem raz dziennie (dzień wg czasu
  polskiego) może kliknąć choinkę i powiesić kolejną bombkę w losowym kolorze. Gdy dzisiejsza
  już wisi — dymek „Wróć jutro po kolejną bombkę!”. Choinka mieści 12 bombek; pełna — „Choinka ubrana!”.
- Widoczna od 1 grudnia do 6 stycznia (czas polski); poza tym okresem nie ma jej wcale.

## Podejścia
- **A. Sama choinka (dekoracja)** — najszybsza, ale bez zabawy.
- **B. Choinka + bombki zapisane w telefonie (localStorage)** — WYBRANE przez Karolinę. Szybkie do
  zrobienia na jutro; minus: na innym urządzeniu / w trybie prywatnym choinka zaczyna od nowa.
- **C. Bombki zapisane w bazie** — działa na każdym urządzeniu, ale wymaga migracji i API; nie zdąży
  na Wigilię. Do rozważenia na kolejne święta.

## Zasady / ograniczenia
- Bez zmian w bazie i na serwerze — tylko JS/CSS/SVG w pokoju pupili (`room.js`, `pet-room.css`).
- Kolory pupili bez zmian (inspirowane 8ers) — choinka to tylko mebel.
- Klik w choinkę nie może zamykać okna pupila ani łapać kliknięć pupili; przycisk min. 44 px.
- prefers-reduced-motion: lampki świecą bez migania.
- Jasny i ciemny motyw, układ wąski (telefon) i szeroki.
- Klucz zapisu per użytkownik i sezon (np. `pets_xmas_2026_<userId>`), odczyt/zapis w try/catch.

## Zostawione budowniczemu
Dokładny kształt choinki i miejsca bombek, paleta bombek, treść dymków (krótko, po polsku).
