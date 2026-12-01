# Terminy płatności zapisują się zawsze razem z kwotą — projekt

Data: 2026-12-01 · Właścicielka: Karolina · Gałąź: `feat/terminy-platnosci`

## Po co

Od sierpnia do 1.12.2026 około 150 płatności za wysyłkę z Korei (E2) i cło (E3) miało
kwotę, ale nie miało terminu. Klientki nie dostawały przypomnień, a w panelu nikt tego
nie widział przez tygodnie. Jednorazowy skrypt `scripts/backfill_poland_order_links.py`
naprawił dane 1.12. Ten projekt ma usunąć przyczynę, żeby to się nie powtórzyło, a jeśli
mimo wszystko coś się rozjedzie, żeby było widać to w panelu tego samego dnia.

Karolina: „musimy raz na zawsze ogarnąć te terminy, bo to się już ciągnie dłuższą chwilę”.

## Jak to działa dziś (stan na 1.12)

- **E1 produkt:** termin = `OfferPage.payment_deadline`. Zapisuje się WYŁĄCZNIE przy
  „Zamknij całkowicie” (`modules/admin/offers.py`, ~1845). Otwarta strona pre-order nie ma
  terminu, choć klientki już płacą.
- **E2 wysyłka KR / E3 cło:** termin leży na `PolandOrder.payment_deadline` /
  `customs_payment_deadline`. Zamówienie widzi go tylko przez przypięcie
  `PolandOrderItemOrder` (`Order.get_shipping_kr_deadline`, `get_customs_vat_deadline`).
  - Przypięcia powstają RAZ, przy zakładaniu partii (`create_poland_order` i ścieżka
    `polska` w tworzeniu zamówienia proxy, wywołanie `_allocate_batch_units_to_orders`),
    i nikt ich potem nie odświeża.
  - Kwoty E2 przeliczają się dla wszystkich zamówień z produktem przy każdej nowej partii
    (`_distribute_proxy_shipping_to_client_orders` → `_allocate_product_shipping_fifo`).
  - Kwoty E3 nalicza się wszystkim zamówieniom z produktem
    (`_distribute_customs_vat_to_client_orders`), niezależnie od przypięć.
  - Skutek: kwota i termin pochodzą z dwóch różnych liczeń i mogą się rozjechać po cichu.
  - Terminu E2 nie da się zmienić po założeniu partii (brak pola i endpointu). Termin E3
    zmienia się tylko przy ponownym wpisaniu cła (`update-poland-customs-vat`).
- **E4 wysyłka PL:** termin na `ShippingRequest.payment_deadline`, edytowalny w modalu
  zlecenia (`_zapisz_zlecenie_wysylki`). Po zmianie nie idzie mail i nie odświeżają się
  przypomnienia.
- **Przypomnienia:** cron `check-payment-reminders` w `app.py`. Log
  `PaymentReminderLog(order_id, config_id, stage)` blokuje ponowne wysłanie. Po
  przesunięciu terminu reguła „24h przed” już nie wróci, bo log jest. Od 1.12 cron nie
  wysyła „X h przed terminem” po terminie i wysyła max 1 mail na zamówienie+etap w
  jednym przebiegu.

## Cele

1. Każda kwota E2/E3 ma termin z tej samej partii, z której pochodzi kwota.
2. Brak terminu przy kwocie widać w panelu od razu.
3. Karolina może zmienić termin E2 i E3 w partii, a termin E1 na otwartej stronie pre-order.
4. Po zmianie terminu klientka wie o tym i dostaje przypomnienia przed nowym terminem.

## Poza zakresem

- Zmiana sposobu liczenia cła (cło per partia zamiast per produkt). Tylko 1 produkt jedzie
  w dwóch partiach z różnym cłem, a zmiana ruszałaby kwoty, które klientki już widzą lub
  zapłaciły. Strażnik (cz. 2) wyłapie takie zamówienie, jeśli zostanie bez terminu.
  *Decyzja Claude, Karolina nie oponowała.*
- Zapisywanie terminu bezpośrednio na zamówieniu (opcja C, odrzucona).
- Zmiana treści i harmonogramu przypomnień poza tym, co opisane niżej.

## Antycele (porażka, nawet jeśli „działa”)

- Zmienione kwoty u klientek — ten projekt nie zmienia żadnej kwoty.
- Lawina maili: zmiana terminu w jednej partii nie może wysłać klientce więcej niż jednego
  maila „nowy termin” na zamówienie, a kilka zamówień tej samej klientki z tej samej
  zmiany → jeden mail zbiorczy na klientkę.
- Mail „nowy termin” do klientki, która ten etap już opłaciła lub ma wgrany dowód.

## Rozważane podejścia (wybór Karoliny: B)

- **A.** Odświeżanie przypięć tym samym liczeniem co kwoty + strażnik w panelu.
- **B. (wybrane)** A + edycja terminów E2/E3 w partii + pole terminu na otwartej stronie
  pre-order. Załatwia przyczynę i daje Karolinie kontrolę nad terminami.
