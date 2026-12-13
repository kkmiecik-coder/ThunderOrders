# WMS: plakietka „CAŁY ALBUM / SAMO INCL” przy pozycjach exclusive

Data: 2026-12-13
Gałąź: `feat/wms-album-vs-incl`

## Po co

Karolina przy zbieraniu i pakowaniu w WMS-ie nie widzi, czy klientka zamówiła cały
album, czy samo incl. Dziś musi wchodzić w zamówienie i tego szukać. Jej słowa:
„żeby się mi wyświetlało, czy to był tylko inclusion, czy to był cały album”.

## Skąd dane

`OrderItem.incl_only_quantity` (projekt `2026-08-31-wysylka-album-vs-incl-design.md`):
ile sztuk pozycji to samo incl, reszta to albumy. Ustawiane tylko w oknie
„Zamówienie do Polski” (także przełącznikiem „cała paczka na samo incl”, który jest
tylko skrótem wpisującym te same liczby). Nic w bazie się nie zmienia.

## Warianty (wybór Karoliny: B)

- A — plakietka tylko przy „samo incl”, brak plakietki = album. Odrzucone: brak
  plakietki jest niejednoznaczny.
- **B — przy każdej pozycji exclusive plakietka w dwóch kolorach: „CAŁY ALBUM ×N”
  i/lub „SAMO INCL ×N”; przy mieszanych obie naraz.** Wybrane.
- C — B plus podsumowanie na poziomie zamówienia. Odrzucone: więcej pracy, mała
  wartość przy 1–2 produktach w paczce.

## Projekt

- `OrderItem.album_incl_split` → `(albumy, samo_incl)` albo `None`, gdy nie dotyczy.
  Dotyczy tylko: zamówienie `exclusive`, pozycja z produktem z katalogu (nie custom,
  nie gratis), ilość > 0. `samo_incl = min(incl_only_quantity, quantity)`.
- `_build_session_data` (modules/orders/wms.py) dokłada do pozycji `album_quantity`
  i `incl_quantity` (obie `None`, gdy nie dotyczy). Aktualizacje przez Socket.IO
  podmieniają tylko pola zbierania, więc nowe pola zostają w stanie strony.
- Ekrany:
  - sesja WMS na komputerze (`wms.js`): kolejka zamówień po lewej (lista produktów
    w karcie) i karta produktu z licznikiem,
  - sesja WMS na telefonie (`wms-mobile.js`): karta produktu,
  - lista zleceń WMS (`wms_dashboard.html`, rozwijane „Pokaż”) — ten sam znaczek.
- Kolory: album niebieski, samo incl fioletowy (jak istniejące `size-badge--incl`).
  CSS w wersji jasnej i ciemnej.

## Decyzje wykonawcy (do sprawdzenia)

- Bez plakietki: pozycje custom (np. pełny set dodany ręcznie) i gratisy — dla nich
  „samo incl” nie da się oznaczyć w oknie partii, więc „CAŁY ALBUM” byłby zgadywaniem.
- Pozycja z partii sprzed 31.08.2026 albo nieoznaczona pokaże „CAŁY ALBUM” — to wiedza
  systemu, Karolina o tym wie.
- Nie-albumowe produkty w zamówieniu exclusive (jeśli się zdarzą) też dostaną
  „CAŁY ALBUM” — wariant B tak zakłada.
