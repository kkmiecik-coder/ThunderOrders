"""Zmiana terminów E2/E3 partii PL (PUT /admin/products/api/poland-orders/<id>/deadlines)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest


@pytest.fixture
def wywolania(monkeypatch):
    zebrane = []

    def _fake(etap, order_ids, nowy_termin):
        zebrane.append((etap, sorted(order_ids), nowy_termin))
        return 2

    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', _fake)
    return zebrane


def _partia(db, make_product, orders, e2=None, e3=None, n=1):
    from modules.products.models import (ProxyOrder, ProxyOrderItem, PolandOrder,
                                         PolandOrderItem, PolandOrderItemOrder)
    product = make_product()
    proxy = ProxyOrder(order_number=f'PRX/D{n}', order_type='proxy')
    db.session.add(proxy)
    db.session.flush()
    pi = ProxyOrderItem(proxy_order_id=proxy.id, product_id=product.id, quantity=len(orders),
                        unit_price=Decimal('10'), total_price=Decimal('10'))
    db.session.add(pi)
    db.session.flush()
    po = PolandOrder(order_number=f'PRX/PL/D{n}', proxy_order_id=proxy.id, status='zamowione',
                     payment_deadline=e2, customs_payment_deadline=e3)
    db.session.add(po)
    db.session.flush()
    item = PolandOrderItem(poland_order_id=po.id, proxy_order_item_id=pi.id,
                           product_id=product.id, quantity=len(orders))
    db.session.add(item)
    db.session.flush()
    for o in orders:
        db.session.add(PolandOrderItemOrder(poland_order_item_id=item.id, order_id=o.id, quantity=1))
    db.session.commit()
    return po


def _put(client, po, body):
    return client.put(f'/admin/products/api/poland-orders/{po.id}/deadlines', json=body)


def _setup(db, make_user, make_order, make_product, e2=None, e3=None):
    u1, u2 = make_user(email='a@x.pl'), make_user(email='b@x.pl')
    o1, o2 = make_order(u1, order_type='pre_order'), make_order(u2, order_type='pre_order')
    return _partia(db, make_product, [o1, o2], e2=e2, e3=e3), o1, o2


def test_zmiana_e2_wola_po_zmianie_terminu(app, db, client, login, make_user, make_order,
                                           make_product, wywolania):
    po, o1, o2 = _setup(db, make_user, make_order, make_product)
    login(make_user(role='admin', email='adm@x.pl'))
    jutro = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')

    r = _put(client, po, {'payment_deadline': jutro})
    assert r.status_code == 200
    assert r.get_json() == {'success': True, 'mails': 2}
    assert len(wywolania) == 1
    etap, ids, termin = wywolania[0]
    assert etap == 'shipping_kr' and ids == sorted([o1.id, o2.id])
    assert termin.tzinfo is not None
    from modules.products.models import PolandOrder
    assert db.session.get(PolandOrder, po.id).payment_deadline == termin


def test_ten_sam_termin_bez_wywolania(app, db, client, login, make_user, make_order,
                                      make_product, wywolania):
    from utils.timeutil import parse_pl_input, format_pl_input
    obecny = parse_pl_input((datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M'))
    po, _, _ = _setup(db, make_user, make_order, make_product, e2=obecny)
    login(make_user(role='admin', email='adm@x.pl'))

    r = _put(client, po, {'payment_deadline': format_pl_input(obecny)})
    assert r.status_code == 200
    assert r.get_json()['mails'] == 0
    assert wywolania == []


def test_termin_w_przeszlosci_odmowa(app, db, client, login, make_user, make_order,
                                     make_product, wywolania):
    po, _, _ = _setup(db, make_user, make_order, make_product)
    login(make_user(role='admin', email='adm@x.pl'))
    r = _put(client, po, {'payment_deadline': '2020-01-01T10:00'})
    assert r.status_code == 400
    assert wywolania == []


def test_e2_pusty_odmowa(app, db, client, login, make_user, make_order, make_product, wywolania):
    po, _, _ = _setup(db, make_user, make_order, make_product)
    login(make_user(role='admin', email='adm@x.pl'))
    r = _put(client, po, {'payment_deadline': ''})
    assert r.status_code == 400
    assert 'wymagany' in r.get_json()['error']


def test_e3_pusty_zapis_none_bez_maila(app, db, client, login, make_user, make_order,
                                       make_product, wywolania):
    from modules.products.models import PolandOrder
    stary = datetime.now(timezone.utc) + timedelta(days=3)
    po, _, _ = _setup(db, make_user, make_order, make_product, e3=stary)
    login(make_user(role='admin', email='adm@x.pl'))
    r = _put(client, po, {'customs_payment_deadline': ''})
    assert r.status_code == 200
    assert db.session.get(PolandOrder, po.id).customs_payment_deadline is None
    assert wywolania == []


def test_zmiana_e3_wola_customs_vat(app, db, client, login, make_user, make_order,
                                    make_product, wywolania):
    po, _, _ = _setup(db, make_user, make_order, make_product)
    login(make_user(role='admin', email='adm@x.pl'))
    jutro = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    r = _put(client, po, {'customs_payment_deadline': jutro})
    assert r.status_code == 200
    assert wywolania[0][0] == 'customs_vat'


def test_wyjatek_w_powiadomieniu_nie_psuje_zapisu(app, db, client, login, make_user, make_order,
                                                  make_product, monkeypatch):
    from modules.products.models import PolandOrder

    def _boom(*a, **k):
        raise RuntimeError('smtp')
    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', _boom)
    po, _, _ = _setup(db, make_user, make_order, make_product)
    login(make_user(role='admin', email='adm@x.pl'))
    jutro = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    r = _put(client, po, {'payment_deadline': jutro})
    assert r.status_code == 200
    assert db.session.get(PolandOrder, po.id).payment_deadline is not None


def test_mod_ma_dostep_klient_nie(app, db, client, login, make_user, make_order, make_product,
                                  wywolania):
    po, _, _ = _setup(db, make_user, make_order, make_product)
    jutro = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    login(make_user(role='mod', email='mod@x.pl'))
    assert _put(client, po, {'payment_deadline': jutro}).status_code == 200
    with client.session_transaction() as s:
        s.clear()
    login(make_user(role='client', email='kl@x.pl'))
    assert _put(client, po, {'payment_deadline': jutro}).status_code == 403


def test_strona_partii_renderuje_przycisk_z_terminami(app, db, client, login, make_user,
                                                       make_order, make_product):
    from modules.products.models import PolandOrderItem
    e2 = datetime(2026, 12, 2, 22, 59, tzinfo=timezone.utc)  # 23:59 czasu PL
    po, _, _ = _setup(db, make_user, make_order, make_product, e2=e2)
    login(make_user(role='admin', email='adm@x.pl'))
    html = client.get('/admin/products/stock-orders?tab=polska').get_data(as_text=True)
    assert 'openDeadlinesModal' in html
    assert 'data-e2="2026-12-02T23:59"' in html
    assert 'data-bez-cla=""' in html

    for it in PolandOrderItem.query.filter_by(poland_order_id=po.id):
        it.customs_vat_percentage = Decimal('0')
    db.session.commit()
    html = client.get('/admin/products/stock-orders?tab=polska').get_data(as_text=True)
    assert 'data-bez-cla="1"' in html


def test_hook_customs_vat_wola_tylko_przy_zmianie_istniejacego(app, db, client, login, make_user,
                                                               make_order, make_product, wywolania):
    from modules.products.models import PolandOrderItem
    po, _, _ = _setup(db, make_user, make_order, make_product)
    item = PolandOrderItem.query.filter_by(poland_order_id=po.id).first()
    login(make_user(role='admin', email='adm@x.pl'))
    t1 = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    t2 = (datetime.now() + timedelta(days=8)).strftime('%Y-%m-%dT%H:%M')

    def body(t):
        return {'items': [{'poland_order_item_id': item.id, 'customs_vat_percentage': 10}],
                'customs_payment_deadline': t}

    url = '/admin/products/api/update-poland-customs-vat'
    assert client.put(url, json=body(t1)).status_code == 200  # pierwsze naliczenie
    assert wywolania == []
    assert client.put(url, json=body(t1)).status_code == 200  # ten sam termin
    assert wywolania == []
    assert client.put(url, json=body(t2)).status_code == 200  # zmiana istniejącego
    assert [w[0] for w in wywolania] == ['customs_vat']


def test_anulowana_partia_odmowa_409(app, db, client, login, make_user, make_order,
                                     make_product, wywolania):
    po, _, _ = _setup(db, make_user, make_order, make_product)
    po.status = 'anulowane'
    db.session.commit()
    login(make_user(role='admin', email='adm@x.pl'))
    jutro = (datetime.now() + timedelta(days=5)).strftime('%Y-%m-%dT%H:%M')
    r = _put(client, po, {'payment_deadline': jutro})
    assert r.status_code == 409
    assert 'anulowana' in r.get_json()['error']
    assert wywolania == []
