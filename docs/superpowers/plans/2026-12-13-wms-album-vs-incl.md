# WMS: plakietka „CAŁY ALBUM / SAMO INCL” — plan wdrożenia

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (wybrane: native). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** W WMS-ie przy każdej pozycji exclusive widać „CAŁY ALBUM ×N” i/lub „SAMO INCL ×N”.

**Architecture:** Model liczy podział z istniejącego `incl_only_quantity`; dane sesji WMS niosą dwie liczby; JS (komputer + telefon) i szablon listy zleceń rysują plakietki.

**Tech Stack:** Flask, Jinja, vanilla JS, CSS (jasny + ciemny).

**Spec:** `docs/superpowers/specs/2026-12-13-wms-album-vs-incl-design.md`

## Global Constraints

- Teksty plakietek dokładnie: `CAŁY ALBUM ×N`, `SAMO INCL ×N`.
- CSS zawsze w wersji jasnej i ciemnej. Teksty w JS przez `textContent`.
- Bez migracji — nic w bazie się nie zmienia.

## Review Focus

- `incl_only_quantity` większe niż `quantity` (pole dotyczy całego zamówienia) → przycięte do `quantity`, nigdy ujemne albumy.
- Pre-order / on-hand → brak plakietki.
- Pozycja custom albo gratis w exclusive → brak plakietki.
- Aktualizacja licznika przez Socket.IO nie gubi plakietek (podmienia tylko pola zbierania — bez zmian w kodzie).
- Długa nazwa w wąskiej karcie kolejki (`white-space: nowrap`) → plakietka nie rozwala układu.

---

### Task 1: Podział w modelu + dane sesji WMS

**Files:** Modify `modules/orders/models.py` (OrderItem), `modules/orders/wms.py:_build_session_data`. Test: `tests/test_wms_album_incl.py`.

**Produces:** `OrderItem.album_incl_split -> tuple[int, int] | None`; pozycje w `_build_session_data` mają `album_quantity: int|None`, `incl_quantity: int|None`.

- [ ] Testy: exclusive 2 szt. incl 0 → `(2, 0)`; incl 1 → `(1, 1)`; incl 5 przy 2 szt. → `(0, 2)`; pre_order → `None`; custom → `None`; gratis → `None`; `_build_session_data` zwraca `album_quantity`/`incl_quantity`.
- [ ] Uruchom — FAIL. Zaimplementuj. Uruchom — PASS. Commit.

### Task 2: Plakietki w sesji WMS (komputer + telefon)

**Files:** `static/js/pages/admin/wms.js` (createOrderCard, createItemCard), `static/js/pages/admin/wms-mobile.js` (karta pozycji), `static/css/pages/admin/wms.css`, `static/css/pages/admin/wms-mobile.css`.

**Consumes:** `item.album_quantity`, `item.incl_quantity`.

- [ ] Funkcja `albumInclBadges(item) -> HTMLElement|null` (w każdym pliku JS osobno, pliki nie dzielą modułów): kontener `.wms-ai-badges` z `span.wms-ai-badge.wms-ai-badge--album` / `--incl`; pomija liczbę 0; `null` gdy oba pola `null`.
- [ ] `node --check` obu plików. Commit.

### Task 3: Plakietki na liście zleceń WMS

**Files:** nowy `templates/admin/orders/_album_incl_badges.html` (makro), `templates/admin/orders/wms_dashboard.html` (2 miejsca „Pokaż”), `static/css/pages/admin/wms-dashboard.css`. Test w `tests/test_wms_album_incl.py`: GET `/admin/orders/wms` zawiera `CAŁY ALBUM ×1` i `SAMO INCL ×1`.

- [ ] Test FAIL → implementacja → PASS. Commit.

### Task 4: Pełne testy, scalenie lokalnie do main (bez pushu)
