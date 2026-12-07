"""Wysyłka tylko do Paczkomatów InPost (decyzja Karoliny, 07.12.2026).

Kurier na adres domowy i Orlen Paczka są wyłączone na stałe:
- nie da się dodać takiego adresu (web i aplikacja mobilna),
- stare zapisane adresy zostają na koncie, ale nie da się na nie zlecić wysyłki
  ani złożyć zamówienia ze sklepu z wysyłką.
"""
import json

import pytest

KOMUNIKAT_FRAGMENT = 'Paczkomat'


def _inpost(**over):
    d = {'address_type': 'pickup_point', 'pickup_courier': 'InPost',
         'pickup_point_id': 'WAW01M', 'pickup_address': 'Kwiatowa 2',
         'pickup_postal_code': '00-002', 'pickup_city': 'Warszawa'}
    d.update(over)
    return d


def _orlen(**over):
    return _inpost(pickup_courier='Orlen Paczka', pickup_point_id='PL123', **over)


def _home(**over):
    d = {'address_type': 'home', 'shipping_name': 'Jan Kowalski',
         'shipping_address': 'Główna 1', 'shipping_postal_code': '00-001',
         'shipping_city': 'Warszawa'}
    d.update(over)
    return d


def _stary_adres(db, user, dane):
    """Adres zapisany przed wyłączeniem — prosto do bazy, z pominięciem walidacji."""
    from modules.auth.models import ShippingAddress
    a = ShippingAddress(user_id=user.id, **dane)
    db.session.add(a)
    db.session.commit()
    return a


def _seed(db):
    from modules.auth.models import Settings
    Settings.set_value('shipping_request_allowed_statuses',
                       json.dumps(['dostarczone_gom']), type='json')


# --- model ---------------------------------------------------------------

@pytest.mark.parametrize('dane, dozwolony', [
    (_inpost(), True),
    (_inpost(pickup_courier='inpost'), True),
    (_orlen(), False),
    (_home(), False),
])
def test_adres_dozwolony_tylko_paczkomat_inpost(db, make_user, dane, dozwolony):
    a = _stary_adres(db, make_user(), dane)
    assert a.is_delivery_enabled is dozwolony


# --- dodawanie adresu ----------------------------------------------------

@pytest.mark.parametrize('dane', [_home(), _orlen()])
def test_walidacja_odrzuca_kuriera_i_orlen(db, dane):
    from modules.client.shipping_service import validate_address_payload
    ok, err = validate_address_payload(dane)
    assert not ok and err['code'] == 'delivery_disabled'


def test_walidacja_przepuszcza_paczkomat(db):
    from modules.client.shipping_service import validate_address_payload
    assert validate_address_payload(_inpost()) == (True, None)


