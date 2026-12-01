# Terminy płatności zawsze razem z kwotą — plan wdrożenia

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Kwota E2/E3 zawsze ma termin z tej samej partii, brak terminu widać w panelu, a zmiana terminu (E1/E2/E3/E4) informuje klientkę i odnawia przypomnienia.

**Architecture:** Wspólny rdzeń uzgadniania przypięć `PolandOrderItemOrder` (wydzielony ze skryptu backfill) wołany po każdym przeliczeniu kosztów i zmianie kolejki partii. Strażnik to nowa funkcja w `payment_overdue_service` + kafelek i lista w panelu. Jedna funkcja `po_zmianie_terminu` obsługuje wszystkie miejsca zmiany terminu (partia PL, cło, zlecenie wysyłki, strona sprzedaży).

**Tech Stack:** Flask, SQLAlchemy, MariaDB (testy: SQLite in-memory), Jinja, vanilla JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-terminy-platnosci-design.md`

## Global Constraints

- Żadna kwota (`proxy_shipping_cost`, `customs_vat_sale_cost`, `shipping_cost`, `total_amount`) nie zmienia się przez ten projekt.
- Partie utworzone przed `2026-08-08` UTC (`DOMYSLNIE_OD` ze skryptu) — ich przypięć nie ruszamy.
- Maile tylko przez `send_email_batch` (jedno połączenie SMTP), **jeden mail na klientkę** na jedną zmianę terminu.
- Brak maila dla etapu ze statusem `pending` lub `approved` albo z kwotą ≤ 0.
- Przełącznik maila: klucz `notify_payment_deadline_changed` w `email_notifications_config` (brak klucza = włączony).
- Termin wpisywany w czasie polskim, zapis przez `pl_input_to_utc`; termin ≤ teraz → odmowa 400 z komunikatem po polsku.
- CSS zawsze light + dark; style modali tylko w `static/css/components/modals.css`; przyciski ≥ 44px; CSRF w fetch jak w istniejących modalach.
- Testy szablonów przez `app.test_request_context()`; JS sprawdzany `node --check`. Podagenci NIE uruchamiają pełnego pytesta — tylko pliki swojego zadania.
- Commity po polsku, conventional commits, z linią `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Bez push.

## Review Focus

1. Ten sam termin zapisany ponownie (modal wysyła cały formularz) → żadnego maila ani kasowania logów. Test w Task 4 i Task 5.
2. Zamówienie w dwóch partiach, przesunięty termin późniejszej partii → efektywny termin się nie zmienia → brak maila. Test w Task 4.
3. Klientka z kilkoma zamówieniami w tej samej partii → dokładnie jeden mail z listą. Test w Task 4.
4. Odświeżenie przypięć po przeliczeniu kosztów nie zmienia żadnej kwoty i nie rusza partii sprzed 2026-08-08. Test w Task 2.
5. Wyczyszczenie pola terminu (pusty) na stronie/zleceniu → zapis None bez maila; nie wolno wyczyścić terminu E2 partii (zostaje wymagany). Test w Task 5 i Task 7.

---

### Task 1: Wspólny rdzeń uzgadniania przypięć

**Files:**
- Create: `modules/products/poland_links.py`
- Modify: `scripts/backfill_poland_order_links.py` (część „powiązania” w `zaplanuj` i pętla w `zastosuj` korzystają z rdzenia)
- Test: `tests/test_poland_links.py`, istniejący `tests/test_backfill_poland_order_links.py` musi przechodzić bez zmian

**Interfaces:**
- Produces:
  - `PROG_PRZYPIEC: datetime` = `datetime(2026, 8, 8, tzinfo=timezone.utc)` (skrypt importuje jako `DOMYSLNIE_OD`)
  - `@dataclass ZmianaPrzypiecia(rodzaj: str, poland_order_item_id: int, order_id: int, ilosc: int, ilosc_byla: int = 0)` — `rodzaj` ∈ `'dodaj' | 'popraw' | 'usun'`
  - `uzgodnij_przypiecia(pozycje: list[PolandOrderItem]) -> list[ZmianaPrzypiecia]` — bez zapisu
  - `zastosuj_przypiecia(zmiany: list[ZmianaPrzypiecia]) -> None` — dodaje/poprawia/usuwa w sesji, **bez commit**
  - `odswiez_przypiecia_produktow(product_ids: Iterable[int]) -> int` — pozycje nieanulowanych partii z `created_at >= PROG_PRZYPIEC` dla tych produktów, uzgadnia i stosuje; zwraca liczbę zmian; bez commit

