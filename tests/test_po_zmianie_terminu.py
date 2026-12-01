"""po_zmianie_terminu — odnowienie przypomnień i jeden mail na klientkę."""
import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

NOWY = datetime(2026, 12, 2, 22, 59, tzinfo=timezone.utc)  # 02.12.2026 23:59 czasu PL


@pytest.fixture
def wyslane(monkeypatch):
    """Zbiera wiadomości przekazane do send_email_batch."""
    zebrane = []
    monkeypatch.setattr('utils.email_sender.send_email_batch',
                        lambda messages: zebrane.extend(messages))
    return zebrane


def _partia(db, make_product, order, deadline, n):
    from modules.products.models import (ProxyOrder, ProxyOrderItem, PolandOrder,
                                         PolandOrderItem, PolandOrderItemOrder)
    product = make_product()
    proxy = ProxyOrder(order_number=f'PRX/T{n}', order_type='proxy')
    db.session.add(proxy)
    db.session.flush()
    pi = ProxyOrderItem(proxy_order_id=proxy.id, product_id=product.id, quantity=1,
                        unit_price=Decimal('10'), total_price=Decimal('10'))
    db.session.add(pi)
    db.session.flush()
    po = PolandOrder(order_number=f'PRX/PL/T{n}', proxy_order_id=proxy.id,
                     status='zamowione', customs_payment_deadline=deadline)
    db.session.add(po)
    db.session.flush()
    item = PolandOrderItem(poland_order_id=po.id, proxy_order_item_id=pi.id,
                           product_id=product.id, quantity=1)
    db.session.add(item)
    db.session.flush()
    db.session.add(PolandOrderItemOrder(poland_order_item_id=item.id, order_id=order.id, quantity=1))
    db.session.commit()
    return po


def _zamowienie_e3(db, make_user, make_order, make_product, user=None, n=1, termin=NOWY, **kw):
    user = user or make_user()
    order = make_order(user, order_type='pre_order', customs_vat_sale_cost=Decimal('50.00'), **kw)
    _partia(db, make_product, order, termin, n)
    return order


def _wylacz(db):
    from modules.auth.models import Settings
    from utils.email_manager import EmailManager
    Settings.set_value('email_notifications_config',
                       json.dumps({'notify_payment_deadline_changed': False}), type='json')
    db.session.commit()
    EmailManager.clear_email_config_cache()


def _logi(db, order, config_id=None):
    from modules.offers.reminder_models import PaymentReminderConfig, PaymentReminderLog
    cfg_b = PaymentReminderConfig(reminder_type='before_deadline', hours=24, enabled=True)
    cfg_a = PaymentReminderConfig(reminder_type='after_order_placed', hours=24, enabled=True)
    db.session.add_all([cfg_b, cfg_a])
    db.session.flush()
    db.session.add_all([
        PaymentReminderLog(order_id=order.id, config_id=cfg_b.id, stage='customs_vat', reminder_type='before_deadline'),
        PaymentReminderLog(order_id=order.id, config_id=cfg_b.id, stage='shipping_kr', reminder_type='before_deadline'),
        PaymentReminderLog(order_id=order.id, config_id=cfg_a.id, stage='product', reminder_type='after_order_placed'),
        PaymentReminderLog(order_id=order.id, config_id=None, stage='customs_vat', reminder_type='deadline_exceeded'),
    ])
    db.session.commit()


def test_kasuje_tylko_logi_przed_terminem_tego_etapu(app, db, make_user, make_order, make_product, wyslane):
    from modules.offers.reminder_models import PaymentReminderLog
    from utils.payment_deadlines import po_zmianie_terminu

    order = _zamowienie_e3(db, make_user, make_order, make_product)
    _logi(db, order)

    with app.test_request_context():
        po_zmianie_terminu('customs_vat', [order.id], NOWY)

    zostaly = {(l.reminder_type, l.stage) for l in PaymentReminderLog.query.all()}
    assert zostaly == {('before_deadline', 'shipping_kr'),
                       ('after_order_placed', 'product'),
                       ('deadline_exceeded', 'customs_vat')}


