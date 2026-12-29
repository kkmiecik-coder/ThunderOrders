"""Wspólna reakcja na zmianę terminu płatności (partia PL, zlecenie wysyłki, strona oferty).

Wołać PO commicie zmiany terminu. Funkcja porządkuje przypomnienia „przed terminem”
dla zmienionych etapów i wysyła każdej klientce JEDEN mail o nowych terminach —
także gdy jedna zmiana admina dotyka kilku etapów (E2 + E3) albo kilku partii.
"""
import json
from collections.abc import Iterable
from datetime import datetime, timedelta

from flask import current_app, has_request_context, request, url_for

from extensions import db
from utils.timeutil import utcnow


def po_zmianie_terminu(etap, order_ids, nowy_termin):
    """Jedna zmiana terminu jednego etapu — skrót do `po_zmianie_terminow`."""
    return po_zmianie_terminow([(etap, order_ids, nowy_termin)])


def _aktualny_admin_id():
    """Id zalogowanej osoby (admin/mod), gdy wołamy z requestu; None dla crona."""
    if not has_request_context():
        return None
    try:
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            return current_user.id
    except Exception:
        return None
    return None


def po_zmianie_terminow(zmiany: list[tuple[str, Iterable[int], datetime]]) -> int:
    """Porządkuje przypomnienia i powiadamia klientki o nowych terminach.

    Args:
        zmiany: lista krotek (etap, order_ids, nowy_termin); etap to klucz z
            STAGE_DEFINITIONS ('product', 'shipping_kr', 'customs_vat',
            'domestic_shipping'), nowy_termin aware UTC (None = krotka pomijana).

    Dla każdej krotki: bierze zamówienia, których efektywny termin etapu to teraz
    `nowy_termin` (zamówienia zamknięte — anulowane i zwroty — nigdy), porządkuje
    ich logi przypomnień „przed terminem” i zapisuje wpis w dzienniku aktywności.
    Potem wysyła JEDEN mail na klientkę z listą wszystkich jej (zamówienie, etap).

    Logi przypomnień (per reguła „X godzin przed terminem”):
    - reguła włączona, jej moment przed nowym terminem jeszcze przed nami → log
      kasowany, przypomnienie wyjdzie ponownie;
    - reguła włączona, jej moment już minął → log musi istnieć, żeby cron nie wysłał
      zaległego przypomnienia zaraz po mailu „nowy termin”;
    - reguła wyłączona (albo usunięta) → log kasowany, zadziała po ponownym włączeniu.
    Logów `after_order_placed` i `deadline_exceeded` nie ruszamy.

    Zwraca liczbę zakolejkowanych maili. Wszystkie zmiany w bazie idą jednym commitem
    przed wysyłką.
    """
    from sqlalchemy import and_, or_

    from modules.admin.models import ActivityLog
    from modules.orders.models import Order
    from modules.orders.payment_overdue_service import STAGE_DEFINITIONS
    from modules.offers.reminder_models import PaymentReminderConfig, PaymentReminderLog
    from utils.email_manager import EmailManager, kontekst_zamowienia
    from utils.email_sender import prepare_payment_deadline_changed_email, send_email_batch
    from utils.offer_closure import CLOSED_ORDER_STATUSES

    gotowe = []
    for etap, order_ids, nowy_termin in zmiany:
        if nowy_termin is None:
            continue
        if nowy_termin.tzinfo is None:
            raise ValueError('nowy_termin musi być aware (UTC)')
        STAGE_DEFINITIONS[etap]  # nieznany etap → KeyError od razu
        ids = list(dict.fromkeys(order_ids))
        if ids:
            gotowe.append((etap, ids, nowy_termin))
    if not gotowe:
        return 0

    wszystkie_ids = {oid for _, ids, _ in gotowe for oid in ids}
    orders = {o.id: o for o in Order.query.filter(
        Order.id.in_(wszystkie_ids),
        ~Order.status.in_(CLOSED_ORDER_STATUSES),
    ).all()}

    # Efektywny termin zamówienia to najwcześniejszy z partii/zleceń — jeśli zmiana
    # go nie dotyka, klientka nie ma o czym wiedzieć i przypomnienia zostają.
    dotkniete = []  # [(order, etap, termin)], każda para (zamówienie, etap) raz
    widziane = set()
    for etap, ids, nowy_termin in gotowe:
        definicja = STAGE_DEFINITIONS[etap]
        for oid in ids:
            o = orders.get(oid)
            if o is None or (oid, etap) in widziane:
                continue
            if definicja['applies'](o) and definicja['deadline'](o) == nowy_termin:
                widziane.add((oid, etap))
                dotkniete.append((o, etap, nowy_termin))
    if not dotkniete:
        return 0

    # --- Dane do maila — czytane PRZED commitem (po nim obiekty są wygaszone) ---
    maile_wlaczone = EmailManager.is_email_enabled('notify_payment_deadline_changed')
    per_klientka = {}  # user_id -> {'email', 'name', 'log_context', 'pozycje': [...]}
    if maile_wlaczone:
        for o, etap, nowy_termin in dotkniete:
            definicja = STAGE_DEFINITIONS[etap]
            if definicja['status'](o) in ('pending', 'approved'):
                continue
            kwota = definicja['amount'](o)
            if not kwota or kwota <= 0:
                continue
            if not o.customer_email:
                continue
            klientka = per_klientka.setdefault(o.user_id, {
                'email': o.customer_email,
                'name': o.customer_name,
                'log_context': kontekst_zamowienia(o),
                'pozycje': [],
            })
            klientka['pozycje'].append({
                'order_number': o.order_number,
                'stage_label': definicja['label'],
                'amount': kwota,
                'deadline': nowy_termin,
                'url': url_for('orders.client_detail', order_id=o.id, _external=True),
            })

    # --- Logi przypomnień „przed terminem” ---
    teraz = utcnow()
    reguly = PaymentReminderConfig.query.filter_by(reminder_type='before_deadline').all()
    ids_regul = [r.id for r in reguly]

    grupy = {}  # (etap, termin) -> [order_id]
    for o, etap, nowy_termin in dotkniete:
        grupy.setdefault((etap, nowy_termin), []).append(o.id)

    for (etap, nowy_termin), ids in grupy.items():
        do_ponowienia = [r.id for r in reguly
                         if not r.enabled or nowy_termin - timedelta(hours=r.hours) > teraz]
        minione = [r.id for r in reguly
                   if r.enabled and nowy_termin - timedelta(hours=r.hours) <= teraz]

        PaymentReminderLog.query.filter(
            PaymentReminderLog.order_id.in_(ids),
            PaymentReminderLog.stage == etap,
            or_(
                PaymentReminderLog.config_id.in_(do_ponowienia),
                # wpis „przed terminem” reguły, której już nie ma
                and_(PaymentReminderLog.reminder_type == 'before_deadline',
                     or_(PaymentReminderLog.config_id.is_(None),
                         ~PaymentReminderLog.config_id.in_(ids_regul))),
            ),
        ).delete(synchronize_session=False)

        if minione:
            juz_sa = {(oid, cid) for oid, cid in db.session.query(
                PaymentReminderLog.order_id, PaymentReminderLog.config_id).filter(
                PaymentReminderLog.order_id.in_(ids),
                PaymentReminderLog.stage == etap,
                PaymentReminderLog.config_id.in_(minione),
            ).all()}
            for oid in ids:
                for cid in minione:
                    if (oid, cid) not in juz_sa:
                        db.session.add(PaymentReminderLog(
                            order_id=oid, config_id=cid, stage=etap,
                            reminder_type='before_deadline'))

    # --- Dziennik aktywności (jak log_activity, ale bez commita na każdy wpis) ---
    admin_id = _aktualny_admin_id()
    ip_address = user_agent = None
    if has_request_context():
        ip_address = request.remote_addr
        user_agent = (request.headers.get('User-Agent', '') or '')[:500]
    for o, etap, nowy_termin in dotkniete:
        db.session.add(ActivityLog(
            user_id=admin_id,
            action='payment_deadline_changed',
            entity_type='order',
            entity_id=o.id,
            new_value=json.dumps({'stage': etap, 'deadline': nowy_termin.isoformat()},
                                 ensure_ascii=False),
            ip_address=ip_address,
            user_agent=user_agent,
        ))

    db.session.commit()

    if not maile_wlaczone:
        current_app.logger.info(
            "Email notification 'notify_payment_deadline_changed' is disabled, skipping")
        return 0

    messages = []
    for klientka in per_klientka.values():
        msg = prepare_payment_deadline_changed_email(
            user_email=klientka['email'],
            user_name=klientka['name'],
            pozycje=klientka['pozycje'],
            log_context=klientka['log_context'],
        )
        if msg:
            messages.append(msg)

    if messages:
        send_email_batch(messages)
    return len(messages)


def ponow_przypomnienia_o_doplacie(etap, order_ids):
    """Kasuje logi przypomnień „przed terminem” etapu, w którym doszła dopłata.

    Klientka mogła dostać przypomnienie o pierwszej części (np. wysyłka wcześniejszej
    partii) — bez skasowania logu cron uznałby, że o dopłacie też już przypomniał.
    Nie commituje: działa w transakcji, która zmienia koszt.
    """
    from modules.offers.reminder_models import PaymentReminderConfig, PaymentReminderLog

    if not order_ids:
        return
    reguly = [rid for (rid,) in db.session.query(PaymentReminderConfig.id).filter_by(
        reminder_type='before_deadline')]
    PaymentReminderLog.query.filter(
        PaymentReminderLog.order_id.in_(order_ids),
        PaymentReminderLog.stage == etap,
        PaymentReminderLog.config_id.in_(reguly),
    ).delete(synchronize_session=False)
