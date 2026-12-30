"""Jedno liczenie wpłat: `paid_amount` to zawsze suma zatwierdzonych wpłat.

Do tego: dopłata za produkt i wysyłkę PL po KWOCIE (jak E2/E3 w PO/3059), nadpłata
widoczna dla obsługi, kontrola zapłaty przy wysyłce z nowym kosztem i kafelek
„Do zapłaty” liczony osobno dla każdego etapu.
"""
from decimal import Decimal

import pytest

D = Decimal
PROD, KR, CLO, PL = 'product', 'korean_shipping', 'customs_vat', 'domestic_shipping'


def wplata(db, o, etap, kwota, status='approved', dowod=None):
    from modules.orders.models import PaymentConfirmation
    c = PaymentConfirmation(order_id=o.id, payment_stage=etap, amount=D(kwota), status=status,
                            proof_file=dowod)
    db.session.add(c)
    db.session.commit()
    return c


@pytest.fixture
def zam(db, make_user, make_order, strona_sprzedazy):
    return make_order(make_user(profile_completed=True), order_type='pre_order', status='nowe',
                      payment_stages=4, offer_page_id=1, total_amount=D('100.00'))


@pytest.fixture
def admin(make_user, login):
    a = make_user(role='admin', profile_completed=True)
    login(a)
    return a


# ---------------------------------------------------------------- jedno liczenie

def test_zatwierdzenie_nie_dolicza_kwoty_wpisanej_recznie(db, zam, client, admin):
    """PO/461: 760 zł wpisane ręcznie + dowód na 760 zł dawało 1520 zł."""
    zam.paid_amount = D('100.00')
    c = wplata(db, zam, PROD, '100.00', status='pending')
    assert client.post(f'/admin/payment-confirmations/{c.id}/approve').status_code == 200
    db.session.refresh(zam)
    assert zam.paid_amount == D('100.00')


def test_masowe_zatwierdzenie_i_odrzucenie_licza_sume(db, zam, client, admin):
    zam.paid_amount = D('55.00')
    a = wplata(db, zam, PROD, '100.00', status='pending')
    b = wplata(db, zam, KR, '20.00', status='pending')
    r = client.post('/admin/payment-confirmations/bulk-approve', json={'confirmation_ids': [a.id, b.id]})
    assert r.status_code == 200, r.get_json()
    db.session.refresh(zam)
    assert zam.paid_amount == D('120.00')
    r = client.post(f'/admin/payment-confirmations/{b.id}/reject',
                    json={'rejection_reason': 'Przelew nie dotarł na konto'})
    assert r.status_code == 200
    db.session.refresh(zam)
    assert zam.paid_amount == D('100.00')


def test_rejestracja_wplaty_liczy_sume(db, zam, client, admin):
    zam.paid_amount = D('100.00')
    db.session.commit()
    r = client.post(f'/admin/payment-confirmations/register/{zam.id}',
                    json={'payment_stage': PROD, 'amount': '100.00'})
    assert r.status_code == 200 and r.get_json()['paid_amount'] == 100.0


def test_nie_da_sie_wpisac_kwoty_recznie(zam, client, admin):
    assert client.post(f'/admin/orders/{zam.id}/payment', json={'paid_amount': 5}).status_code in (404, 405)
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'togglePaymentEditor' not in html and 'paidAmountInput' not in html


def test_stary_rozjazd_widac_i_mozna_przeliczyc(db, zam, client, admin):
    zam.paid_amount = D('200.00')
    wplata(db, zam, PROD, '100.00')
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'id="recalculatePayment"' in html
    r = client.post(f'/admin/orders/{zam.id}/payment/recalculate')
    assert r.status_code == 200
    db.session.refresh(zam)
    assert zam.paid_amount == D('100.00')
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'id="recalculatePayment"' not in html


def test_przeliczanie_tylko_dla_admina(zam, client, login):
    login(zam.user)
    assert client.post(f'/admin/orders/{zam.id}/payment/recalculate').status_code in (302, 403)


