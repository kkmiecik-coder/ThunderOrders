"""WMS: ręczne dorzucenie zamówienia klientki do jej istniejącej paczki (zlecenia wysyłki).

Spec: docs/superpowers/specs/2026-12-27-wms-dorzuc-zamowienie-design.md
"""

from decimal import Decimal

import pytest


# ---------- pomocnicze ----------

@pytest.fixture
def paczka(db, make_user, make_order):
    """Zlecenie klientki z jednym zamówieniem w środku."""
    from modules.orders.models import ShippingRequest, ShippingRequestOrder

    def _make(status='oplacone', klientka=None, **pola):
        klientka = klientka or make_user(first_name='Ania')
        sr = ShippingRequest(
            request_number=ShippingRequest.generate_request_number(),
            user_id=klientka.id, status=status,
            address_type='pickup_point', pickup_courier='InPost', pickup_point_id='WAW1',
            **pola)
        db.session.add(sr)
        db.session.flush()
        stare = make_order(klientka, status='dostarczone_gom', order_type='on_hand')
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=stare.id))
        db.session.commit()
        return sr, klientka, stare
    return _make


@pytest.fixture
def maile(monkeypatch):
    """Zamiast wysyłki — lista wywołań nowego maila i pusha o koszcie."""
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager

    wyslane = {'mail': [], 'push': []}
    monkeypatch.setattr(
        EmailManager, 'notify_order_added_to_shipping_request',
        staticmethod(lambda sr, order, doplata: wyslane['mail'].append(
            (sr.id, order.id, Decimal(str(doplata))))))
    monkeypatch.setattr(
        PushManager, 'notify_cost_added',
        staticmethod(lambda order, stage, cost: wyslane['push'].append((order.id, cost))))
    return wyslane


def _admin(make_user, login):
    admin = make_user(role='admin', profile_completed=True)
    login(admin)
    return admin


def _url(sr):
    return f'/admin/orders/shipping-requests/{sr.id}/dorzuc-zamowienie'


# ---------- lista kandydatów ----------

def test_kandydaci_tylko_wolne_zamowienia_tej_klientki(db, paczka, make_user, make_order):
    from modules.orders.dorzucanie import kandydaci_do_dorzucenia
    sr, klientka, stare = paczka()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')
    w_drodze = make_order(klientka, status='w_drodze_polska', order_type='on_hand')
    make_order(klientka, status='anulowane', order_type='on_hand')
    make_order(klientka, status='wyslane', order_type='on_hand')
    make_order(make_user(), status='dostarczone_gom', order_type='on_hand')   # obca klientka

    wynik = {k['id']: k for k in kandydaci_do_dorzucenia(sr)}

    assert set(wynik) == {nowe.id, w_drodze.id}
    assert wynik[nowe.id]['gotowe'] is True
    assert wynik[nowe.id]['powod'] is None
    assert wynik[w_drodze.id]['gotowe'] is False
    assert 'magazyn' in wynik[w_drodze.id]['powod']


def test_kandydat_z_nieoplaconym_clem_wyszarzony(db, paczka, make_order):
    from modules.orders.dorzucanie import kandydaci_do_dorzucenia
    sr, klientka, _ = paczka()
    bez_cla = make_order(klientka, status='dostarczone_gom', order_type='pre_order')

    [k] = kandydaci_do_dorzucenia(sr)

    assert k['id'] == bez_cla.id
    assert k['gotowe'] is False
    assert 'cło' in k['powod'].lower()


@pytest.mark.parametrize('status', ['wyslane', 'dostarczone', 'anulowane'])
def test_blokada_dla_zlecenia_po_wysylce(db, paczka, status):
    from modules.orders.dorzucanie import blokada_zlecenia
    sr, _, _ = paczka(status=status)
    assert blokada_zlecenia(sr)


def test_blokada_dla_paczki_zbiorczej(db, paczka):
    from modules.orders.dorzucanie import blokada_zlecenia
    zbiorcza, _, _ = paczka()
    zrodlo, _, _ = paczka()
    zrodlo.consolidated_into_id = zbiorcza.id
    db.session.commit()
    assert 'zbiorcz' in blokada_zlecenia(zbiorcza)
    assert 'zbiorcz' in blokada_zlecenia(zrodlo)


# ---------- dorzucenie ----------

