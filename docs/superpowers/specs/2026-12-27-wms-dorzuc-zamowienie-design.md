# WMS: ręczne dorzucenie zamówienia do istniejącej paczki — projekt

Data: 2026-12-27 · Zaakceptowane przez Karolinę („Tak, rób tak”).

## Po co
Klientka złożyła już zlecenie wysyłki (WYS/…), a potem doszło jej kolejne zamówienie.
Karolina chce sama, w WMS-ie, dorzucić to zamówienie do tej samej paczki — bez proszenia
klientki o nowy formularz.

## Podejścia (rozważone)
- **A — dorzucenie całego zamówienia tej samej klientki (WYBRANE).** Paczka = zlecenie,
  w którym leżą całe zamówienia; dopinamy kolejne tak, jakby klientka zaznaczyła je w formularzu.
- B — A + przeniesienie pojedynczej pozycji z innego zamówienia. Odrzucone: rozbija zamówienie
  i jego płatności.
- C — „dopisek do paczki” (linijka na liście pakowania bez zamówienia). Odrzucone: nie to,
  czego Karolina potrzebuje.

## Zachowanie
- Przycisk „Dorzuć zamówienie” przy zleceniu: karta zlecenia na liście w WMS (desktop),
  grupa zlecenia w sesji pakowania (desktop) oraz aktualne zlecenie na telefonie (mobile).
- Okienko: zamówienia tej samej klientki, które nie są w żadnym zleceniu i nie są zamknięte
  (anulowane, zwroty, wysłane, dostarczone). Gotowe = klikalne; reszta wyszarzona z powodem:
  status poza dozwolonymi do wysyłki („jeszcze nie w magazynie”), cło nieustalone, cło nieopłacone.
  Te same reguły co w formularzu klientki (`allowed_request_statuses`, bramki cła).
- Pole „Dopłata za wysyłkę (zł)”: puste = 0 zł (jedzie bez dopłaty). Kwota > 0 zapisuje się jako
  `Order.shipping_cost` dorzuconego zamówienia; istniejąca bramka `zlecenie_rozliczone`
  nie wypuści paczki, dopóki klientka nie dopłaci.
- Ptaszek „Powiadom klientkę mailem”, domyślnie zaznaczony: krótki mail „Do Twojej paczki WYS/…
  dorzuciłyśmy zamówienie …” (+ kwota dopłaty, jeśli > 0).
- Po dorzuceniu: wiersz `ShippingRequestOrder`, `delivery_method` ze zlecenia (jeśli puste),
  wpis w historii zamówienia i zlecenia. Jeśli zlecenie jest w otwartej sesji WMS, a zamówienie
  ma status „Dostarczone GOM” — dochodzi do sesji (blokada WMS jak przy zakładaniu sesji),
  ekrany sesji odświeżają się przez `session_state`.
- Status zlecenia: „spakowane” → wraca do „opłacone”/„czeka na opłacenie” (z danych,
  `zlecenie_rozliczone`), bo karton trzeba otworzyć; „opłacone” z nową dopłatą →
  „czeka na opłacenie”; „czeka na wycenę” z dopłatą → reguła `przelicz_status_finansowy_zlecenia`.
- Nie wolno: zlecenie wysłane, dostarczone, anulowane; paczki zbiorcze i ich źródła (na razie).

## Decyzje wykonawcy (do sprawdzenia przez Karolinę przy czytaniu)
- Bez osobnego przełącznika maila w ustawieniach — decyduje ptaszek przy każdym dorzuceniu.
- Termin płatności zlecenia się nie zmienia; w razie dopłaty Karolina może go ustawić w wycenie.
- Przy dopłacie > 0 idzie też push „nowy koszt” (jak przy wycenie); mail tylko ten nowy, żeby
  klientka nie dostała dwóch.