- [ ] **Step 1: Testy** w `tests/test_poland_links.py` (fixtures jak w `tests/test_backfill_poland_order_links.py`):
  - `test_uzgodnij_dodaje_brakujace` — partia z 2 sztukami, 2 zamówienia bez przypięć → 2 × `'dodaj'`
  - `test_uzgodnij_usuwa_obce` — przypięcie zamówienia spoza przydziału FIFO → `'usun'`
  - `test_odswiez_nie_rusza_partii_przed_progiem` — partia z `created_at=2026-08-01` bez przypięć → `odswiez_przypiecia_produktow([pid]) == 0`
  - `test_odswiez_idempotentne` — drugie wywołanie po pierwszym zwraca 0
- [ ] **Step 2:** `venv/bin/python -m pytest -q -p no:cacheprovider -W ignore tests/test_poland_links.py` → FAIL (brak modułu)
- [ ] **Step 3:** Implementacja w `modules/products/poland_links.py` — logika przeniesiona 1:1 z pętli „powiązania” w `zaplanuj` i z `zastosuj` (ta sama kolejność pozycji: `PolandOrder.created_at, PolandOrder.id, PolandOrderItem.id`). Skrypt przepiąć na rdzeń, zachowując swój `Zmiana` (z numerami do raportu) jako opakowanie.
- [ ] **Step 4:** Uruchom `tests/test_poland_links.py tests/test_backfill_poland_order_links.py tests/test_poland_order_item_allocation.py` → PASS
- [ ] **Step 5:** Commit `refactor(partie): wspólny rdzeń uzgadniania przypięć do partii PL`

### Task 2: Odświeżanie przypięć po przeliczeniach

**Files:**
- Modify: `modules/products/routes.py` — `_distribute_proxy_shipping_to_client_orders`, `_distribute_customs_vat_to_client_orders`, `update_poland_order_status` (gdy nowy status `anulowane` lub zmiana z `anulowane`), `delete_poland_order`, split (`/api/poland-orders/<id>/split`)
- Test: `tests/test_odswiezanie_przypiec.py`

**Interfaces:**
- Consumes: `odswiez_przypiecia_produktow(product_ids)` z Task 1

- [ ] **Step 1: Testy:**
  - `test_po_przeliczeniu_wysylki_zamowienie_ma_termin` — zamówienie z produktem w partii (z `payment_deadline`), przypięcie ręcznie usunięte, wywołanie `_distribute_proxy_shipping_to_client_orders({pid: Decimal('10')})` → `order.get_shipping_kr_deadline() == partia.payment_deadline`
  - `test_po_naliczeniu_cla_zamowienie_ma_termin_cla` — analogicznie `_distribute_customs_vat_to_client_orders({pid: Decimal('23')})` → `get_customs_vat_deadline()` ustawiony
  - `test_odswiezenie_nie_zmienia_kwot` — zapisz `proxy_shipping_cost`/`customs_vat_sale_cost` wszystkich zamówień przed i po wywołaniu samego `odswiez_przypiecia_produktow` → identyczne
  - `test_anulowanie_partii_przenosi_przypiecia` — dwie partie tego samego produktu, anulowanie pierwszej przez endpoint statusu → przypięcia z pierwszej znikają, zamówienia z kolejki trafiają do drugiej
- [ ] **Step 2:** Uruchom plik → FAIL
- [ ] **Step 3:** Wywołanie `odswiez_przypiecia_produktow(<produkty dotknięte>)` przed `commit` w każdym z wymienionych miejsc (dla dystrybucji: klucze słownika wejściowego; dla partii: `product_id` jej pozycji).
- [ ] **Step 4:** Uruchom plik + `tests/test_poland_order_item_allocation.py` → PASS
- [ ] **Step 5:** Commit `fix(partie): przypięcia do partii odświeżają się razem z kosztami`

### Task 3: Strażnik „kwota bez terminu”

**Files:**
- Modify: `modules/orders/payment_overdue_service.py`, `modules/admin/routes.py` (dashboard + nowa trasa), `templates/admin/dashboard.html`
- Create: `templates/admin/payments/missing_deadline.html` (wzór `overdue.html`; style w tym samym pliku CSS co lista zaległości, light + dark)
- Test: `tests/test_brak_terminu.py`

**Interfaces:**
- Produces: `get_orders_missing_deadline() -> dict` z kluczami `'bledy': list[dict]` i `'preordery_otwarte': list[dict]`; każdy dict: `{'order': Order, 'stage': str, 'stage_label': str, 'amount': Decimal, 'zrodlo': str}`; `zrodlo` = numer partii / nazwa strony / numer zlecenia albo `'brak przypięcia do partii'`
- Trasa: `admin.missing_deadline_list` → `/admin/payments/missing-deadline` (`admin`, `mod`)
- Dashboard: zmienna `missing_deadline_count = len(wynik['bledy'])`