def test_jeden_mail_na_klientke(app, db, make_user, make_order, make_product, wyslane):
    from utils.payment_deadlines import po_zmianie_terminu

    user = make_user(email='klientka@example.com')
    orders = [_zamowienie_e3(db, make_user, make_order, make_product, user=user, n=i) for i in range(1, 4)]

    with app.test_request_context():
        ile = po_zmianie_terminu('customs_vat', [o.id for o in orders], NOWY)

    assert ile == 1
    assert len(wyslane) == 1
    assert wyslane[0].recipients == ['klientka@example.com']
    for o in orders:
        assert o.order_number in wyslane[0].html


def test_bez_maila_dla_oplaconych_i_pending(app, db, make_user, make_order, make_product, wyslane):
    from modules.orders.models import PaymentConfirmation
    from utils.payment_deadlines import po_zmianie_terminu

    o_pending = _zamowienie_e3(db, make_user, make_order, make_product, n=1)
    o_approved = _zamowienie_e3(db, make_user, make_order, make_product, n=2)
    for o, st in ((o_pending, 'pending'), (o_approved, 'approved')):
        db.session.add(PaymentConfirmation(order_id=o.id, payment_stage='customs_vat',
                                           amount=Decimal('50.00'), status=st,
                                           proof_file='x.jpg'))
    db.session.commit()
    assert o_pending.stage_3_status == 'pending' and o_approved.stage_3_status == 'approved'

    with app.test_request_context():
        ile = po_zmianie_terminu('customs_vat', [o_pending.id, o_approved.id], NOWY)

    assert ile == 0
    assert wyslane == []


def test_bez_maila_gdy_efektywny_termin_inny(app, db, make_user, make_order, make_product, wyslane):
    from modules.offers.reminder_models import PaymentReminderLog
    from utils.payment_deadlines import po_zmianie_terminu

    wczesniejszy = datetime(2026, 11, 20, 22, 59, tzinfo=timezone.utc)
    order = _zamowienie_e3(db, make_user, make_order, make_product, n=1, termin=wczesniejszy)
    _partia(db, make_product, order, NOWY, 2)  # druga, późniejsza partia — to ją zmieniono
    _logi(db, order)

    with app.test_request_context():
        ile = po_zmianie_terminu('customs_vat', [order.id], NOWY)

    assert ile == 0
    assert wyslane == []
    assert PaymentReminderLog.query.count() == 4


def test_przelacznik_wylaczony(app, db, make_user, make_order, make_product, wyslane):
    from modules.offers.reminder_models import PaymentReminderLog
    from utils.payment_deadlines import po_zmianie_terminu

    order = _zamowienie_e3(db, make_user, make_order, make_product)
    _logi(db, order)
    _wylacz(db)

    with app.test_request_context():
        ile = po_zmianie_terminu('customs_vat', [order.id], NOWY)

    assert ile == 0
    assert wyslane == []
    assert PaymentReminderLog.query.count() == 3


def test_szablon_renderuje(app):
    from utils.email_sender import prepare_payment_deadline_changed_email

    with app.test_request_context():
        msg = prepare_payment_deadline_changed_email(
            'a@example.com', 'Ania',
            [{'order_number': 'PO/00000042', 'stage_label': 'Cło/VAT', 'amount': Decimal('50.00'),
              'deadline': NOWY, 'url': 'https://example.com/o/42'}])

    assert msg.subject == 'Nowy termin płatności — ThunderOrders'
    assert 'PO/00000042' in msg.html
    assert '02.12.2026 23:59' in msg.html


def test_none_nic_nie_robi(app, db, make_user, make_order, make_product, wyslane):
    from modules.offers.reminder_models import PaymentReminderLog
    from utils.payment_deadlines import po_zmianie_terminu

    order = _zamowienie_e3(db, make_user, make_order, make_product)
    _logi(db, order)
    przed = PaymentReminderLog.query.count()

    assert po_zmianie_terminu('customs_vat', [order.id], None) == 0
    assert PaymentReminderLog.query.count() == przed
    assert wyslane == []


def test_naive_odrzucony(app, db, make_user, make_order, make_product, wyslane):
    from utils.payment_deadlines import po_zmianie_terminu

    order = _zamowienie_e3(db, make_user, make_order, make_product)
    with pytest.raises(ValueError):
        po_zmianie_terminu('customs_vat', [order.id], datetime(2026, 12, 2, 22, 59))
