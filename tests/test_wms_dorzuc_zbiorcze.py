"""WMS: dorzucanie zamówienia do PACZKI ZBIORCZEJ (i do zlecenia źródłowego w niej).

Po konsolidacji wiersze junction wiszą przy zleceniu zbiorczym ze śladem
source_request_id — dorzucone zamówienie musi trafić tam samo, przypisane do
zlecenia źródłowego swojej klientki (finanse liczą się per uczestnik).
"""
from decimal import Decimal

import pytest


@pytest.fixture
def zlecenie(db, make_order):
    from modules.orders.models import ShippingRequest, ShippingRequestOrder

    def _make(klientka, status='oplacone'):
        sr = ShippingRequest(
            request_number=ShippingRequest.generate_request_number(),
            user_id=klientka.id, status=status,
            address_type='pickup_point', pickup_courier='InPost', pickup_point_id='WAW1')
        db.session.add(sr)
        db.session.flush()
        o = make_order(klientka, status='dostarczone_gom', order_type='on_hand')
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=o.id))
        db.session.commit()
        return sr
    return _make


@pytest.fixture
def zbiorcza(db, zlecenie):
    """Paczka zbiorcza ze zleceń podanych klientek (pierwsze = wiodące)."""
    from modules.orders.consolidation import utworz_konsolidacje

    def _make(*klientki, status='oplacone'):
        zrodla = [zlecenie(k, status=status) for k in klientki]
        paczka = utworz_konsolidacje([z.id for z in zrodla], zrodla[0].id)
        db.session.commit()
        return paczka, zrodla
    return _make


@pytest.fixture
def maile(monkeypatch):
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    wyslane = []
    monkeypatch.setattr(
        EmailManager, 'notify_order_added_to_shipping_request',
        staticmethod(lambda sr, orders, doplata: wyslane.append((sr.id, orders[0].id))))
    monkeypatch.setattr(PushManager, 'notify_cost_added',
                        staticmethod(lambda order, stage, cost: None))
    return wyslane


def _junction(order):
    from modules.orders.models import ShippingRequestOrder
    return ShippingRequestOrder.query.filter_by(order_id=order.id).one()


# ---------- jedna klientka (jak WYS/218 = WYS/202 + WYS/203) ----------

