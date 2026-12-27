# WMS: dorzuć zamówienie do paczki — plan

> Wykonanie: natywnie w tej sesji (TDD), gałąź `feat/wms-dorzuc-zamowienie`.

**Spec:** docs/superpowers/specs/2026-12-27-wms-dorzuc-zamowienie-design.md

1. Serwis `modules/orders/dorzucanie.py` (bez commitów):
   `blokada_zlecenia(sr) -> str|None`, `kandydaci_do_dorzucenia(sr) -> list[dict]`
   (`id, order_number, status_display_name, items_count, total_amount, gotowe, powod`),
   `dorzuc_zamowienie(sr, order, doplata=Decimal('0')) -> list[WmsSession]` (rzuca `DorzucanieError`),
   `powiadom_o_dorzuceniu(sr, order, doplata)`. Testy: tests/test_wms_dorzuc_zamowienie.py.
2. Trasy w modules/orders/wms.py: GET/POST `/admin/orders/shipping-requests/<sr_id>/dorzuc-zamowienie`
   (admin/mod) i GET/POST `/wms/mobile/<token>/dorzuc-zamowienie/<sr_id>` (token sesji, zlecenie
   musi być w sesji). POST: `{order_id, doplata, powiadom}` → commit, log_activity, emit
   `session_state`, powiadomienie.
3. Mail: `EmailManager.notify_order_added_to_shipping_request`, `send_order_added_to_shipping_request_email`,
   szablon `templates/emails/shipping_request_order_added.html`.
4. UI: partial `_dorzuc_zamowienie_modal.html`, `static/js/pages/admin/wms-dorzuc.js`, style modalu
   w `static/css/components/modals.css` (jasny+ciemny); przyciski: wms_dashboard.html, wms.js (grupa SR),
   wms-mobile.js. Bump CACHE_VERSION osobnym commitem.
5. Pełny pytest w tle, scalenie lokalnie do main.
