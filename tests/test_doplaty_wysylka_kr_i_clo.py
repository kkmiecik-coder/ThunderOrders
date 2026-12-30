"""Dopłata za wysyłkę z Korei (E2) i cło/VAT (E3), gdy zamówienie przyszło w kilku paczkach.

PO/3059 (29.12.2026): dwie gazety z dwóch partii. Wysyłka 20,40 zł opłacona w listopadzie,
w grudniu koszt urósł do 41,05 zł. Dashboard pokazywał brakujące 20,65 zł, a strona płatności
„Opłacone” — bo patrzyła, czy ISTNIEJE zatwierdzona wpłata, nie na jej kwotę.
Przy cle dochodził drugi błąd: kwota z kolejnej partii ZASTĘPOWAŁA poprzednią.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

D = Decimal
KR, CLO = 'korean_shipping', 'customs_vat'


@pytest.fixture
def zam(db, make_user, make_order, strona_sprzedazy):
    """Zamówienie Julii: produkt i wysyłka opłacone, potem wysyłka urosła."""
    o = make_order(make_user(profile_completed=True), order_type='pre_order', status='nowe', payment_stages=4,
                   offer_page_id=1, total_amount=D('101.00'), paid_amount=D('121.40'),
                   proxy_shipping_cost=D('41.05'))
    wplata(db, o, 'product', '101.00')
    wplata(db, o, KR, '20.40')
    return o


def wplata(db, o, etap, kwota, status='approved', dowod=None):
    from modules.orders.models import PaymentConfirmation
    c = PaymentConfirmation(order_id=o.id, payment_stage=etap, amount=D(kwota), status=status,
                            proof_file=dowod)
    db.session.add(c)
    db.session.commit()
    return c


def partia(db, order, produkt, nr, stawka=None, e2=None, e3=None):
    """Partia z Korei z jednym produktem, przypięta do zamówienia."""
    from modules.products.models import (PolandOrder, PolandOrderItem, PolandOrderItemOrder,
                                         ProxyOrder, ProxyOrderItem)
    px = ProxyOrder(order_number=f'PRX/D{nr}', order_type='proxy', status='zamowiono')
    db.session.add(px)
    db.session.flush()
    pxi = ProxyOrderItem(proxy_order_id=px.id, product_id=produkt.id, quantity=1,
                         unit_price=10, total_price=10)
    db.session.add(pxi)
    db.session.flush()
    pl = PolandOrder(order_number=f'PRX/PL/D{nr}', proxy_order_id=px.id, status='zamowione',
                     payment_deadline=e2, customs_payment_deadline=e3)
    db.session.add(pl)
    db.session.flush()
    poz = PolandOrderItem(poland_order_id=pl.id, proxy_order_item_id=pxi.id,
                          product_id=produkt.id, quantity=1, customs_vat_percentage=stawka)
    db.session.add(poz)
    db.session.flush()
    db.session.add(PolandOrderItemOrder(poland_order_item_id=poz.id, order_id=order.id, quantity=1))
    db.session.commit()
    return pl, poz


def pozycja(db, o, produkt, cena):
    from modules.orders.models import OrderItem
    db.session.add(OrderItem(order_id=o.id, product_id=produkt.id, quantity=1,
                             price=D(cena), total=D(cena)))
    db.session.commit()


# ---------------------------------------------------------------- dopłata: model

def test_niedoplata_wysylki_kr_otwiera_etap(zam):
    assert zam.stage_2_status == 'none'
    assert zam.can_upload_stage_2 is True
    assert zam.stage_2_remaining == D('20.65')
    # strona płatności i dashboard mówią to samo
    assert zam.stage_2_remaining == zam.remaining_to_pay


def test_niedoplata_cla_otwiera_etap_i_blokuje_wysylke(db, zam):
    zam.customs_vat_sale_cost = D('12.74')
    db.session.commit()
    wplata(db, zam, CLO, '12.74')
    assert zam.stage_3_status == 'approved' and zam.is_customs_vat_settled is True

    zam.customs_vat_sale_cost = D('26.26')
    db.session.commit()
    assert zam.stage_3_status == 'none'
    assert zam.can_upload_stage_3 is True
    assert zam.stage_3_remaining == D('13.52')
    assert zam.is_customs_vat_settled is False


@pytest.mark.parametrize('koszt', ['20.40', '15.00', '0.00'])
def test_oplacone_albo_nadplacone_zostaje_oplacone(db, zam, koszt):
    zam.proxy_shipping_cost = D(koszt)
    db.session.commit()
    assert zam.stage_2_status == 'approved'
    assert zam.can_upload_stage_2 is False


def test_doplata_w_weryfikacji_blokuje_kolejny_dowod(db, zam):
    wplata(db, zam, KR, '20.65', status='pending')
    assert zam.stage_2_status == 'pending'
    assert zam.can_upload_stage_2 is False


def test_odrzucona_doplata_nie_blokuje_gdy_koszt_spadl(db, zam):
    wplata(db, zam, KR, '20.65', status='rejected')
    assert zam.stage_2_status == 'rejected' and zam.can_upload_stage_2 is True
    zam.proxy_shipping_cost = D('20.40')
    db.session.commit()
    assert zam.stage_2_status == 'approved'


# ---------------------------------------------------------------- dopłata: wgranie i zatwierdzenie

def test_klientka_doplaca_roznice_a_stary_dowod_zostaje(db, zam, client, login, make_user, monkeypatch):
    from modules.client import payment_confirmation_service as svc
    from modules.orders.models import PaymentConfirmation
    monkeypatch.setattr(svc, '_submit_ocr', lambda *a: None)
    monkeypatch.setattr(svc, '_notify_admins', lambda *a: None)
    wybor = [{'order_id': zam.id, 'stages': [KR]}]
    assert svc.validate_bulk_upload(zam.user_id, wybor) == (True, None)
    svc.record_bulk_payment_proofs(zam.user, wybor, 'nowy.jpg', None)

    wiersze = PaymentConfirmation.query.filter_by(order_id=zam.id, payment_stage=KR).order_by(
        PaymentConfirmation.id).all()
    assert [(c.amount, c.status) for c in wiersze] == [(D('20.40'), 'approved'), (D('20.65'), 'pending')]

    login(make_user(role='admin', profile_completed=True))
    r = client.post(f'/admin/payment-confirmations/{wiersze[1].id}/approve')
    assert r.status_code == 200
    db.session.refresh(zam)
    assert zam.paid_amount == D('142.05')
    assert zam.remaining_to_pay == 0 and zam.stage_2_status == 'approved'


def test_oplacony_produkt_nie_przyjmuje_drugiego_dowodu(db, zam, monkeypatch):
    from modules.client import payment_confirmation_service as svc
    monkeypatch.setattr(svc, '_submit_ocr', lambda *a: None)
    monkeypatch.setattr(svc, '_notify_admins', lambda *a: None)
    assert svc.record_bulk_payment_proofs(
        zam.user, [{'order_id': zam.id, 'stages': ['product']}], 'x.jpg', None) == []


def test_admin_ksieguje_doplate_poza_systemem(db, zam, client, login, make_user):
    login(make_user(role='admin', profile_completed=True))
    url = f'/admin/payment-confirmations/register/{zam.id}'
    assert client.post(url, json={'payment_stage': KR, 'amount': '20.65'}).status_code == 200
    db.session.refresh(zam)
    assert zam.stage_2_status == 'approved'
    assert client.post(url, json={'payment_stage': KR, 'amount': '1.00'}).status_code == 409


def test_strona_platnosci_pokazuje_doplate(zam, client, login):
    login(zam.user)
    html = client.get('/client/payment-confirmations').get_data(as_text=True)
    assert 'data-proxy-shipping-amount="20.65"' in html
    assert 'data-can-upload-stage2="true"' in html
    assert 'już opłacone 20.40 zł' in html


def test_karty_zamowienia_licza_sama_doplate(zam, client, login, make_user):
    login(zam.user)
    html = client.get(f'/client/orders/{zam.id}').get_data(as_text=True)
    assert '<strong>20.65 PLN</strong>' in html and 'Dopłata' in html
    login(make_user(role='admin', profile_completed=True))
    html = client.get(f'/admin/orders/{zam.id}').get_data(as_text=True)
    assert 'data-amount="20.65"' in html and '<strong>20.65 PLN</strong>' in html


# ---------------------------------------------------------------- cło z kolejnej partii

def test_clo_z_kolejnej_partii_dodaje_sie(db, zam, make_product):
    from modules.products.routes import _distribute_customs_vat_to_client_orders
    a, b = make_product(), make_product()
    pozycja(db, zam, a, '49.00')
    pozycja(db, zam, b, '52.00')
    _, pa = partia(db, zam, a, 1, stawka=D('26'))
    _, pb = partia(db, zam, b, 2)

    _distribute_customs_vat_to_client_orders({a.id: D('26')})
    db.session.commit()
    assert zam.customs_vat_sale_cost == D('12.74')
    wplata(db, zam, CLO, '12.74')

    pb.customs_vat_percentage = D('26')
    wynik = _distribute_customs_vat_to_client_orders({b.id: D('26')})
    db.session.commit()
    assert zam.customs_vat_sale_cost == D('26.26')
    assert wynik[zam.id] == {'old': 12.74, 'new': 26.26}
    assert zam.stage_3_remaining == D('13.52')

    # powtórne zapisanie tej samej partii niczego nie dubluje, korekta stawki działa
    _distribute_customs_vat_to_client_orders({b.id: D('26')})
    assert zam.customs_vat_sale_cost == D('26.26')
    _distribute_customs_vat_to_client_orders({b.id: D('0')})
    assert zam.customs_vat_sale_cost == D('12.74')


def test_druga_partia_bez_cla_nie_jest_blokowana(db, zam, make_product, client, login, make_user):
    """Dawniej: „nie można wyzerować” (409), bo druga partia „kasowała” opłacone cło z pierwszej."""
    a, b = make_product(sale_price=D('49')), make_product(sale_price=D('52'))
    pozycja(db, zam, a, '49.00')
    pozycja(db, zam, b, '52.00')
    partia(db, zam, a, 1, stawka=D('26'))
    _, pb = partia(db, zam, b, 2)
    zam.customs_vat_sale_cost = D('12.74')
    db.session.commit()
    wplata(db, zam, CLO, '12.74')
    login(make_user(role='admin', profile_completed=True))
    r = client.put('/admin/products/api/update-poland-customs-vat',
                   json={'items': [{'poland_order_item_id': pb.id}], 'no_customs': True})
    assert r.status_code == 200, r.get_json()
    db.session.refresh(zam)
    assert zam.customs_vat_sale_cost == D('12.74')


def test_nie_da_sie_wyzerowac_cla_oplaconego_w_czesci(db, zam, client, login, make_user):
    zam.customs_vat_sale_cost = D('26.26')
    db.session.commit()
    wplata(db, zam, CLO, '12.74')
    login(make_user(role='admin', profile_completed=True))
    r = client.post(f'/admin/orders/{zam.id}/update-field',
                    json={'field': 'customs_vat_sale_cost', 'value': '0'})
    assert r.status_code == 409


# ---------------------------------------------------------------- terminy, przypomnienia, maile

TERAZ = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


def test_doplata_ma_termin_nowej_partii_a_nie_starej(db, zam, make_product):
    from modules.orders.payment_overdue_service import get_order_overdue_stages
    a, b = make_product(), make_product()
    stary, nowy = TERAZ - timedelta(days=27), TERAZ + timedelta(days=3)
    partia(db, zam, a, 1, e2=stary, e3=stary)
    partia(db, zam, b, 2, e2=nowy, e3=nowy)
    assert zam.get_shipping_kr_deadline() == nowy
    assert get_order_overdue_stages(zam, now=TERAZ) == []
    zalegle = get_order_overdue_stages(zam, now=nowy + timedelta(days=2))
    assert [(z['stage'], z['amount']) for z in zalegle] == [('shipping_kr', D('20.65'))]
    # cła jeszcze nie płaciła — obowiązuje najwcześniejszy termin, jak dotąd
    assert zam.get_customs_vat_deadline() == stary


def test_lista_zaleglosci_z_preloadem_widzi_doplate(db, zam, make_product):
    from modules.orders.payment_overdue_service import get_overdue_orders_summary
    from utils.timeutil import utcnow
    partia(db, zam, make_product(), 1, e2=utcnow() - timedelta(days=2))
    wynik = get_overdue_orders_summary()
    assert [(w['order'].id, w['primary_stage']['amount']) for w in wynik] == [(zam.id, D('20.65'))]


def test_przypomnienie_o_doplacie_wyjdzie_mimo_starego(db, zam, make_product):
    from modules.offers.reminder_models import PaymentReminderConfig, PaymentReminderLog
    from modules.products.routes import _distribute_customs_vat_to_client_orders
    regula = PaymentReminderConfig(reminder_type='before_deadline', hours=24)
    db.session.add(regula)
    db.session.flush()
    a, b = make_product(), make_product()
    pozycja(db, zam, a, '49.00')
    pozycja(db, zam, b, '52.00')
    partia(db, zam, a, 1, stawka=D('26'))
    zam.customs_vat_sale_cost = D('12.74')
    for etap in ('customs_vat', 'shipping_kr'):
        db.session.add(PaymentReminderLog(order_id=zam.id, config_id=regula.id, stage=etap))
    db.session.commit()
    wplata(db, zam, CLO, '12.74')
    _distribute_customs_vat_to_client_orders({b.id: D('26')})
    db.session.commit()
    assert [l.stage for l in PaymentReminderLog.query.all()] == ['shipping_kr']


def test_mail_o_koszcie_podaje_kwote_doplaty(db, zam, monkeypatch):
    from modules.products import routes
    wyslane = []
    monkeypatch.setattr('utils.email_manager.EmailManager.notify_costs_added_bulk',
                        lambda oc, typ: wyslane.extend((o.id, k, typ) for o, k in oc))
    monkeypatch.setattr('utils.push_manager.PushManager.notify_cost_added', lambda *a: None)
    routes._notify_distributed_costs({zam.id: {'old': 20.4, 'new': 41.05}}, 'proxy_shipping')
    assert wyslane == [(zam.id, 20.65, 'proxy_shipping')]


# ---------------------------------------------------------------- przepisanie zamówienia

def test_przepisanie_przenosi_wplate_z_dwoch_potwierdzen(db, zam, make_user, make_order):
    from modules.orders.transfer import _przenies_wplaty
    wplata(db, zam, KR, '20.65')
    zam.paid_amount = D('142.05')
    nowe = make_order(make_user(), payment_stages=4, paid_amount=D('0'))
    _przenies_wplaty(zam, nowe, {KR: D('30.00')})
    db.session.commit()
    assert nowe.stage_2_paid == D('30.00') and nowe.paid_amount == D('30.00')
    assert zam.stage_2_paid == D('11.05') and zam.paid_amount == D('112.05')
