"""Wspólny rdzeń uzgadniania przypięć partii PL (modules/products/poland_links.py)."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest


@pytest.fixture(autouse=True)
def _strona_sprzedazy(strona_sprzedazy):
    """Zamówienia powstają z `offer_page_id=1` (FK) — strona musi istnieć."""


@pytest.fixture
def klientka(db, make_user, make_order):
    def _make(product_id, qty, created_at):
        from modules.orders.models import OrderItem
        o = make_order(make_user(), offer_page_id=1, created_at=created_at)
        db.session.add(OrderItem(order_id=o.id, product_id=product_id, quantity=qty,
                                 price=Decimal('100'), total=Decimal('100') * qty))
        db.session.commit()
        return o
    return _make


@pytest.fixture
def partia(db):
    licznik = {'n': 0}

    def _make(product_id, qty, created_at):
        from modules.products.models import ProxyOrder, ProxyOrderItem, PolandOrder, PolandOrderItem
        licznik['n'] += 1
        n = licznik['n']
        proxy = ProxyOrder(order_number=f'PRX/L{n}', order_type='proxy')
        db.session.add(proxy)
        db.session.flush()
        pi = ProxyOrderItem(proxy_order_id=proxy.id, product_id=product_id, quantity=qty,
                            unit_price=Decimal('100'), total_price=Decimal('100') * qty)
        db.session.add(pi)
        db.session.flush()
        po = PolandOrder(order_number=f'PRX/PL/L{n}', proxy_order_id=proxy.id,
                         status='zamowione', created_at=created_at)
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


def test_uzgodnij_dodaje_brakujace(db, make_product, klientka, partia):
    from modules.products.poland_links import uzgodnij_przypiecia
    p = make_product()
    base = datetime(2026, 9, 1, tzinfo=timezone.utc)
    klientka(p.id, 1, base)
    klientka(p.id, 1, base.replace(day=2))
    pozycja = partia(p.id, 2, base.replace(day=5))
    zmiany = uzgodnij_przypiecia([pozycja])
    assert [z.rodzaj for z in zmiany] == ['dodaj', 'dodaj']
    assert all(z.poland_order_item_id == pozycja.id and z.ilosc == 1 for z in zmiany)


def test_uzgodnij_usuwa_obce(db, make_product, klientka, partia):
    from modules.products.models import PolandOrderItemOrder
    from modules.products.poland_links import uzgodnij_przypiecia
    p = make_product()
    base = datetime(2026, 9, 1, tzinfo=timezone.utc)
    o1 = klientka(p.id, 1, base)
    obca = klientka(p.id, 1, base.replace(day=2))
    pozycja = partia(p.id, 1, base.replace(day=5))
    db.session.add(PolandOrderItemOrder(poland_order_item_id=pozycja.id, order_id=obca.id, quantity=1))
    db.session.commit()
    zmiany = uzgodnij_przypiecia([pozycja])
    assert sorted((z.rodzaj, z.order_id) for z in zmiany) == sorted(
        [('dodaj', o1.id), ('usun', obca.id)])


def test_odswiez_nie_rusza_partii_przed_progiem(db, make_product, klientka, partia):
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    klientka(p.id, 1, datetime(2026, 7, 1, tzinfo=timezone.utc))
    partia(p.id, 1, datetime(2026, 8, 1, tzinfo=timezone.utc))
    assert odswiez_przypiecia_produktow([p.id]) == 0
    assert _linki() == []


def test_odswiez_idempotentne(db, make_product, klientka, partia):
    from modules.products.poland_links import odswiez_przypiecia_produktow
    p = make_product()
    base = datetime(2026, 9, 1, tzinfo=timezone.utc)
    o = klientka(p.id, 1, base)
    pozycja = partia(p.id, 1, base.replace(day=5))
    assert odswiez_przypiecia_produktow([p.id]) == 1
    db.session.commit()
    assert _linki() == [(pozycja.id, o.id, 1)]
    assert odswiez_przypiecia_produktow([p.id]) == 0