- [ ] **Step 1: Testy:**
  - `test_e2_z_kwota_bez_przypiecia_to_blad` — 4-etapowe, `proxy_shipping_cost=10`, brak przypięć → w `bledy`, `stage == 'shipping_kr'`
  - `test_oplacony_i_pending_nie_licza_sie` — ten sam przypadek z potwierdzeniem `approved` i osobno `pending` → puste `bledy`
  - `test_otwarty_preorder_bez_terminu_informacyjnie` — `pre_order` na stronie `is_fully_closed=False`, `payment_deadline=None` → w `preordery_otwarte`, nie w `bledy`
  - `test_zamkniete_zamowienie_pomijane` — status `anulowane` → nigdzie
  - `test_dashboard_pokazuje_kafelek` — render `admin/dashboard.html` z `missing_deadline_count=3` zawiera „3” i link do `missing_deadline_list`; z `0` kafelka nie ma
- [ ] **Step 2:** Uruchom plik → FAIL
- [ ] **Step 3:** Implementacja: ten sam preload co `get_overdue_orders_summary` (wydziel wspólną funkcję ładującą, bez kopiowania); warunek etapu = `applies`, kwota > 0, status `none`/`rejected`, `deadline is None`; E1 do `bledy` tylko gdy `offer_page.is_fully_closed`, w przeciwnym razie dla `pre_order` do `preordery_otwarte`, dla `exclusive` pomijamy. Kafelek jak „Zaległości płatnicze”: ikona ⚠, tekst „N zamówień ma kwotę bez terminu płatności”, link „Sprawdź →”; dołączyć warunek do `{% if %}` wiersza alertów.
- [ ] **Step 4:** Uruchom plik → PASS
- [ ] **Step 5:** Commit `feat(płatności): kafelek i lista „kwota bez terminu”`

> Po Task 3 — punkt kontrolny: kontroler uruchamia pełny pytest, scala lokalnie, pyta Karolinę o wypchnięcie cz. 1+2.

### Task 4: `po_zmianie_terminu` + mail

**Files:**
- Create: `utils/payment_deadlines.py`, `templates/emails/payment_deadline_changed.html`
- Modify: `utils/email_sender.py` (nowe `prepare_payment_deadline_changed_email`), `modules/orders/routes.py:2249` (klucz przełącznika + etykieta „Zmiana terminu płatności”)
- Test: `tests/test_po_zmianie_terminu.py`

**Interfaces:**
- Produces: `po_zmianie_terminu(etap: str, order_ids: Iterable[int], nowy_termin: datetime) -> int` — `etap` ∈ klucze `STAGE_DEFINITIONS`; zwraca liczbę zakolejkowanych maili; robi commit kasowania logów **przed** wysyłką; wysyła `send_email_batch` (asynchronicznie) — wołać po commicie zmiany terminu
- Produces: `prepare_payment_deadline_changed_email(user_email, user_name, pozycje: list[dict], log_context=None)`; `pozycje` = `[{'order_number', 'stage_label', 'amount', 'deadline', 'url'}]`; temat: „Nowy termin płatności — ThunderOrders”

- [ ] **Step 1: Testy** (monkeypatch `utils.email_sender.send_email_batch`, zbieraj wiadomości):
  - `test_kasuje_tylko_logi_przed_terminem_tego_etapu` — logi: `before_deadline`/`customs_vat`, `before_deadline`/`shipping_kr`, `after_order_placed`/`product`, `deadline_exceeded` → po `po_zmianie_terminu('customs_vat', ...)` zostają trzy ostatnie
  - `test_jeden_mail_na_klientke` — klientka z 3 zamówieniami → 1 wiadomość, 3 pozycje w treści
  - `test_bez_maila_dla_oplaconych_i_pending` → 0 wiadomości
  - `test_bez_maila_gdy_efektywny_termin_inny` — zamówienie w dwóch partiach, wcześniejsza ma wcześniejszy termin, zmiana późniejszej → 0 wiadomości, logi nietknięte
  - `test_przelacznik_wylaczony` — `email_notifications_config = {'notify_payment_deadline_changed': False}` → 0 wiadomości, logi i tak skasowane
  - `test_szablon_renderuje` — render w `app.test_request_context()` zawiera numer zamówienia i datę w formacie `02.12.2026 23:59`
- [ ] **Step 2:** Uruchom plik → FAIL
- [ ] **Step 3:** Implementacja; efektywny termin porównywać przez getter z `STAGE_DEFINITIONS[etap]['deadline'](order) == nowy_termin`; grupowanie po `order.user_id`; wpis `log_activity(action='payment_deadline_changed', entity_type='order', ...)` per zamówienie. Szablon prosty, po polsku, jak `payment_reminder.html`.
- [ ] **Step 4:** Uruchom plik → PASS
- [ ] **Step 5:** Commit `feat(płatności): mail o zmianie terminu i odnowienie przypomnień`

### Task 5: Zmiana terminów E2/E3 w partii PL

