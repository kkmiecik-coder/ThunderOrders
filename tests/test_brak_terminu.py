"""Strażnik „kwota bez terminu”: etap z kwotą, bez terminu i bez opłaty."""
from decimal import Decimal

from flask import render_template


def _potwierdz(db, order, stage, status):
    from modules.orders.models import PaymentConfirmation
    db.session.add(PaymentConfirmation(order_id=order.id, payment_stage=stage,
                                       status=status, amount=Decimal('10.00')))
    db.session.commit()


def _zamowienie_4_etapowe(make_user, make_order, **kw):
    return make_order(make_user(), payment_stages=4, proxy_shipping_cost=Decimal('10.00'), **kw)


def test_e2_z_kwota_bez_przypiecia_to_blad(db, make_user, make_order):
    from modules.orders.payment_overdue_service import get_orders_missing_deadline
    _zamowienie_4_etapowe(make_user, make_order)

    wynik = get_orders_missing_deadline()

    assert [b['stage'] for b in wynik['bledy']] == ['shipping_kr']
    assert wynik['bledy'][0]['zrodlo'] == 'brak przypięcia do partii'
    assert wynik['bledy'][0]['amount'] == Decimal('10.00')
    assert wynik['preordery_otwarte'] == []


def test_oplacony_i_pending_nie_licza_sie(db, make_user, make_order):
    from modules.orders.payment_overdue_service import get_orders_missing_deadline
    for status in ('approved', 'pending'):
        o = _zamowienie_4_etapowe(make_user, make_order)
        _potwierdz(db, o, 'korean_shipping', status)
    assert get_orders_missing_deadline()['bledy'] == []


def test_otwarty_preorder_bez_terminu_informacyjnie(db, make_user, make_order):
    from modules.offers.models import OfferPage
    from modules.orders.payment_overdue_service import get_orders_missing_deadline
    autor = make_user(role='admin')
    strona = OfferPage(name='Otwarty drop', token=OfferPage.generate_token(),
                       created_by=autor.id, is_fully_closed=False, payment_deadline=None)
    db.session.add(strona)
    db.session.commit()
    make_order(make_user(), order_type='pre_order', offer_page_id=strona.id,
               total_amount=Decimal('50.00'))

    wynik = get_orders_missing_deadline()

    assert wynik['bledy'] == []
    assert [p['stage'] for p in wynik['preordery_otwarte']] == ['product']
    assert wynik['preordery_otwarte'][0]['zrodlo'] == 'Otwarty drop'


def test_zamkniete_zamowienie_pomijane(db, make_user, make_order):
    from modules.orders.payment_overdue_service import get_orders_missing_deadline
    _zamowienie_4_etapowe(make_user, make_order, status='anulowane')
    wynik = get_orders_missing_deadline()
    assert wynik['bledy'] == [] and wynik['preordery_otwarte'] == []


def test_dashboard_pokazuje_kafelek(app, db, make_user, client, login, monkeypatch):
    import modules.orders.payment_overdue_service as svc
    admin = make_user(role='admin', profile_completed=True)
    login(admin)

    monkeypatch.setattr(svc, 'get_orders_missing_deadline',
                        lambda orders=None: {'bledy': [{}, {}, {}], 'preordery_otwarte': []})
    html3 = client.get('/admin/dashboard').get_data(as_text=True)
    monkeypatch.setattr(svc, 'get_orders_missing_deadline',
                        lambda orders=None: {'bledy': [], 'preordery_otwarte': []})
    html0 = client.get('/admin/dashboard').get_data(as_text=True)

    assert '3 zamówień ma kwotę bez terminu płatności' in html3
    assert '/admin/payments/missing-deadline' in html3
    assert 'bez terminu płatności' not in html0
    assert '/admin/payments/missing-deadline' not in html0


def test_lista_renderuje_sie(app, db, make_user, make_order, client, login):
    login(make_user(role='admin', profile_completed=True))
    _zamowienie_4_etapowe(make_user, make_order)
    resp = client.get('/admin/payments/missing-deadline')
    assert resp.status_code == 200
    assert 'brak przypięcia do partii' in resp.get_data(as_text=True)


def test_dashboard_wczytuje_zamowienia_raz(app, db, make_user, client, login, monkeypatch):
    import modules.orders.payment_overdue_service as svc
    login(make_user(role='admin', profile_completed=True))
    oryginal = svc._load_active_orders_preloaded
    licznik = {'n': 0}

    def liczone():
        licznik['n'] += 1
        return oryginal()

    monkeypatch.setattr(svc, '_load_active_orders_preloaded', liczone)
    assert client.get('/admin/dashboard').status_code == 200
    assert licznik['n'] == 1


def test_e1_zamknietej_strony_bez_terminu_to_blad(db, make_user, make_order):
    from modules.offers.models import OfferPage
    from modules.orders.payment_overdue_service import get_orders_missing_deadline
    autor = make_user(role='admin')
    strona = OfferPage(name='Zamknięty drop', token=OfferPage.generate_token(),
                       created_by=autor.id, is_fully_closed=True, payment_deadline=None)
    db.session.add(strona)
    db.session.commit()
    for typ in ('exclusive', 'pre_order'):
        make_order(make_user(), order_type=typ, offer_page_id=strona.id,
                   total_amount=Decimal('50.00'))

    wynik = get_orders_missing_deadline()

    assert [b['stage'] for b in wynik['bledy']] == ['product', 'product']
    assert wynik['preordery_otwarte'] == []
