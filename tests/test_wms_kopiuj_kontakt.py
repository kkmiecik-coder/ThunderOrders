"""Lista paczek w WMS: małe przyciski „Skopiuj” przy telefonie, e-mailu i kodzie paczkomatu.

Przycisk niesie samą wartość w `data-copy-text`; kopiowanie do schowka i toast
„Skopiowano” robi wms-dashboard.js.
"""

import re

import pytest


@pytest.fixture
def paczka(db, make_user, make_order):
    from modules.orders.models import ShippingRequest, ShippingRequestOrder

    def _make(klientka, **pola):
        sr = ShippingRequest(
            request_number=ShippingRequest.generate_request_number(),
            user_id=klientka.id,
            status='czeka_na_wycene',
            **pola,
        )
        db.session.add(sr)
        db.session.flush()
        order = make_order(user=klientka)
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=order.id))
        db.session.commit()
        return sr
    return _make


def _lista_wms(client, login, make_user):
    login(make_user(role='admin', email='admin-kopiuj@example.com'))
    return client.get('/admin/orders/wms').get_data(as_text=True)


def test_przyciski_przy_telefonie_mailu_i_paczkomacie(client, login, make_user, paczka):
    klientka = make_user(email='ania.kopiuj@example.com', phone='+48 600 700 800',
                         first_name='Ania', last_name='Test')
    paczka(klientka, address_type='pickup_point', pickup_courier='InPost',
           pickup_point_id='WAW123M', pickup_address='ul. Prosta 1',
           pickup_postal_code='00-001', pickup_city='Warszawa')

    html = _lista_wms(client, login, make_user)

    assert 'data-copy-text="ania.kopiuj@example.com"' in html
    assert 'data-copy-text="+48 600 700 800"' in html
    assert 'data-copy-text="WAW123M"' in html
    assert 'aria-label="Skopiuj e-mail"' in html
    assert 'aria-label="Skopiuj telefon"' in html
    assert 'aria-label="Skopiuj kod paczkomatu"' in html


def test_adres_domowy_bez_przycisku_paczkomatu(client, login, make_user, paczka):
    klientka = make_user(email='basia.kopiuj@example.com', phone='500100200')
    paczka(klientka, address_type='home', shipping_name='Basia Test',
           shipping_address='ul. Długa 5', shipping_postal_code='30-001',
           shipping_city='Kraków')

    html = _lista_wms(client, login, make_user)

    assert 'data-copy-text="basia.kopiuj@example.com"' in html
    assert 'data-copy-text="500100200"' in html
    assert 'Skopiuj kod paczkomatu' not in html
    # Adres domowy nie ma własnego przycisku (Karolina wybrała tylko 3 pola).
    assert 'data-copy-text="ul. Długa 5"' not in html


def test_brak_telefonu_bez_przycisku(client, login, make_user, paczka):
    klientka = make_user(email='celina.kopiuj@example.com')
    paczka(klientka, address_type='pickup_point', pickup_courier='InPost',
           pickup_point_id=None, pickup_address='ul. Krótka 2',
           pickup_postal_code='00-002', pickup_city='Warszawa')

    html = _lista_wms(client, login, make_user)

    assert 'Brak telefonu' in html
    assert 'Skopiuj telefon' not in html
    assert 'Skopiuj kod paczkomatu' not in html
    assert 'data-copy-text="celina.kopiuj@example.com"' in html


def test_wartosc_jest_escapowana(app):
    with app.test_request_context():
        from flask import render_template_string
        html = render_template_string(
            '{% from "admin/orders/_copy_btn.html" import copy_btn %}{{ copy_btn(v, "e-mail") }}',
            v='a"b<c>@example.com',
        )
    assert 'data-copy-text="a&#34;b&lt;c&gt;@example.com"' in html
    assert re.search(r'<button type="button" class="sr-copy-btn"', html)
