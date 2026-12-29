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
- Nie wolno: zlecenie wysłane, dostarczone, anulowane.

## Decyzje wykonawcy (do sprawdzenia przez Karolinę przy czytaniu)
- Bez osobnego przełącznika maila w ustawieniach — decyduje ptaszek przy każdym dorzuceniu.
- Termin płatności zlecenia się nie zmienia; w razie dopłaty Karolina może go ustawić w wycenie.
- Przy dopłacie > 0 idzie też push „nowy koszt” (jak przy wycenie); mail tylko ten nowy, żeby
  klientka nie dostała dwóch.

## Rozszerzenie: paczki zbiorcze (2026-12-27, wybór Karoliny „Wszystkie zbiorcze”)
- Przycisk działa w każdej paczce zbiorczej. Junction dorzuconego zamówienia wisi przy zleceniu
  ZBIORCZYM ze śladem `source_request_id` = zlecenie źródłowe jego klientki (jak przy scalaniu),
  więc zamówienie widać w `display_orders` jej zlecenia, na liście pakowania i w sesji WMS.
- Kilka klientek: okienko najpierw pyta o klientkę (lista rozwijana), potem o jej zamówienie.
  Jedna klientka (np. WYS/218 = WYS/202 + WYS/203 tej samej osoby): krok pominięty.
  Klientka z kilkoma zleceniami w paczce → zamówienie idzie do pierwszego z nich w kolejności
  uczestników (wiodące pierwsze).
- Dorzucenie z poziomu zlecenia źródłowego: trafia do paczki zbiorczej, przypisane do tego źródła;
  okienko pokazuje tylko jego właścicielkę.
- Statusy: finanse per uczestnik (źródło „opłacone” z nową dopłatą → „czeka na opłacenie”),
  status paczki = najmniej zaawansowany ze źródeł; spakowana paczka wraca do pakowania razem ze
  źródłami (jak „Zabierz do WMS”).
- Mail i push idą do klientki dorzuconego zamówienia, z numerem JEJ zlecenia (tego, które widzi w panelu).

## Rozszerzenie 2026-12-29: kilka zamówień naraz (v64)

Zaakceptowane przez Karolinę 2026-12-29 (jedno po drugim dawało osobny mail za każde zamówienie).

- Okienko: pola wyboru zamiast kółek, „Zaznacz wszystkie gotowe”, przycisk z liczbą.
- POST przyjmuje `order_ids` (stare `order_id` nadal działa). Wszystko albo nic.
- Jedna dopłata za całość, zapisana na pierwszym zaznaczonym zamówieniu z listy.
- Jeden mail z listą zamówień i najwyżej jeden push o dopłacie.
- Paczka zbiorcza: jedno dorzucenie = zamówienia jednej klientki.