def test_dorzucenie_bez_doplaty(db, paczka, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    sr, klientka, _ = paczka(status='oplacone')
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    dorzuc_zamowienie(sr, nowe)
    db.session.commit()

    db.session.refresh(sr)
    assert nowe.id in [o.id for o in sr.orders]
    assert nowe.delivery_method == 'paczkomat'
    assert nowe.shipping_cost == 0
    assert sr.status == 'oplacone'


def test_dorzucenie_z_doplata_cofa_oplacone_na_czeka_na_oplacenie(db, paczka, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    sr, klientka, _ = paczka(status='oplacone', total_shipping_cost=Decimal('0'))
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    dorzuc_zamowienie(sr, nowe, doplata=Decimal('5.50'))
    db.session.commit()

    db.session.refresh(sr)
    assert nowe.shipping_cost == Decimal('5.50')
    assert sr.total_shipping_cost == Decimal('5.50')
    assert sr.status == 'czeka_na_oplacenie'


def test_dorzucenie_do_spakowanej_wraca_do_pakowania(db, paczka, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    sr, klientka, stare = paczka(status='spakowane')
    stare.status = 'spakowane'
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    dorzuc_zamowienie(sr, nowe)
    db.session.commit()

    db.session.refresh(sr)
    assert sr.status == 'oplacone'


def test_dorzucenie_do_wyceny_z_doplata_podnosi_na_czeka_na_oplacenie(db, paczka, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    sr, klientka, _ = paczka(status='czeka_na_wycene')
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    dorzuc_zamowienie(sr, nowe, doplata=Decimal('3'))
    db.session.commit()

    assert sr.status == 'czeka_na_oplacenie'


@pytest.mark.parametrize('przypadek', ['obca', 'w_innej_paczce', 'nie_w_magazynie', 'ujemna'])
def test_dorzucenie_odmawia(db, paczka, make_user, make_order, przypadek):
    from modules.orders.dorzucanie import dorzuc_zamowienie, DorzucanieError
    from modules.orders.models import ShippingRequestOrder
    sr, klientka, _ = paczka()
    doplata = Decimal('0')
    if przypadek == 'obca':
        order = make_order(make_user(), status='dostarczone_gom', order_type='on_hand')
    elif przypadek == 'w_innej_paczce':
        inna, _, order = paczka(klientka=klientka)
    elif przypadek == 'nie_w_magazynie':
        order = make_order(klientka, status='w_drodze_polska', order_type='on_hand')
    else:
        order = make_order(klientka, status='dostarczone_gom', order_type='on_hand')
        doplata = Decimal('-1')

    with pytest.raises(DorzucanieError):
        dorzuc_zamowienie(sr, order, doplata=doplata)
    db.session.rollback()
    assert ShippingRequestOrder.query.filter_by(
        shipping_request_id=sr.id, order_id=order.id).count() == 0


def test_dorzucenie_trafia_do_otwartej_sesji_wms(db, paczka, make_user, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    from modules.orders.wms_models import WmsSession, WmsSessionOrder, WmsSessionShippingRequest
    admin = make_user(role='admin', profile_completed=True)
    sr, klientka, stare = paczka()
    sesja = WmsSession(session_token='tok-dorzuc', user_id=admin.id, status='active')
    db.session.add(sesja)
    db.session.flush()
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=stare.id, sort_order=0))
    db.session.add(WmsSessionShippingRequest(session_id=sesja.id, shipping_request_id=sr.id))
    db.session.commit()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    sesje = dorzuc_zamowienie(sr, nowe)
    db.session.commit()

    assert [s.id for s in sesje] == [sesja.id]
    wpis = WmsSessionOrder.query.filter_by(session_id=sesja.id, order_id=nowe.id).one()
    assert wpis.sort_order == 1
    assert nowe.wms_session_id == sesja.id
    assert nowe.wms_locked_at is not None


# ---------- trasy admina ----------

def test_trasa_get_zwraca_kandydatow(client, db, paczka, make_user, make_order, login):
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    r = client.get(_url(sr))

    assert r.status_code == 200
    data = r.get_json()
    assert data['success'] is True
    assert data['blokada'] is None
    assert [k['id'] for k in data['kandydaci']] == [nowe.id]


def test_trasa_post_dorzuca_i_powiadamia(client, db, paczka, make_user, make_order, login, maile):
    from modules.orders.models import ShippingRequestOrder
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    r = client.post(_url(sr), json={'order_id': nowe.id, 'doplata': '7,50', 'powiadom': True})

    assert r.status_code == 200, r.get_json()
    assert r.get_json()['success'] is True
    assert ShippingRequestOrder.query.filter_by(order_id=nowe.id).one().shipping_request_id == sr.id
    assert maile['mail'] == [(sr.id, nowe.id, Decimal('7.50'))]
    assert maile['push'] == [(nowe.id, 7.5)]


def test_trasa_post_bez_maila_i_bez_doplaty(client, db, paczka, make_user, make_order, login, maile):
    _admin(make_user, login)
    sr, klientka, _ = paczka()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    r = client.post(_url(sr), json={'order_id': nowe.id, 'doplata': '', 'powiadom': False})

    assert r.status_code == 200
    assert maile == {'mail': [], 'push': []}


def test_trasa_post_odmowa_z_komunikatem(client, db, paczka, make_user, make_order, login, maile):
    _admin(make_user, login)
    sr, klientka, _ = paczka(status='wyslane')
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    r = client.post(_url(sr), json={'order_id': nowe.id})

    assert r.status_code == 400
    assert r.get_json()['success'] is False
    assert r.get_json()['message']
    assert maile['mail'] == []


def test_trasa_niedostepna_dla_klientki(client, db, paczka, make_user, login):
    sr, klientka, _ = paczka()
    login(klientka)
    r = client.get(_url(sr))
    assert r.status_code in (302, 403)


# ---------- trasy telefonu (token sesji) ----------

def _sesja_z_paczka(db, admin, sr, stare, token='tok-mobile-dorzuc'):
    from modules.orders.wms_models import WmsSession, WmsSessionOrder
    sesja = WmsSession(session_token=token, user_id=admin.id, status='active')
    db.session.add(sesja)
    db.session.flush()
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=stare.id, sort_order=0))
    db.session.commit()
    return sesja


def test_mobile_dorzuca_przez_token(client, db, paczka, make_user, make_order, maile):
    from modules.orders.models import ShippingRequestOrder
    admin = make_user(role='admin', profile_completed=True)
    sr, klientka, stare = paczka()
    sesja = _sesja_z_paczka(db, admin, sr, stare)
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')

    lista = client.get(f'/wms/mobile/{sesja.session_token}/dorzuc-zamowienie/{sr.id}')
    assert [k['id'] for k in lista.get_json()['kandydaci']] == [nowe.id]

    r = client.post(f'/wms/mobile/{sesja.session_token}/dorzuc-zamowienie/{sr.id}',
                    json={'order_id': nowe.id, 'powiadom': True})

    assert r.status_code == 200, r.get_json()
    assert ShippingRequestOrder.query.filter_by(order_id=nowe.id).count() == 1
    assert maile['mail'] == [(sr.id, nowe.id, Decimal('0'))]


def test_mobile_odmawia_zlecenia_spoza_sesji(client, db, paczka, make_user, make_order):
    admin = make_user(role='admin', profile_completed=True)
    sr, klientka, stare = paczka()
    obce_sr, _, _ = paczka()
    sesja = _sesja_z_paczka(db, admin, sr, stare)

    r = client.get(f'/wms/mobile/{sesja.session_token}/dorzuc-zamowienie/{obce_sr.id}')
    assert r.status_code == 404

    r = client.get(f'/wms/mobile/zly-token/dorzuc-zamowienie/{sr.id}')
    assert r.status_code == 404


# ---------- mail ----------

def test_szablon_maila_z_doplata(app):
    from flask import render_template
    with app.test_request_context():
        html = render_template(
            'emails/shipping_request_order_added.html',
            user_name='Ania', request_number='WYS/000123', order_number='PO/00000007',
            doplata=Decimal('7.50'), shipping_requests_url='https://x/wysylki')
    assert 'WYS/000123' in html
    assert 'PO/00000007' in html
    assert '7.50' in html


def test_szablon_maila_bez_doplaty(app):
    from flask import render_template
    with app.test_request_context():
        html = render_template(
            'emails/shipping_request_order_added.html',
            user_name='Ania', request_number='WYS/000123', order_number='PO/00000007',
            doplata=Decimal('0'), shipping_requests_url='https://x/wysylki')
    assert 'bez dopłaty' in html


def test_email_manager_wysyla_do_klientki(app, db, paczka, make_order, monkeypatch):
    import utils.email_sender as sender
    from utils.email_manager import EmailManager
    sr, klientka, _ = paczka()
    nowe = make_order(klientka, status='dostarczone_gom', order_type='on_hand')
    wyslane = []
    monkeypatch.setattr(sender, 'send_email', lambda **kw: wyslane.append(kw))

    with app.test_request_context():
        EmailManager.notify_order_added_to_shipping_request(sr, nowe, Decimal('2'))

    [mail] = wyslane
    assert mail['to'] == klientka.email
    assert mail['template'] == 'shipping_request_order_added'
    assert mail['order_number'] == nowe.order_number
    assert mail['user_name'] == 'Ania'


# ---------- ekrany: przycisk i okienko są na miejscu ----------

def test_lista_wms_ma_przycisk_i_okienko(client, db, paczka, make_user, login):
    _admin(make_user, login)
    sr, _, _ = paczka(status='oplacone')
    wyslana, _, _ = paczka(status='wyslane')

    html = client.get('/admin/orders/wms?tab=shipping').get_data(as_text=True)

    assert f'/admin/orders/shipping-requests/{sr.id}/dorzuc-zamowienie' in html
    assert f'/admin/orders/shipping-requests/{wyslana.id}/dorzuc-zamowienie' not in html
    assert 'id="dorzucModal"' in html
    assert 'js/pages/admin/wms-dorzuc.js' in html


def test_sesja_desktop_i_telefon_maja_okienko(client, db, paczka, make_user, login):
    admin = _admin(make_user, login)
    sr, _, stare = paczka()
    sesja = _sesja_z_paczka(db, admin, sr, stare, token='tok-ekrany')

    desktop = client.get(f'/admin/orders/wms/{sesja.id}').get_data(as_text=True)
    telefon = client.get(f'/wms/mobile/{sesja.session_token}').get_data(as_text=True)

    for html in (desktop, telefon):
        assert 'id="dorzucModal"' in html
        assert 'js/pages/admin/wms-dorzuc.js' in html
        assert 'css/components/modals.css' in html
    assert 'wms-sr-group-add' in desktop
    assert 'id="wmsMDorzucBtn"' in telefon
