"""WMS: dorzucenie KILKU zamówień klientki do paczki za jednym razem.

Jedna transakcja (wszystko albo nic), jedna dopłata, jeden mail z listą.
"""

from decimal import Decimal

import pytest

from tests.test_wms_dorzuc_zamowienie import _admin, _url, paczka  # noqa: F401
from tests.test_wms_dorzuc_zbiorcze import zbiorcza, zlecenie  # noqa: F401


@pytest.fixture
def powiadomienia(monkeypatch):
    import utils.email_sender as sender
    from utils.push_manager import PushManager
    wyslane = {'mail': [], 'push': []}
    monkeypatch.setattr(sender, 'send_email', lambda **kw: wyslane['mail'].append(kw))
    monkeypatch.setattr(PushManager, 'notify_cost_added',
                        staticmethod(lambda o, stage, cost: wyslane['push'].append((o.id, cost))))
    return wyslane


def _gotowe(make_order, klientka, ile):
    return [make_order(klientka, status='dostarczone_gom', order_type='on_hand')
            for _ in range(ile)]


def _w_paczce(order):
    from modules.orders.models import ShippingRequestOrder
    return ShippingRequestOrder.query.filter_by(order_id=order.id).count()


def test_kilka_naraz_jeden_mail_z_lista(client, db, paczka, make_user, make_order, login,
                                        powiadomienia):
    from modules.admin.models import ActivityLog
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    nowe = _gotowe(make_order, klientka, 3)

    r = client.post(_url(sr), json={'order_ids': [o.id for o in nowe], 'powiadom': True})

    assert r.status_code == 200, r.get_json()
    assert [_w_paczce(o) for o in nowe] == [1, 1, 1]
    assert 'Dorzucono 3 zamówienia' in r.get_json()['message']
    [mail] = powiadomienia['mail']
    assert mail['order_numbers'] == [o.order_number for o in nowe]
    assert powiadomienia['push'] == []
    assert ActivityLog.query.filter_by(action='shipping_request_order_added').count() == 3


def test_jedna_doplata_za_calosc(client, db, paczka, make_user, make_order, login, powiadomienia):
    _admin(make_user, login)
    sr, klientka, _ = paczka(status='oplacone')
    a, b, c = _gotowe(make_order, klientka, 3)

    r = client.post(_url(sr), json={'order_ids': [a.id, b.id, c.id], 'doplata': '12,50'})

    assert r.status_code == 200, r.get_json()
    assert [o.shipping_cost for o in (a, b, c)] == [Decimal('12.50'), 0, 0]
    assert sr.total_shipping_cost == Decimal('12.50')
    assert sr.status == 'czeka_na_oplacenie'
    assert powiadomienia['push'] == [(a.id, 12.5)]
    assert len(powiadomienia['mail']) == 1
    assert powiadomienia['mail'][0]['doplata'] == Decimal('12.50')


def test_wszystko_albo_nic(client, db, paczka, make_user, make_order, login, powiadomienia):
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    [dobre] = _gotowe(make_order, klientka, 1)
    zle = make_order(klientka, status='nowe', order_type='on_hand')

    r = client.post(_url(sr), json={'order_ids': [dobre.id, zle.id], 'doplata': '5'})

    assert r.status_code == 400
    assert zle.order_number in r.get_json()['message']
    assert _w_paczce(dobre) == 0
    assert dobre.shipping_cost == 0
    assert powiadomienia == {'mail': [], 'push': []}


def test_powtorzone_zamowienie_liczy_sie_raz(client, db, paczka, make_user, make_order, login,
                                             powiadomienia):
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    [nowe] = _gotowe(make_order, klientka, 1)

    r = client.post(_url(sr), json={'order_ids': [nowe.id, nowe.id]})

    assert r.status_code == 200, r.get_json()
    assert _w_paczce(nowe) == 1


