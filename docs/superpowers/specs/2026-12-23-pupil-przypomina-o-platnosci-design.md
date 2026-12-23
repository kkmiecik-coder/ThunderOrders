# Pupil przypomina o płatności — projekt (krótki)

Data: 2026-12-23 · Zamawia: Karolina

## Po co
Dużo klientek spóźnia się z płatnościami. Oprócz maila przypomina im ich pupil — w dymku towarzysza,
milej i bardziej widocznie niż mail, który ginie w skrzynce.

## Co widzi klientka
- Przy **każdym wejściu do panelu** (raz na sesję karty) pupil-towarzysz po kilku sekundach mówi w dymku
  o najpilniejszej płatności i daje link „Przejdź do płatności”; potem milczy do następnego wejścia.
- Kiedy: termin etapu (produkt / wysyłka KR / cło-VAT / wysyłka PL) za **≤ 3 dni** albo **już minął**.
  Etap bez terminu, opłacony albo z potwierdzeniem czekającym na sprawdzenie — pupil nie mówi.
- Treść (przykłady): „Hej! Zostały 2 dni na wpłatę za EX/4460 (produkt).” · „Dziś mija termin wpłaty za EX/4460!” ·
  po terminie, łagodnie stanowczo: „Ojej, termin wpłaty za EX/4460 minął 3 dni temu. Zapłacisz, żebym się nie martwił?”.
  Gdy płatności jest więcej: dopisek „…i jeszcze 2 inne płatności”.
- × albo klik w dymek zamyka go do końca sesji. Śpiący pupil (noc) nie mówi. Nie na stronach płatności
  i składania zamówienia, nie na stronach ofert (tryb „sit”).

## Podejścia
- **A. Małe API + dymek towarzysza** — WYBRANE (moja propozycja). Panel pyta raz na sesję, serwer liczy tymi
  samymi zasadami co przypomnienia mailowe (`payment_overdue_service.STAGE_DEFINITIONS`).
- B. Dane wstawiane do każdej strony przez serwer — niepotrzebne zapytania przy każdym wejściu na każdą stronę.
- C. Powiadomienia push — wysyłka push jest zepsuta od 06.2026 (firebase), więc odpada.

## Zasady
- Jedno źródło prawdy o etapach i terminach: `STAGE_DEFINITIONS` (statusy 'pending'/'approved' = nie przypominamy).
- Kolory i zachowanie pupila bez zmian; dymek ten sam co przy opiece (mały, ×, 44 px).
- Tylko zalogowana klientka i jej własne zamówienia; zamówienia zamknięte (anulowane, zwroty) pomijamy.

## Zostawione budowniczemu
Dokładne brzmienie dymków (krótko, po polsku, ciepło), opóźnienie pokazania (kilka sekund), kolejność przy
kilku płatnościach (najpierw przeterminowane, potem najbliższy termin).