- **C.** Termin zapisany na każdym zamówieniu. Duża przebudowa, przy zmianie terminu
  trzeba poprawiać setki zamówień. Odrzucone.

## Projekt

### Cz. 1 — Przypięcia odświeżane razem z kwotami

- Nowa funkcja `odswiez_powiazania_produktow(product_ids)` (w `modules/products/routes.py`
  obok `_allocate_batch_units_to_orders` albo w nowym module, decyzja wykonawcy).
  Dla każdego produktu: dla każdej nieanulowanej `PolandOrderItem` tego produktu liczy
  `_allocate_batch_units_to_orders(pi)` i doprowadza `PolandOrderItemOrder` do zgodności
  (dodaj brakujące, popraw ilość, usuń nadmiarowe). To ta sama logika co w skrypcie
  backfill (`zaplanuj`/`zastosuj`) — wydzielić wspólny rdzeń, skrypt ma z niego korzystać.
- Wołana w tej samej transakcji po każdym przeliczeniu kosztów i po zmianach kolejki:
  - `_distribute_proxy_shipping_to_client_orders` i `_distribute_customs_vat_to_client_orders`
    (dla produktów, których dotyczyło przeliczenie);
  - podział partii (`/api/poland-orders/<id>/split`), usunięcie partii, zmiana statusu
    partii na `anulowane`;
  - przepisanie zamówienia (`modules/orders/transfer.py`) — bez zmian: już przenosi
    przypięcia zgodnie z kolejką (nowe zamówienie dziedziczy miejsce przez
    `fifo_anchor_order_id`), więc odświeżenie dałoby ten sam wynik.
- Bez zmian kwot. Bez maili. Przypięcia zamówień już opłaconych mogą się przesunąć —
  to bez skutku dla klientki (etap opłacony nie ma przypomnień).
- Partie sprzed 2026-08-08 (sprzed wprowadzenia przypięć) **nie są ruszane** — mają
  historyczne płatności (ten sam próg co w skrypcie, `DOMYSLNIE_OD`).

### Cz. 2 — Strażnik „kwota bez terminu”

- `modules/orders/payment_overdue_service.py`: nowa `get_orders_missing_deadline()` —
  ta sama definicja etapów (`STAGE_DEFINITIONS`) i ten sam preload co
  `get_overdue_orders_summary`. Etap liczy się, gdy: `applies`, kwota > 0, status
  `none`/`rejected`, `deadline is None`.
  - E1 liczy się tylko dla stron zamkniętych (`is_fully_closed`). Otwarte strony pre-order
    bez terminu idą do osobnej sekcji listy „Pre-ordery bez terminu (informacyjnie)” i nie
    podbijają licznika kafelka. *Decyzja Claude: na otwartym pre-orderze brak terminu jest
    dozwolony, przypomnienia idą wtedy z reguł „po złożeniu”.*
  - Zamówienia zamknięte (`CLOSED_ORDER_STATUSES`) pomijane, jak w zaległościach.
- Pulpit admina (`modules/admin/routes.py` dashboard, `templates/admin/dashboard.html`):
  kafelek obok „Zaległości płatnicze”: „Kwota bez terminu: N”. Kolor ostrzegawczy przy
  N > 0, neutralny przy 0.
- Lista `/admin/payments/missing-deadline` (wzór: `templates/admin/payments/overdue.html`):
  numer zamówienia (link), klientka, etap, kwota, skąd powinien przyjść termin (strona /
  partia / zlecenie). CSS light + dark, styl jak lista zaległości.

### Cz. 3 — Zmiana terminów E2/E3 w partii PL (+ E4)

- UI: w zakładce „Polska” w `stock-orders` przy partii akcja „Terminy płatności” → modal
  z dwoma polami (data + godzina, jak w `offer-close-modal.js`): „Wysyłka z Korei (E2)”
  i „Cło/VAT (E3)”, wstępnie wypełnione obecnymi wartościami. Pole E3 nieaktywne, gdy
  partia jest „bez cła” (`customs_cost` = 0 i cło ustalone). Style modala tylko w
  `modals.css`.
- Endpoint `PUT /products/api/poland-orders/<id>/deadlines` (admin/mod, CSRF):
  przyjmuje `payment_deadline` i/lub `customs_payment_deadline` (czas polski,
  `pl_input_to_utc`). Odmowa, gdy termin w przeszłości. Zapisuje i woła wspólną funkcję
  „termin się zmienił” (niżej) dla etapu, który faktycznie się zmienił.
- E4: `_zapisz_zlecenie_wysylki` — gdy `payment_deadline` faktycznie się zmienił (i nowy
  nie jest pusty), woła tę samą funkcję dla etapu `domestic_shipping` i zamówień zlecenia.
- Ponowne wpisanie cła z nowym terminem (`update-poland-customs-vat`) też przechodzi przez
  tę funkcję, gdy termin się zmienił.

### Wspólna funkcja „termin się zmienił” (cz. 3 i 4)