@pytest.mark.parametrize('dane', [
    {}, {'order_ids': []}, {'order_ids': 'abc'}, {'order_ids': [999999]}, {'order_ids': [None]},
    {'order_ids': [{}]},
])
def test_zle_dane_daja_komunikat(client, db, paczka, make_user, login, powiadomienia, dane):
    _admin(make_user, login)
    sr, _, _ = paczka()
    r = client.post(_url(sr), json=dane)
    assert r.status_code == 400
    assert r.get_json()['message']


def test_kolejnosc_w_otwartej_sesji_wms(db, paczka, make_user, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienia
    from modules.orders.wms_models import WmsSession, WmsSessionOrder
    admin = make_user(role='admin', profile_completed=True)
    sr, klientka, stare = paczka()
    sesja = WmsSession(session_token='tok-kilka', user_id=admin.id, status='active')
    db.session.add(sesja)
    db.session.flush()
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=stare.id, sort_order=0))
    db.session.commit()
    assert len(sesja.session_orders) == 1          # relacja wczytana, jak w żywej sesji
    nowe = _gotowe(make_order, klientka, 3)

    wynik = dorzuc_zamowienia(sr, nowe)
    db.session.commit()

    assert [s.id for s in wynik.sesje] == [sesja.id]
    wpisy = WmsSessionOrder.query.filter_by(session_id=sesja.id).order_by(
        WmsSessionOrder.sort_order).all()
    assert [(w.sort_order, w.order_id) for w in wpisy] == [
        (0, stare.id), (1, nowe[0].id), (2, nowe[1].id), (3, nowe[2].id)]


def test_zbiorcza_kilka_zamowien_jednej_klientki(client, db, make_user, make_order, login,
                                                 zbiorcza, powiadomienia):
    from modules.orders.models import ShippingRequestOrder
    login(make_user(role='admin', profile_completed=True))
    ania, basia = make_user(), make_user()
    paczka_z, (_, z_basia) = zbiorcza(ania, basia)
    nowe = _gotowe(make_order, basia, 2)

    r = client.post(_url(paczka_z), json={'order_ids': [o.id for o in nowe], 'doplata': '8'})

    assert r.status_code == 200, r.get_json()
    for o in nowe:
        wiersz = ShippingRequestOrder.query.filter_by(order_id=o.id).one()
        assert (wiersz.shipping_request_id, wiersz.source_request_id) == (paczka_z.id, z_basia.id)
    [mail] = powiadomienia['mail']
    assert mail['to'] == basia.email
    assert mail['request_number'] == z_basia.request_number


def test_zbiorcza_nie_miesza_klientek_w_jednym_dorzuceniu(client, db, make_user, make_order,
                                                         login, zbiorcza, powiadomienia):
    login(make_user(role='admin', profile_completed=True))
    ania, basia = make_user(), make_user()
    paczka_z, _ = zbiorcza(ania, basia)
    [a], [b] = _gotowe(make_order, ania, 1), _gotowe(make_order, basia, 1)

    r = client.post(_url(paczka_z), json={'order_ids': [a.id, b.id]})

    assert r.status_code == 400
    assert _w_paczce(a) == _w_paczce(b) == 0
    assert powiadomienia['mail'] == []


def test_szablon_maila_z_lista(app):
    from flask import render_template
    with app.test_request_context():
        html = render_template(
            'emails/shipping_request_order_added.html', user_name='Ania',
            request_number='WYS/000123', order_numbers=['EX/1', 'EX/2'],
            doplata=Decimal('0'), shipping_requests_url='https://x/wysylki')
    assert 'EX/1' in html and 'EX/2' in html
    assert 'pojadą razem z resztą' in html


def test_okienko_ma_zaznacz_wszystkie(client, db, paczka, make_user, login):
    _admin(make_user, login)
    paczka()
    html = client.get('/admin/orders/wms?tab=shipping').get_data(as_text=True)
    assert 'id="dorzucAll"' in html
