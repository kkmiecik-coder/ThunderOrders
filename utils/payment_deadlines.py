"""Wspólna reakcja na zmianę terminu płatności (partia PL, zlecenie wysyłki, strona oferty).

Wołać PO commicie zmiany terminu. Funkcja odnawia przypomnienia „przed terminem”
dla danego etapu i wysyła klientkom jeden mail o nowym terminie.
"""
from flask import current_app, url_for

from extensions import db


def po_zmianie_terminu(etap, order_ids, nowy_termin):
    """Odnawia przypomnienia i powiadamia klientki o nowym terminie etapu.

    Args:
        etap: klucz z STAGE_DEFINITIONS ('product', 'shipping_kr', 'customs_vat',
            'domestic_shipping').
        order_ids: id zamówień dotkniętych zmianą.
        nowy_termin: nowy termin (aware UTC).

    Zwraca liczbę zakolejkowanych maili (jeden na klientkę). Kasowanie logów jest
    zatwierdzane (commit) przed wysyłką. Wpisy 'deadline_exceeded' (config_id NULL)
    nie są ruszane.
    """
    from modules.orders.models import Order
    from modules.orders.payment_overdue_service import STAGE_DEFINITIONS
    from modules.offers.reminder_models import PaymentReminderLog
    from utils.activity_logger import log_activity
    from utils.email_manager import EmailManager, kontekst_zamowienia
    from utils.email_sender import prepare_payment_deadline_changed_email, send_email_batch

    if nowy_termin is None:
        return 0
    if nowy_termin.tzinfo is None:
        raise ValueError('nowy_termin musi być aware (UTC)')

    order_ids = list(dict.fromkeys(order_ids))
    if not order_ids:
        return 0
    definicja = STAGE_DEFINITIONS[etap]

    orders = Order.query.filter(Order.id.in_(order_ids)).all()
    # Efektywny termin zamówienia to najwcześniejszy z partii/zleceń — jeśli zmiana
    # go nie dotyka, klientka nie ma o czym wiedzieć i przypomnienia zostają.
    dotkniete = [o for o in orders
                 if definicja['applies'](o) and definicja['deadline'](o) == nowy_termin]
    if not dotkniete:
        return 0

    PaymentReminderLog.query.filter(
        PaymentReminderLog.order_id.in_([o.id for o in dotkniete]),
        PaymentReminderLog.stage == etap,
        PaymentReminderLog.reminder_type == 'before_deadline',
    ).delete(synchronize_session=False)
    db.session.commit()

    for o in dotkniete:
        log_activity(
            user=None,
            action='payment_deadline_changed',
            entity_type='order',
            entity_id=o.id,
            new_value={'stage': etap, 'deadline': nowy_termin.isoformat()},
        )

    if not EmailManager.is_email_enabled('notify_payment_deadline_changed'):
        current_app.logger.info(
            "Email notification 'notify_payment_deadline_changed' is disabled, skipping")
        return 0

    per_klientka = {}
    for o in dotkniete:
        if definicja['status'](o) in ('pending', 'approved'):
            continue
        kwota = definicja['amount'](o)
        if not kwota or kwota <= 0:
            continue
        if not o.customer_email:
            continue
        per_klientka.setdefault(o.user_id, []).append(o)

    messages = []
    for klientka_orders in per_klientka.values():
        pierwsza = klientka_orders[0]
        pozycje = [{
            'order_number': o.order_number,
            'stage_label': definicja['label'],
            'amount': definicja['amount'](o),
            'deadline': nowy_termin,
            'url': url_for('orders.client_detail', order_id=o.id, _external=True),
        } for o in klientka_orders]
        msg = prepare_payment_deadline_changed_email(
            user_email=pierwsza.customer_email,
            user_name=pierwsza.customer_name,
            pozycje=pozycje,
            log_context=kontekst_zamowienia(pierwsza),
        )
        if msg:
            messages.append(msg)

    if messages:
        send_email_batch(messages)
    return len(messages)
