"""WMS pokazuje przy pozycjach exclusive, ile sztuk to cały album, a ile samo incl.

Wybór klientki zapisuje okno „Zamówienie do Polski” w `incl_only_quantity`
(reszta sztuk to albumy). Przy zbieraniu i pakowaniu trzeba to widzieć od razu,
bez wchodzenia w zamówienie.
"""

from decimal import Decimal

import pytest


@pytest.fixture
def pozycja(db, make_user, make_order, make_product):
    from modules.orders.models import OrderItem

    def _make(order_type='exclusive', ilosc=2, incl=0, user=None, order=None, **kwargs):
        if order is None:
            order = make_order(user=user or make_user(), order_type=order_type)
        produkt = None if kwargs.get('is_custom') else make_product()
        item = OrderItem(
            order_id=order.id,
            product_id=produkt.id if produkt else None,
            custom_name='Pełny set' if produkt is None else None,
            quantity=ilosc,
            incl_only_quantity=incl,
            price=Decimal('10.00'),
            total=Decimal('10.00') * ilosc,
            **kwargs,
        )
        db.session.add(item)
        db.session.commit()
        return item
    return _make


def test_exclusive_bez_incl_to_same_albumy(pozycja):
    assert pozycja(ilosc=2, incl=0).album_incl_split == (2, 0)


def test_exclusive_mieszane(pozycja):
    assert pozycja(ilosc=2, incl=1).album_incl_split == (1, 1)


def test_exclusive_samo_incl(pozycja):
    assert pozycja(ilosc=3, incl=3).album_incl_split == (0, 3)


def test_incl_wieksze_niz_ilosc_przyciete(pozycja):
    """incl_only_quantity dotyczy całego zamówienia — może przekraczać tę pozycję."""
    assert pozycja(ilosc=2, incl=5).album_incl_split == (0, 2)


@pytest.mark.parametrize('typ', ['pre_order', 'on_hand'])
def test_inne_typy_zamowien_bez_podzialu(pozycja, typ):
    assert pozycja(order_type=typ, ilosc=2, incl=0).album_incl_split is None


def test_pozycja_custom_bez_podzialu(pozycja):
    assert pozycja(is_custom=True).album_incl_split is None


def test_gratis_bez_podzialu(pozycja):
    assert pozycja(is_bonus=True).album_incl_split is None


def test_dane_sesji_wms_niosa_podzial(db, make_user, make_order, pozycja):
    from modules.orders.wms import _build_session_data
    from modules.orders.wms_models import WmsSession, WmsSessionOrder

    admin = make_user(role='admin', email='magazyn-incl@example.com')
    order = make_order(user=make_user(), order_type='exclusive')
    pozycja(order=order, ilosc=2, incl=1)
    pre = make_order(user=make_user(), order_type='pre_order')
    pozycja(order=pre, ilosc=1)

    sesja = WmsSession(session_token='tok-incl-1', user_id=admin.id, status='active')
    db.session.add(sesja)
    db.session.flush()
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=order.id, sort_order=0))
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=pre.id, sort_order=1))
    db.session.commit()

    dane = _build_session_data(sesja)
    po_id = {o['id']: o['items'][0] for o in dane['orders']}

    assert po_id[order.id]['album_quantity'] == 1
    assert po_id[order.id]['incl_quantity'] == 1
    assert po_id[pre.id]['album_quantity'] is None
    assert po_id[pre.id]['incl_quantity'] is None


def test_lista_zlecen_wms_pokazuje_plakietki(db, client, login, make_user, make_order, pozycja):
    from modules.orders.models import ShippingRequest, ShippingRequestOrder

    klientka = make_user()
    sr = ShippingRequest(
        request_number=ShippingRequest.generate_request_number(),
        user_id=klientka.id,
        status='czeka_na_wycene',
    )
    db.session.add(sr)
    db.session.flush()
    order = make_order(user=klientka, order_type='exclusive')
    db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=order.id))
    db.session.commit()
    pozycja(order=order, ilosc=2, incl=1)
    login(make_user(role='admin', email='admin-incl@example.com'))

    html = client.get('/admin/orders/wms').get_data(as_text=True)

    assert 'CAŁY ALBUM ×1' in html
    assert 'SAMO INCL ×1' in html