`utils/payment_deadlines.py` → `po_zmianie_terminu(etap, zamowienia, nowy_termin)`:
1. Wybiera zamówienia, dla których etap `applies`, kwota > 0, status `none`/`rejected`,
   a efektywny termin etapu (getter z `Order`) faktycznie jest teraz `nowy_termin`
   (zamówienie w kilku partiach może dalej mieć wcześniejszy termin z innej partii — wtedy
   pomijamy).
2. Kasuje `PaymentReminderLog` tych zamówień dla tego etapu i reguł `before_deadline`
   (żeby przypomnienia policzyły się od nowa przed nowym terminem). Logów
   `after_order_placed` i `deadline_exceeded` nie rusza.
3. Wysyła **jeden mail na klientkę** (`send_email_batch`, jedno połączenie SMTP):
   „Zmienił się termin płatności”, lista jej zamówień z etapem, kwotą i nowym terminem,
   link do zamówienia. Nowy szablon `templates/emails/payment_deadline_changed.html`
   w stylu `payment_reminder.html`. Szanuje przełącznik powiadomień e-mail (nowy klucz
   `notify_payment_deadline_changed`, domyślnie włączony, w ustawieniach jak inne).
4. Wpis w dzienniku aktywności zamówienia.
5. Wysyłka po commicie, w tle (jak inne masowe maile), błąd wysyłki nie cofa zapisu terminu.

Push: nie w tym projekcie (push i tak nie działa od 06.2026 — osobny problem).

### Cz. 4 — Termin na otwartej stronie pre-order (i exclusive)

- Edytor strony (`/offers/<id>/edit`): nieobowiązkowe pole „Termin płatności” (data +
  godzina, czas polski) z własnym przyciskiem „Zapisz termin” i własnym endpointem
  `POST /admin/offers/<id>/payment-deadline` — **nie** przez autozapis `offers_save`,
  bo autozapis przy wybieraniu daty zapisywałby pośrednie wartości i wysyłał kilka maili.
  Zapis do `OfferPage.payment_deadline`. Pusty = usunięcie terminu (bez maila). Termin w
  przeszłości → odmowa z komunikatem.
- Pole tylko dla stron **pre-order**. Dla exclusive termin ustawia się jak dotąd w oknie
  „Zamknij całkowicie”, a endpoint odmawia (400). *Decyzja Claude po przeglądzie końcowym:
  na otwartej stronie exclusive klientka nie może jeszcze zapłacić, a mail „nowy termin”
  i przypomnienia cronu (bez bramki na otwartą stronę) by ją myliły.*
- Okno „Zamknij całkowicie” (`offer-close-modal.js`): gdy strona ma termin, pola są nim
  wypełnione (dziś zawsze puste + 23:59). Walidacja bez zmian (termin wymagany, w
  przyszłości).
- Zmiana terminu na stronie, która już ma zamówienia z nieopłaconym E1, woła
  `po_zmianie_terminu('product', ...)`. Pierwsze ustawienie terminu (z pustego) też —
  klientka dostaje informację, do kiedy płacić. Przy zamykaniu strony exclusive maile
  zamknięcia już podają termin — tam **nie** wysyłamy dodatkowego maila o zmianie.

## Testy

- Cz. 1: nowe zamówienie z produktem już w partii → po przeliczeniu kosztów ma przypięcie
  i termin; anulowanie partii → przypięcia przechodzą zgodnie z FIFO; partie sprzed
  2026-08-08 nietknięte; kwoty bez zmian (porównanie przed/po).
- Cz. 2: licznik i lista — przypadki: E2 z kwotą bez przypięcia (liczy się), etap opłacony
  (nie), pending (nie), otwarty pre-order (sekcja informacyjna, nie licznik).
- Cz. 3/4: zmiana terminu → logi `before_deadline` skasowane tylko dla tego etapu, jeden
  mail na klientkę z kilkoma zamówieniami, brak maila dla opłaconych/pending, brak maila
  gdy termin się nie zmienił, odmowa terminu z przeszłości, wysyłka wyłączona
  przełącznikiem.
- Render szablonów w `app.test_request_context()`; JS `node --check`.
- Pełny pytest przez kontrolera (podagenci go nie uruchamiają).

## Dla wykonawcy do ustalenia

- Gdzie dokładnie umieścić rdzeń odświeżania przypięć (nowy moduł vs routes.py).
- Wygląd kafelka i listy — dopasować do istniejących.
- Dokładna treść maila (po polsku, prosto, jak `payment_reminder.html`).

## Wdrożenie

- Migracja: brak. Przełączniki maili to słownik `email_notifications_config` w `Settings`,
  brak klucza = włączone (`EmailManager.is_email_enabled`). Nowy klucz dopisać do listy
  przełączników w `modules/orders/routes.py` (~2249, obok `notify_payment_reminder`).
- Kolejność: najpierw cz. 1 + 2 (bez maili), potem cz. 3 + 4.
- Push = deploy, tylko za zgodą Karoliny, poza godzinami zamówień.
- 3.12: ponowne włączenie reguł 5h i 2h (id 2 i 6) — osobno, niezależnie od tego projektu.