# ---------------------------------------------------------------- dopłata za produkt i wysyłkę PL

def test_wzrost_ceny_otwiera_doplate_za_produkt(db, zam):
    wplata(db, zam, PROD, '100.00')
    assert zam.product_payment_status == 'approved' and zam.can_upload_product_payment is False
    zam.total_amount = D('130.00')
    db.session.commit()
    assert zam.product_payment_status == 'none'
    assert zam.can_upload_product_payment is True
    assert zam.stage_1_remaining == D('30.00') and zam.stage_1_paid == D('100.00')


def test_spadek_ceny_zostawia_oplacone(db, zam):
    wplata(db, zam, PROD, '100.00')
    zam.total_amount = D('80.00')
    db.session.commit()
    assert zam.product_payment_status == 'approved' and zam.stage_1_remaining == 0


def test_klient_doplaca_za_produkt_sama_roznice(db, zam, client, login, monkeypatch):
    from modules.client import payment_confirmation_service as svc
    from modules.orders.models import PaymentConfirmation
    monkeypatch.setattr(svc, '_submit_ocr', lambda *a: None)
    monkeypatch.setattr(svc, '_notify_admins', lambda *a: None)
    wplata(db, zam, PROD, '100.00', dowod='stary.jpg')
    zam.total_amount = D('130.00')
    db.session.commit()
    login(zam.user)
    html = client.get('/client/payment-confirmations').get_data(as_text=True)
    assert 'data-amount="30.00"' in html and 'już opłacone 100.00 zł' in html
    html = client.get(f'/client/orders/{zam.id}').get_data(as_text=True)
    assert '<strong>30.00 PLN</strong>' in html and 'Dopłata' in html

    svc.record_bulk_payment_proofs(zam.user, [{'order_id': zam.id, 'stages': [PROD]}], 'nowy.jpg', None)
    wiersze = PaymentConfirmation.query.filter_by(order_id=zam.id).order_by(PaymentConfirmation.id).all()
    assert [(c.amount, c.status, c.proof_file) for c in wiersze] == [
        (D('100.00'), 'approved', 'stary.jpg'), (D('30.00'), 'pending', 'nowy.jpg')]


def test_admin_rejestruje_doplate_za_produkt(db, zam, client, admin):
    wplata(db, zam, PROD, '100.00')
    zam.total_amount = D('130.00')
    db.session.commit()
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'data-amount="30.00"' in html
    url = f'/admin/payment-confirmations/register/{zam.id}'
    assert client.post(url, json={'payment_stage': PROD, 'amount': '30.00'}).status_code == 200
    db.session.refresh(zam)
    assert zam.product_payment_status == 'approved' and zam.paid_amount == D('130.00')
    assert client.post(url, json={'payment_stage': PROD, 'amount': '1.00'}).status_code == 409


def test_wzrost_kosztu_wysylki_pl_otwiera_doplate(db, zam, client, login):
    zam.shipping_cost = D('15.00')
    wplata(db, zam, PL, '15.00')
    assert zam.stage_4_status == 'approved'
    zam.shipping_cost = D('21.00')
    db.session.commit()
    assert zam.stage_4_status == 'none' and zam.stage_4_remaining == D('6.00')
    login(zam.user)
    html = client.get('/client/payment-confirmations').get_data(as_text=True)
    assert 'data-shipping-cost-amount="6.00"' in html and 'już opłacone 15.00 zł' in html


def test_zaleglosci_i_mail_podaja_kwote_doplaty(app, db, zam):
    from modules.orders.payment_overdue_service import STAGE_DEFINITIONS
    from utils.email_manager import EmailManager
    wplata(db, zam, PROD, '100.00')
    wplata(db, zam, PL, '15.00')
    zam.total_amount, zam.shipping_cost = D('130.00'), D('21.00')
    db.session.commit()
    assert STAGE_DEFINITIONS['product']['amount'](zam) == D('30.00')
    assert STAGE_DEFINITIONS['domestic_shipping']['amount'](zam) == D('6.00')
    with app.test_request_context():
        msg = EmailManager.build_payment_reminder_message(zam, stage='product')
    assert '30.00' in msg.html and '130.00' not in msg.html