**Files:**
- Modify: `modules/products/routes.py` (nowy endpoint; `update-poland-customs-vat` — po zapisie, gdy `customs_payment_deadline` się zmienił), `templates/admin/warehouse/stock_orders.html` (przycisk obok „Podziel partię” + modal), `static/js/pages/admin/stock-orders.js`, `static/css/components/modals.css`
- Test: `tests/test_terminy_partii.py`

**Interfaces:**
- Consumes: `po_zmianie_terminu` (Task 4)
- Produces: `PUT /admin/products/api/poland-orders/<id>/deadlines`, JSON `{payment_deadline?: 'RRRR-MM-DDTGG:MM', customs_payment_deadline?: ...}` → `{success, mails}`; dla E2 pusta wartość → 400 „Termin płatności za wysyłkę jest wymagany.”; dla E3 pusta → zapis None bez maila

- [ ] **Step 1: Testy:**
  - `test_zmiana_e2_wola_po_zmianie_terminu` — monkeypatch `utils.payment_deadlines.po_zmianie_terminu`, wywołanie z etapem `'shipping_kr'` i zamówieniami z przypięć partii
  - `test_ten_sam_termin_bez_wywolania` — wysłanie obecnej wartości → 0 wywołań
  - `test_termin_w_przeszlosci_odmowa` → 400
  - `test_e2_pusty_odmowa` → 400
  - `test_mod_ma_dostep_klient_nie` → 200 / 403
  - `node --check static/js/pages/admin/stock-orders.js`
- [ ] **Step 2:** Uruchom plik → FAIL
- [ ] **Step 3:** Endpoint + modal „Terminy płatności” (dwa pola `datetime-local`, wartości z `data-*` wiersza partii w czasie polskim, pole E3 `disabled` gdy partia ma ustalone „bez cła”); toast po zapisie: „Zapisano. Maile do klientek: N”.
- [ ] **Step 4:** Uruchom plik → PASS
- [ ] **Step 5:** Commit `feat(partie): zmiana terminów wysyłki z Korei i cła w partii`

### Task 6: E4 — zmiana terminu w zleceniu wysyłki

**Files:**
- Modify: `modules/orders/routes.py` (`_zapisz_zlecenie_wysylki`, ~4279)
- Test: `tests/test_termin_zlecenia_wysylki.py`

- [ ] **Step 1: Testy:** zmiana na nowy niepusty termin → `po_zmianie_terminu('domestic_shipping', <id zamówień zlecenia>, nowy)` wywołane raz po commicie; ten sam termin / pusty → bez wywołania
- [ ] **Step 2:** FAIL → **Step 3:** zapamiętaj stary termin, po udanym commicie zapisu zlecenia wywołaj, gdy różny i niepusty → **Step 4:** PASS
- [ ] **Step 5:** Commit `feat(wysyłki): zmiana terminu wysyłki PL informuje klientkę`

### Task 7: Termin na otwartej stronie sprzedaży

**Files:**
- Modify: `modules/admin/offers.py` (nowa trasa; zamykanie strony bez zmian w walidacji), `templates/admin/offers/edit.html` (pole + przycisk pod „Data zakończenia”), `static/js/pages/admin/offer-builder.js` (obsługa przycisku, poza autozapisem), `templates/admin/offers/_close_modal.html` / `static/js/pages/admin/offer-close-modal.js` (wstępne wypełnienie)
- Test: `tests/test_termin_strony.py`

**Interfaces:**
- Consumes: `po_zmianie_terminu` (Task 4)
- Produces: `POST /admin/offers/<id>/payment-deadline`, JSON `{payment_deadline: 'RRRR-MM-DDTGG:MM' | null}` → `{success, mails}`

- [ ] **Step 1: Testy:**
  - `test_ustawienie_terminu_wola_maile_dla_nieoplaconych` — strona pre-order z 2 zamówieniami (1 opłacone) → `po_zmianie_terminu('product', [id nieopłaconego i opłaconego], termin)` (filtr statusu robi funkcja z Task 4)
  - `test_wyczyszczenie_bez_maila` → `payment_deadline is None`, 0 wywołań
  - `test_przeszlosc_odmowa` → 400
  - `test_zamkniecie_strony_nie_wysyla_maila_o_zmianie` — `close-complete` z terminem → `po_zmianie_terminu` nie wywołane
  - `test_okno_zamkniecia_wypelnione` — render edytora z `payment_deadline` ustawionym → `data-payment-deadline` z wartością w czasie polskim
  - `node --check` dla obu plików JS
- [ ] **Step 2:** FAIL → **Step 3:** implementacja → **Step 4:** PASS
- [ ] **Step 5:** Commit `feat(oferty): termin płatności na otwartej stronie sprzedaży`

> Po Task 7 — kontroler: pełny pytest, przegląd całej gałęzi, scalenie lokalne, pytanie o wypchnięcie cz. 3+4.