def test_zbiorcza_jednej_klientki_nie_jest_blokowana(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import blokada_zlecenia, klientki_do_dorzucenia
    sam = make_user(first_name='Samanta', last_name='A')
    paczka, zrodla = zbiorcza(sam, sam)
    nowe = make_order(sam, status='dostarczone_gom', order_type='on_hand')

    assert blokada_zlecenia(paczka) is None
    [k] = klientki_do_dorzucenia(paczka)          # jedna klientka, choć dwa zlecenia
    assert k['user_id'] == sam.id
    assert [z['id'] for z in k['kandydaci']] == [nowe.id]


def test_zbiorcza_jednej_klientki_dorzuca_do_paczki(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    sam = make_user(first_name='Samanta')
    paczka, zrodla = zbiorcza(sam, sam)
    nowe = make_order(sam, status='dostarczone_gom', order_type='on_hand')

    wynik = dorzuc_zamowienie(paczka, nowe)
    db.session.commit()

    ro = _junction(nowe)
    assert ro.shipping_request_id == paczka.id
    assert ro.source_request_id == zrodla[0].id          # wiodące zlecenie klientki
    assert wynik.zlecenie_klientki is zrodla[0]
    assert nowe in zrodla[0].display_orders
    assert nowe in paczka.orders
    assert paczka.status == 'oplacone'
    assert nowe.shipping_request is paczka                # lista pakowania / WMS


# ---------- dwie klientki ----------

def test_zbiorcza_dwoch_klientek_lista_po_klientkach(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import klientki_do_dorzucenia
    ania, basia = make_user(first_name='Ania'), make_user(first_name='Basia')
    paczka, _ = zbiorcza(ania, basia)
    a_nowe = make_order(ania, status='dostarczone_gom', order_type='on_hand')
    b_nowe = make_order(basia, status='dostarczone_gom', order_type='on_hand')

    klientki = klientki_do_dorzucenia(paczka)

    assert [k['user_id'] for k in klientki] == [ania.id, basia.id]
    assert [z['id'] for z in klientki[0]['kandydaci']] == [a_nowe.id]
    assert [z['id'] for z in klientki[1]['kandydaci']] == [b_nowe.id]


def test_zbiorcza_dwoch_klientek_doplata_idzie_do_wlasciwej(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie
    ania, basia = make_user(first_name='Ania'), make_user(first_name='Basia')
    paczka, (z_ania, z_basia) = zbiorcza(ania, basia)
    b_nowe = make_order(basia, status='dostarczone_gom', order_type='on_hand')

    wynik = dorzuc_zamowienie(paczka, b_nowe, doplata=Decimal('6'))
    db.session.commit()

    assert _junction(b_nowe).source_request_id == z_basia.id
    assert wynik.zlecenie_klientki is z_basia
    assert b_nowe.shipping_cost == Decimal('6.00')
    assert z_basia.status == 'czeka_na_oplacenie'        # Basia ma dopłatę
    assert z_ania.status == 'oplacone'                   # Ania nic nie dopłaca
    assert paczka.status == 'czeka_na_oplacenie'          # paczka = najmniej zaawansowany


def test_zbiorcza_odmawia_zamowienia_spoza_uczestniczek(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import dorzuc_zamowienie, DorzucanieError
    ania, basia = make_user(), make_user()
    paczka, _ = zbiorcza(ania, basia)
    obce = make_order(make_user(), status='dostarczone_gom', order_type='on_hand')

    with pytest.raises(DorzucanieError):
        dorzuc_zamowienie(paczka, obce)


def test_zbiorcza_spakowana_wraca_do_pakowania_razem_ze_zrodlami(db, make_user, zbiorcza, make_order):
    from modules.orders.consolidation import propaguj_na_zrodla
    from modules.orders.dorzucanie import dorzuc_zamowienie
    ania, basia = make_user(), make_user()
    paczka, zrodla = zbiorcza(ania, basia)
    for o in paczka.orders:
        o.status = 'spakowane'
    paczka.status = 'spakowane'
    propaguj_na_zrodla(paczka)
    db.session.commit()
    nowe = make_order(ania, status='dostarczone_gom', order_type='on_hand')

    dorzuc_zamowienie(paczka, nowe)
    db.session.commit()

    assert paczka.status == 'oplacone'
    assert [z.status for z in zrodla] == ['oplacone', 'oplacone']


# ---------- zlecenie źródłowe w środku paczki ----------

def test_dorzucenie_na_zlecenie_zrodlowe_trafia_do_paczki(db, make_user, zbiorcza, make_order):
    from modules.orders.dorzucanie import blokada_zlecenia, dorzuc_zamowienie, klientki_do_dorzucenia
    ania, basia = make_user(), make_user()
    paczka, (z_ania, z_basia) = zbiorcza(ania, basia)
    nowe = make_order(basia, status='dostarczone_gom', order_type='on_hand')
    make_order(ania, status='dostarczone_gom', order_type='on_hand')

    assert blokada_zlecenia(z_basia) is None
    [k] = klientki_do_dorzucenia(z_basia)                 # tylko właścicielka źródła
    assert k['user_id'] == basia.id

    wynik = dorzuc_zamowienie(z_basia, nowe)
    db.session.commit()

    ro = _junction(nowe)
    assert ro.shipping_request_id == paczka.id
    assert ro.source_request_id == z_basia.id
    assert wynik.paczka is paczka
    assert z_basia.request_orders == []                   # źródło dalej bez własnych wierszy


# ---------- trasy ----------

def test_trasa_get_zbiorczej_zwraca_klientki(client, db, make_user, login, zbiorcza, make_order):
    login(make_user(role='admin', profile_completed=True))
    ania, basia = make_user(first_name='Ania'), make_user(first_name='Basia')
    paczka, _ = zbiorcza(ania, basia)
    make_order(basia, status='dostarczone_gom', order_type='on_hand')

    data = client.get(f'/admin/orders/shipping-requests/{paczka.id}/dorzuc-zamowienie').get_json()

    assert data['blokada'] is None
    assert [k['user_id'] for k in data['klientki']] == [ania.id, basia.id]
    assert data['klientki'][1]['zlecenie']


def test_trasa_post_zbiorczej_mail_do_zlecenia_klientki(client, db, make_user, login,
                                                       zbiorcza, make_order, maile):
    login(make_user(role='admin', profile_completed=True))
    ania, basia = make_user(), make_user()
    paczka, (z_ania, z_basia) = zbiorcza(ania, basia)
    nowe = make_order(basia, status='dostarczone_gom', order_type='on_hand')

    r = client.post(f'/admin/orders/shipping-requests/{paczka.id}/dorzuc-zamowienie',
                    json={'order_id': nowe.id, 'powiadom': True})

    assert r.status_code == 200, r.get_json()
    assert maile == [(z_basia.id, nowe.id)]               # mail o JEJ zleceniu, nie o paczce


def test_lista_wms_pokazuje_przycisk_przy_zbiorczej(client, db, make_user, login, zbiorcza):
    login(make_user(role='admin', profile_completed=True))
    paczka, _ = zbiorcza(make_user(), make_user())

    html = client.get('/admin/orders/wms?tab=shipping').get_data(as_text=True)

    assert f'/admin/orders/shipping-requests/{paczka.id}/dorzuc-zamowienie' in html


def test_okienko_ma_wybor_klientki(client, db, make_user, login, zbiorcza):
    login(make_user(role='admin', profile_completed=True))
    zbiorcza(make_user(), make_user())
    html = client.get('/admin/orders/wms?tab=shipping').get_data(as_text=True)
    assert 'id="dorzucClientSelect"' in html