def test_pre_order_z_doplata_nie_znika_z_kolekcji(db, zam):
    from modules.client.collection_incoming import _order_qualifies
    wplata(db, zam, PROD, '100.00')
    zam.total_amount = D('130.00')
    db.session.commit()
    assert _order_qualifies(zam) is True


def test_mobilne_api_podaje_kwote_doplaty(app, db, zam):
    from modules.api_mobile.orders_routes import _serialize_payment_stages
    wplata(db, zam, PROD, '100.00')
    wplata(db, zam, PL, '15.00')
    zam.total_amount, zam.shipping_cost = D('130.00'), D('21.00')
    db.session.commit()
    with app.test_request_context():
        etapy = {e['stage']: e for e in _serialize_payment_stages(zam)}
    assert etapy[PROD]['amount'] == 3000 and etapy[PROD]['can_upload'] is True
    assert etapy[PL]['amount'] == 600


# ---------------------------------------------------------------- nadpłata

def test_nadplate_widzi_obsluga_a_klient_nie(db, zam, client, admin, login):
    """PO/25: klient zapłacił 199 zł, po usunięciu dwóch rzeczy zostało 91 zł."""
    wplata(db, zam, PROD, '199.00')
    zam.total_amount = D('91.00')
    db.session.commit()
    assert [(n['stage'], n['amount']) for n in zam.nadplaty] == [(PROD, D('108.00'))]
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'do zwrotu 108.00 PLN' in html
    login(zam.user)
    for url in (f'/client/orders/{zam.id}', '/client/payment-confirmations'):
        assert 'do zwrotu' not in client.get(url).get_data(as_text=True).lower()


def test_rozliczenie_nadplaty(db, zam, client, admin):
    wplata(db, zam, PROD, '199.00', dowod='dowod.jpg')
    zam.total_amount, zam.paid_amount = D('91.00'), D('199.00')
    db.session.commit()
    url = f'/admin/payment-confirmations/refund/{zam.id}'
    r = client.post(url, json={'payment_stage': PROD})
    assert r.status_code == 200, r.get_json()
    db.session.refresh(zam)
    assert zam.paid_amount == D('91.00') and zam.nadplaty == []
    assert zam.product_payment_status == 'approved'
    # dowód klienta dalej jest „tym” potwierdzeniem etapu
    assert zam.product_payment_confirmation.proof_file == 'dowod.jpg'
    # drugie kliknięcie niczego nie odejmie
    assert client.post(url, json={'payment_stage': PROD}).status_code == 409
    assert client.post(url, json={'payment_stage': 'xyz'}).status_code == 400


def test_rozliczenie_nadplaty_tylko_dla_admina(db, zam, client, login):
    wplata(db, zam, PROD, '199.00')
    login(zam.user)
    r = client.post(f'/admin/payment-confirmations/refund/{zam.id}', json={'payment_stage': PROD})
    assert r.status_code in (302, 403)


# ---------------------------------------------------------------- wysyłka z nowym kosztem

@pytest.fixture
def zlecenie(db, make_user, make_order):
    from tests.test_bramka_platnosci_wysylki import _seed_statuses, _zlecenie
    _seed_statuses(db)
    wynik = _zlecenie(db, make_user, make_order, ['15.00'])
    sr = wynik[0] if isinstance(wynik, tuple) else wynik
    wplata(db, sr.active_orders[0], PL, '15.00')
    return sr


def test_wyzszy_koszt_przy_wysylce_zatrzymuje_paczke(db, zlecenie):
    from modules.orders.wms_utils import ShippingRequestUnpaid, ship_shipping_request
    o = zlecenie.active_orders[0]
    with pytest.raises(ShippingRequestUnpaid) as e:
        ship_shipping_request(zlecenie, order_costs=[{'order_id': o.id, 'shipping_cost': '21.00'}])
    assert '6.00 zł' in str(e.value)
    assert zlecenie.status == 'spakowane' and o.shipping_cost == D('15.00')


