"""Usunięcie zamówienia, do którego poszło przypomnienie o płatności.

23.12.2026: usuwanie pustego EX/4313 z panelu kończyło się błędem 500 —
wpis w payment_reminder_logs (order_id NOT NULL) nie był kasowany razem
z zamówieniem, więc SQLAlchemy próbował wpisać mu order_id = NULL.
"""


def test_usuniecie_zamowienia_kasuje_log_przypomnien(db, client, login, make_user, make_order):
    from modules.offers.reminder_models import PaymentReminderLog
    from modules.orders.models import Order

    order = make_order(user=make_user())
    db.session.add(PaymentReminderLog(order_id=order.id, reminder_type='deadline_exceeded'))
    db.session.commit()
    order_id = order.id

    login(make_user(role='admin', email='admin-usun@example.com', profile_completed=True))
    odp = client.delete(f'/admin/orders/{order_id}/delete')

    assert odp.status_code == 200, odp.get_data(as_text=True)[:300]
    assert odp.get_json()['success'] is True
    db.session.expire_all()
    assert db.session.get(Order, order_id) is None
    assert PaymentReminderLog.query.filter_by(order_id=order_id).count() == 0
