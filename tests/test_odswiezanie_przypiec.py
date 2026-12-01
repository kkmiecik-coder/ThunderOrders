"""Przypięcia partii PL odświeżają się razem z przeliczeniem kosztów / zmianą kolejki."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

OD = datetime(2026, 8, 8, tzinfo=timezone.utc)
TERMIN = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
TERMIN_CLA = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _strona_sprzedazy(strona_sprzedazy):
    """Zamówienia powstają z `offer_page_id=1` (FK)."""


@pytest.fixture
def klientka(db, make_user, make_order):
    def _make(product_id, qty, created_at, **kwargs):
        from modules.orders.models import OrderItem
        o = make_order(make_user(), offer_page_id=1, created_at=created_at, **kwargs)
        db.session.add(OrderItem(order_id=o.id, product_id=product_id, quantity=qty,
                                 price=Decimal('100'), total=Decimal('100') * qty))
        db.session.commit()
        return o
    return _make


@pytest.fixture
def partia(db):
    licznik = {'n': 0}

    def _make(product_id, qty, created_at, status='zamowione', payment_deadline=None,
              customs_payment_deadline=None):
        from modules.products.models import ProxyOrder, ProxyOrderItem, PolandOrder, PolandOrderItem
        licznik['n'] += 1
        n = licznik['n']
        proxy = ProxyOrder(order_number=f'PRX/O{n}', order_type='proxy')
        db.session.add(proxy)
        db.session.flush()
        pi = ProxyOrderItem(proxy_order_id=proxy.id, product_id=product_id, quantity=qty,
                            unit_price=Decimal('100'), total_price=Decimal('100') * qty)
        db.session.add(pi)
        db.session.flush()
        po = PolandOrder(order_number=f'PRX/PL/O{n}', proxy_order_id=proxy.id, status=status,
                         created_at=created_at, payment_deadline=payment_deadline,
                         customs_payment_deadline=customs_payment_deadline)
        db.session.add(po)
        db.session.flush()
        pozycja = PolandOrderItem(poland_order_id=po.id, proxy_order_item_id=pi.id,
                                  product_id=product_id, quantity=qty)
        db.session.add(pozycja)
        db.session.commit()
        return pozycja
    return _make


def _linki():
    from modules.products.models import PolandOrderItemOrder
    return sorted((l.poland_order_item_id, l.order_id, l.quantity)
                  for l in PolandOrderItemOrder.query.all())


def _wyczysc_linki(db):
    from modules.products.models import PolandOrderItemOrder
    PolandOrderItemOrder.query.delete()
    db.session.commit()


def test_po_przeliczeniu_wysylki_zamowienie_ma_termin(db, make_product, klientka, partia):
    from modules.products.routes import _distribute_proxy_shipping_to_client_orders
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    o = klientka(p.id, 2, OD + timedelta(days=1))
    partia(p.id, 2, OD + timedelta(days=5), payment_deadline=TERMIN)
    odswiez_przypiecia_produktow([p.id])
    _wyczysc_linki(db)
    db.session.refresh(o)
    assert o.get_shipping_kr_deadline() is None

    _distribute_proxy_shipping_to_client_orders({p.id: Decimal('10')})
    db.session.commit()
    db.session.refresh(o)
    assert o.get_shipping_kr_deadline() == TERMIN


def test_po_naliczeniu_cla_zamowienie_ma_termin_cla(db, make_product, klientka, partia):
    from modules.products.routes import _distribute_customs_vat_to_client_orders
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    o = klientka(p.id, 2, OD + timedelta(days=1))
    partia(p.id, 2, OD + timedelta(days=5), customs_payment_deadline=TERMIN_CLA)
    odswiez_przypiecia_produktow([p.id])
    _wyczysc_linki(db)
    db.session.refresh(o)
    assert o.get_customs_vat_deadline() is None

    _distribute_customs_vat_to_client_orders({p.id: Decimal('23')})
    db.session.commit()
    db.session.refresh(o)
    assert o.get_customs_vat_deadline() == TERMIN_CLA


def test_odswiezenie_nie_zmienia_kwot(db, make_product, klientka, partia):
    from modules.orders.models import Order
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    o1 = klientka(p.id, 2, OD + timedelta(days=1), proxy_shipping_cost=Decimal('12.34'),
                  customs_vat_sale_cost=Decimal('5.67'))
    o2 = klientka(p.id, 1, OD + timedelta(days=2), proxy_shipping_cost=Decimal('3.00'),
                  customs_vat_sale_cost=Decimal('1.00'))
    partia(p.id, 3, OD + timedelta(days=5), payment_deadline=TERMIN)

    def kwoty():
        db.session.expire_all()
        return [(o.id, o.proxy_shipping_cost, o.customs_vat_sale_cost, o.shipping_cost,
                 o.total_amount) for o in Order.query.order_by(Order.id).all()]

    przed = kwoty()
    assert odswiez_przypiecia_produktow([p.id]) > 0
    db.session.commit()
    assert kwoty() == przed


def test_odswiez_nie_rusza_istniejacych_przypiec_przed_progiem(db, make_product, klientka, partia):
    from modules.products.models import PolandOrderItemOrder
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    o1 = klientka(p.id, 2, datetime(2026, 7, 1, tzinfo=timezone.utc))
    o2 = klientka(p.id, 2, datetime(2026, 7, 2, tzinfo=timezone.utc))
    poz = partia(p.id, 2, datetime(2026, 8, 1, tzinfo=timezone.utc))
    # "błędne" przypięcie: FIFO dałoby o1, a stoi o2
    db.session.add(PolandOrderItemOrder(poland_order_item_id=poz.id, order_id=o2.id, quantity=1))
    db.session.commit()
    przed = _linki()

    assert odswiez_przypiecia_produktow([p.id]) == 0
    db.session.commit()
    assert _linki() == przed


def test_anulowanie_partii_przenosi_przypiecia(db, make_product, make_user, klientka, partia,
                                               client, login):
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    o = klientka(p.id, 2, OD + timedelta(days=1))
    poz1 = partia(p.id, 2, OD + timedelta(days=5), payment_deadline=TERMIN)
    poz2 = partia(p.id, 2, OD + timedelta(days=6), payment_deadline=TERMIN + timedelta(days=3))
    odswiez_przypiecia_produktow([p.id])
    db.session.commit()
    assert _linki() == [(poz1.id, o.id, 2)]

    admin = make_user(role='admin', email='adm-anul@example.com')
    login(admin)
    r = client.put(f'/admin/products/poland-orders/{poz1.poland_order_id}/status',
                   json={'status': 'anulowane'})
    assert r.status_code == 200, r.get_json()
    db.session.expire_all()
    assert _linki() == [(poz2.id, o.id, 2)]