@pytest.mark.parametrize('dane', [_home(), _orlen()])
def test_web_nie_doda_adresu_kuriera_ani_orlen(client, db, make_user, login, dane):
    from modules.auth.models import ShippingAddress
    u = make_user(profile_completed=True)
    login(u)
    r = client.post('/client/shipping/addresses/add', json=dane,
                    headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 400
    assert KOMUNIKAT_FRAGMENT in r.get_json()['message']
    assert ShippingAddress.query.filter_by(user_id=u.id).count() == 0


# --- zlecenie wysyłki ----------------------------------------------------

@pytest.mark.parametrize('dane', [_home(), _orlen()])
def test_zlecenie_na_stary_adres_odrzucone(db, make_user, make_order, dane):
    from modules.client.shipping_service import validate_and_create_request
    from modules.orders.models import ShippingRequest
    _seed(db)
    u = make_user()
    o = make_order(u, status='dostarczone_gom')
    a = _stary_adres(db, u, dane)
    ok, err, req = validate_and_create_request(u, [o.id], a.id)
    assert not ok and err['code'] == 'delivery_disabled' and req is None
    assert ShippingRequest.query.count() == 0


def test_zlecenie_na_paczkomat_dziala(db, make_user, make_order):
    from modules.client.shipping_service import validate_and_create_request
    _seed(db)
    u = make_user()
    o = make_order(u, status='dostarczone_gom')
    a = _stary_adres(db, u, _inpost())
    ok, err, req = validate_and_create_request(u, [o.id], a.id)
    assert ok, err
    db.session.refresh(o)
    assert o.delivery_method == 'paczkomat'


def test_web_zlecenie_na_stary_adres_ma_komunikat(client, db, make_user, make_order, login):
    _seed(db)
    u = make_user(profile_completed=True)
    login(u)
    o = make_order(u, status='dostarczone_gom')
    a = _stary_adres(db, u, _home())
    r = client.post('/client/shipping/requests/create',
                    json={'order_ids': [o.id], 'address_id': a.id},
                    headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 400
    assert KOMUNIKAT_FRAGMENT in r.get_json()['error']


# --- zamówienie ze sklepu z wysyłką ---------------------------------------

def test_sklep_z_wysylka_na_stary_adres_odrzucony(db, make_user, make_product):
    from modules.client import cart_service
    from modules.orders.models import Order
    from tests.test_mobile_api_cart import _onhand_order_type, _onhand_type
    _onhand_order_type(db)
    u = make_user()
    p = make_product(product_type_id=_onhand_type(db).id, quantity=5, sale_price=10)
    cart_service.add_to_cart(u.id, p.id, 1)
    a = _stary_adres(db, u, _orlen())
    res = cart_service.place_order_on_hand(u.id, create_shipping=True, address_id=a.id)
    assert res.ok is False and res.code == 'delivery_disabled'
    assert KOMUNIKAT_FRAGMENT in res.message
    assert Order.query.filter_by(user_id=u.id).count() == 0


# --- aplikacja mobilna ---------------------------------------------------

def _auth(client, db, make_user):
    u = make_user()
    u.set_password('Haslo123!')
    db.session.commit()
    r = client.post('/api/mobile/v1/auth/login', json={'email': u.email, 'password': 'Haslo123!'})
    return {'Authorization': f'Bearer {r.get_json()["data"]["access_token"]}'}, u


@pytest.mark.parametrize('dane', [_home(), _orlen()])
def test_mobile_nie_doda_adresu_kuriera_ani_orlen(client, db, make_user, dane):
    h, _ = _auth(client, db, make_user)
    r = client.post('/api/mobile/v1/shipping/addresses', json=dane, headers=h)
    assert r.status_code == 400
    assert r.get_json()['error']['code'] == 'delivery_disabled'


def test_mobile_lista_adresow_mowi_ktory_jest_wylaczony(client, db, make_user):
    h, u = _auth(client, db, make_user)
    _stary_adres(db, u, _home())
    _stary_adres(db, u, _inpost())
    lst = client.get('/api/mobile/v1/shipping/addresses', headers=h).get_json()['data']['addresses']
    assert sorted(x['delivery_enabled'] for x in lst) == [False, True]


# --- ekrany klientki -----------------------------------------------------

def test_strona_adresow_pokazuje_tylko_paczkomat_i_oznacza_stare(client, db, make_user, login):
    u = make_user(profile_completed=True)
    login(u)
    _stary_adres(db, u, _home(name='Dom'))
    _stary_adres(db, u, _inpost(name='Praca'))
    html = client.get('/client/shipping/addresses').get_data(as_text=True)
    assert 'Wysyłamy tylko do Paczkomatów' in html
    assert 'data-type="home"' not in html                  # nie ma wyboru kuriera
    assert 'data-courier="Orlen Paczka"' not in html       # ani Orlen
    assert 'data-courier="InPost"' in html
    assert html.count('address-card__disabled-note') == 1  # tylko stary adres domowy


def test_wybor_adresu_przy_zleceniu_wysylki_blokuje_stare(client, db, make_user, login):
    u = make_user(profile_completed=True)
    login(u)
    stary = _stary_adres(db, u, _home(name='Dom', is_default=True))
    nowy = _stary_adres(db, u, _inpost(name='Praca'))
    html = client.get('/client/shipping/requests').get_data(as_text=True)
    opcja_stara = html.split(f'<option value="{stary.id}"')[1].split('</option>')[0]
    opcja_nowa = html.split(f'<option value="{nowy.id}"')[1].split('</option>')[0]
    assert 'disabled' in opcja_stara and 'selected' not in opcja_stara
    assert 'wyłączony' in opcja_stara
    assert 'disabled' not in opcja_nowa
