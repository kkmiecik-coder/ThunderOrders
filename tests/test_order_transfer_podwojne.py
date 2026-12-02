"""Podwójne przepisanie tych samych kart i powolne liczenie kosztu z Korei.

02.12.2026, EX/4014: przepisanie dwóch kart trwało ponad minutę (liczenie kosztu
wysyłki z Korei przechodziło po wszystkich zamówieniach sklepu). Strona dostała
błąd 504, Karolina kliknęła drugi raz. Drugie żądanie miało jeszcze stary obraz
zamówienia (karty wciąż „w EX/4014”), więc przepisało je ponownie: powstało
EX/4314, a EX/4313 zostało puste z kwotą 84 zł do zapłaty.
"""
from decimal import Decimal

import pytest
from sqlalchemy import event, text

from tests.przepisanie_helpers import T0, partia, zamowienie_klientki


@pytest.fixture(autouse=True)
def _strona(strona_sprzedazy):
    """Zamówienia powstają z offer_page_id=1 (FK)."""


@pytest.fixture
def scena(db, make_user, make_product, make_order):
    from modules.orders.models import OrderItem
    admin = make_user(role='admin', email='admin-podw@example.com')
    ania = make_user(email='ania-podw@example.com')
    basia = make_user(email='basia-podw@example.com')
    p1, p2, p3 = make_product(), make_product(), make_product()
    a = zamowienie_klientki(db, None, make_order,
                            [(p1.id, 1, 42), (p2.id, 1, 42), (p3.id, 1, 42)], user=ania)
    items = OrderItem.query.filter_by(order_id=a.id).order_by(OrderItem.id).all()
    return admin, ania, basia, a, items


def test_drugie_przepisanie_po_starym_obrazie_zamowienia_jest_odrzucone(db, scena):
    """Pozycje już przeniesione gdzie indziej (stan w bazie) nie mogą przejść walidacji,
    nawet jeśli sesja trzyma jeszcze stary obraz `order.items`."""
    from modules.orders.models import Order
    from modules.orders.transfer import TransferError, przepisz_pozycje

    admin, ania, basia, a, items = scena
    assert len(a.items) == 3  # sesja ładuje i pamięta stary obraz pozycji

    # Ktoś inny (pierwsze żądanie) przeniósł już dwie karty do innego zamówienia.
    inne = Order(order_number='EX/TEST-1', user_id=basia.id, order_type='exclusive',
                 status=a.status, offer_page_id=1, total_amount=0, paid_amount=0)
    db.session.add(inne)
    db.session.flush()
    db.session.execute(text('UPDATE order_items SET order_id = :cel WHERE id IN (:i1, :i2)'),
                       {'cel': inne.id, 'i1': items[0].id, 'i2': items[1].id})

    liczba_zamowien = Order.query.count()
    with pytest.raises(TransferError):
        przepisz_pozycje(a, basia, admin, [(items[0].id, 1), (items[1].id, 1)],
                         wplata_za_karta=False)
    db.session.rollback()
    assert Order.query.count() == liczba_zamowien - 1  # rollback zdjął też EX/TEST-1


def test_ponowne_przepisanie_przez_trase_nie_tworzy_drugiego_zamowienia(
        client, db, login, scena, monkeypatch):
    from modules.orders.models import Order, OrderItem
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    monkeypatch.setattr(EmailManager, 'notify_order_transferred', staticmethod(lambda w: None))
    monkeypatch.setattr(PushManager, 'notify_order_transferred', staticmethod(lambda w: None))

    admin, ania, basia, a, items = scena
    login(admin)
    body = dict(client_id=basia.id, mode='items', notify=False, payment_follows=False,
                items=[{'item_id': items[0].id, 'quantity': 1},
                       {'item_id': items[1].id, 'quantity': 1}])

    r1 = client.post(f'/admin/orders/{a.id}/transfer', json=body)
    assert r1.status_code == 200, r1.get_json()
    liczba = Order.query.count()

    r2 = client.post(f'/admin/orders/{a.id}/transfer', json=body)

    assert r2.status_code == 400
    assert Order.query.count() == liczba
    cel = Order.query.filter_by(user_id=basia.id).one()
    assert {i.id for i in OrderItem.query.filter_by(order_id=cel.id)} == {items[0].id, items[1].id}


def test_koszt_z_korei_nie_przechodzi_po_zamowieniach_bez_produktu(
        db, make_user, make_product, make_order):
    """Liczba zapytań nie rośnie z liczbą zamówień, w których produktu w ogóle nie ma."""
    from modules.products.routes import _allocate_product_shipping_fifo

    p, inny = make_product(), make_product()
    o1 = zamowienie_klientki(db, make_user, make_order, [(p.id, 2, 50)], created_at=T0)
    for _ in range(25):
        zamowienie_klientki(db, make_user, make_order, [(inny.id, 1, 10)], created_at=T0)
    partia(db, p.id, 2, T0, koszt=20)
    db.session.expire_all()

    zapytania = []
    zbieraj = lambda *args, **kw: zapytania.append(1)  # noqa: E731
    event.listen(db.engine, 'before_cursor_execute', zbieraj)
    try:
        wynik = _allocate_product_shipping_fifo(p.id)
    finally:
        event.remove(db.engine, 'before_cursor_execute', zbieraj)

    assert wynik == {o1.id: Decimal('20.00')}
    assert len(zapytania) <= 5