@pytest.mark.parametrize('koszt', ['15.00', '12.50'])
def test_ten_sam_lub_nizszy_koszt_nie_zatrzymuje(db, zlecenie, koszt):
    from modules.orders.wms_utils import ship_shipping_request
    o = zlecenie.active_orders[0]
    ship_shipping_request(zlecenie, order_costs=[{'order_id': o.id, 'shipping_cost': koszt}])
    assert zlecenie.status == 'wyslane' and o.shipping_cost == D(koszt)


# ---------------------------------------------------------------- kafelek „Do zapłaty”

def test_wplata_za_clo_nie_pomniejsza_dlugu_za_produkt(db, zam, make_order):
    from modules.orders.platnosci import suma_do_zaplaty
    zam.customs_vat_sale_cost, zam.paid_amount = D('40.00'), D('40.00')
    wplata(db, zam, CLO, '40.00')
    assert suma_do_zaplaty() == D('100.00')
    # nadpłata jednego zamówienia nie zjada długu drugiego, anulowane się nie liczy
    b = make_order(zam.user, total_amount=D('50.00'), order_type='on_hand', payment_stages=3,
                   proxy_shipping_cost=D('9.00'), customs_vat_sale_cost=D('9.00'))
    wplata(db, b, PROD, '80.00')
    make_order(zam.user, total_amount=D('70.00'), status='anulowane')
    assert suma_do_zaplaty() == D('100.00')
    zam.proxy_shipping_cost, zam.shipping_cost = D('7.00'), D('3.00')
    db.session.commit()
    assert suma_do_zaplaty() == D('110.00')


def test_kafelek_uzywa_tej_sumy(db, zam, client, admin, app):
    from flask import template_rendered
    zam.customs_vat_sale_cost, zam.paid_amount = D('40.00'), D('40.00')
    wplata(db, zam, CLO, '40.00')
    zebrane = []
    def zbierz(sender, template, context, **kw):
        zebrane.append(context)
    with template_rendered.connected_to(zbierz, app):
        assert client.get('/admin/dashboard').status_code == 200
    rev = next(c['revenue'] for c in zebrane if 'revenue' in c)
    assert rev['outstanding_remaining'] == 100.0


# ---------------------------------------------------------------- dokładanie produktów

@pytest.mark.parametrize('pola', [
    {'price': D('0.00'), 'total': D('0.00'), 'is_bonus': True},
    {'price': D('30.00'), 'total': D('0.00'), 'is_set_fulfilled': False},
    {'price': D('20.00'), 'total': D('20.00')},                      # inna cena niż dziś
])
def test_dolozony_produkt_nie_wchodzi_za_darmo(db, zam, client, admin, make_product, pola):
    from modules.orders.models import OrderItem
    p = make_product(sale_price=D('30.00'))
    db.session.add(OrderItem(order_id=zam.id, product_id=p.id, quantity=1, **pola))
    db.session.commit()
    r = client.post(f'/admin/orders/{zam.id}/add-products',
                    json={'products': [{'product_id': p.id, 'quantity': 2}]})
    assert r.status_code == 200, r.get_json()
    db.session.refresh(zam)
    assert zam.total_amount == pola['total'] + D('60.00')


def test_zwykla_pozycja_dalej_sie_laczy(db, zam, client, admin, make_product):
    from modules.orders.models import OrderItem
    p = make_product(sale_price=D('30.00'))
    db.session.add(OrderItem(order_id=zam.id, product_id=p.id, quantity=1, price=D('30.00'), total=D('30.00')))
    db.session.commit()
    client.post(f'/admin/orders/{zam.id}/add-products',
                json={'products': [{'product_id': p.id, 'quantity': 2}]})
    pozycje = OrderItem.query.filter_by(order_id=zam.id).all()
    assert [(i.quantity, i.total) for i in pozycje] == [(3, D('90.00'))]