# --- Strona „sprzedaż samych POB-ów” ------------------------------------------
# Przy samych POB-ach klientka dostaje samą kartę — ani albumu, ani incl.
# Plakietka „CAŁY ALBUM” byłaby wtedy nieprawdą, więc pokazujemy „SAM POB”.

@pytest.fixture
def zamowienie_z_pobow(db, make_user, make_order):
    from modules.offers.models import OfferPage

    def _make(pob_only=True):
        autor = make_user(role='admin')
        strona = OfferPage(name='Drop POB', token=OfferPage.generate_token(),
                           status='active', created_by=autor.id, pob_only=pob_only)
        db.session.add(strona)
        db.session.commit()
        return make_order(user=make_user(), order_type='exclusive', offer_page_id=strona.id)
    return _make


def test_strona_z_pobami_bez_podzialu_album_incl(pozycja, zamowienie_z_pobow):
    item = pozycja(order=zamowienie_z_pobow(), ilosc=2, incl=0)
    assert item.album_incl_split is None
    assert item.pob_only_quantity == 2


def test_zwykla_strona_exclusive_bez_sam_pob(pozycja, zamowienie_z_pobow):
    item = pozycja(order=zamowienie_z_pobow(pob_only=False), ilosc=2, incl=0)
    assert item.album_incl_split == (2, 0)
    assert item.pob_only_quantity is None


@pytest.mark.parametrize('kwargs', [{'is_bonus': True}, {'is_custom': True}])
def test_sam_pob_nie_dotyczy_gratisu_ani_pozycji_custom(pozycja, zamowienie_z_pobow, kwargs):
    assert pozycja(order=zamowienie_z_pobow(), **kwargs).pob_only_quantity is None


def test_sam_pob_tylko_dla_exclusive(db, pozycja, zamowienie_z_pobow):
    order = zamowienie_z_pobow()
    order.order_type = 'pre_order'
    db.session.commit()
    assert pozycja(order=order, ilosc=1).pob_only_quantity is None


def test_dane_sesji_wms_niosa_sam_pob(db, make_user, pozycja, zamowienie_z_pobow):
    from modules.orders.wms import _build_session_data
    from modules.orders.wms_models import WmsSession, WmsSessionOrder

    admin = make_user(role='admin', email='magazyn-pob@example.com')
    order = zamowienie_z_pobow()
    pozycja(order=order, ilosc=3)
    sesja = WmsSession(session_token='tok-pob-1', user_id=admin.id, status='active')
    db.session.add(sesja)
    db.session.flush()
    db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=order.id, sort_order=0))
    db.session.commit()

    item = _build_session_data(sesja)['orders'][0]['items'][0]

    assert item['pob_quantity'] == 3
    assert item['album_quantity'] is None
    assert item['incl_quantity'] is None


def test_lista_zlecen_wms_pokazuje_sam_pob(db, client, login, make_user, pozycja,
                                           zamowienie_z_pobow):
    from modules.orders.models import ShippingRequest, ShippingRequestOrder

    order = zamowienie_z_pobow()
    sr = ShippingRequest(
        request_number=ShippingRequest.generate_request_number(),
        user_id=order.user_id,
        status='czeka_na_wycene',
    )
    db.session.add(sr)
    db.session.flush()
    db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=order.id))
    db.session.commit()
    pozycja(order=order, ilosc=2)
    login(make_user(role='admin', email='admin-pob@example.com'))

    html = client.get('/admin/orders/wms').get_data(as_text=True)

    assert 'SAM POB ×2' in html
    assert 'CAŁY ALBUM' not in html
