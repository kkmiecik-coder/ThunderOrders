"""Pupil przypomina o płatności (spec 2026-12-23-pupil-przypomina-o-platnosci-design.md).

Termin etapu za ≤ 3 dni albo już minął → pupil mówi; opłacone / czekające na sprawdzenie / bez terminu — milczy.
"""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

# Wtorek 15.12.2026, 12:00 czasu polskiego
TERAZ = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)


@pytest.fixture
def strona(db, make_user):
    from modules.offers.models import OfferPage

    def _make(deadline):
        autor = make_user(role='admin')
        s = OfferPage(name='Drop', token=OfferPage.generate_token(), status='ended', created_by=autor.id,
                      is_fully_closed=True, payment_deadline=deadline)
        db.session.add(s)
        db.session.commit()
        return s
    return _make


@pytest.fixture
def zamowienie(db, make_order, strona):
    def _make(user, deadline, kwota=42, **kw):
        s = strona(deadline)
        return make_order(user, status='oczekujace', total_amount=kwota, order_type='exclusive',
                          offer_page_id=s.id, payment_stages=4, **kw)
    return _make


def _nudge(user, now=TERAZ):
    from modules.pets.payment_nudge import najpilniejsza_platnosc
    return najpilniejsza_platnosc(user, now=now)


def test_brak_zamowien_brak_przypomnienia(db, make_user):
    assert _nudge(make_user()) is None


def test_termin_za_dwa_dni(db, make_user, zamowienie):
    u = make_user()
    o = zamowienie(u, TERAZ + timedelta(days=2))
    n = _nudge(u)
    assert n['order_number'] == o.order_number
    assert n['stage'] == 'product'
    assert n['overdue'] is False
    assert n['text'] == f'Hej! Zostały 2 dni na wpłatę za {o.order_number} (produkt).'
    assert n['others'] == 0


def test_termin_za_cztery_dni_jeszcze_cisza(db, make_user, zamowienie):
    u = make_user()
    zamowienie(u, TERAZ + timedelta(days=4))
    assert _nudge(u) is None


def test_jutro_i_dzis(db, make_user, zamowienie):
    u = make_user()
    o = zamowienie(u, datetime(2026, 12, 16, 22, 59, tzinfo=timezone.utc))   # 16.12 23:59 PL
    assert _nudge(u)['text'] == f'Jutro mija termin wpłaty za {o.order_number} (produkt)!'
    u2 = make_user()
    o2 = zamowienie(u2, datetime(2026, 12, 15, 22, 59, tzinfo=timezone.utc))  # dziś 23:59 PL
    assert _nudge(u2)['text'] == f'Dziś mija termin wpłaty za {o2.order_number} (produkt)!'


def test_po_terminie(db, make_user, zamowienie):
    u = make_user()
    o = zamowienie(u, TERAZ - timedelta(days=3))
    n = _nudge(u)
    assert n['overdue'] is True
    assert n['text'] == (f'Ojej, termin wpłaty za {o.order_number} (produkt) minął 3 dni temu. '
                         'Zapłacisz, żebym się nie martwił?')
    u2 = make_user()
    o2 = zamowienie(u2, TERAZ - timedelta(days=1))
    assert 'minął wczoraj' in _nudge(u2)['text']
    u3 = make_user()
    zamowienie(u3, TERAZ - timedelta(hours=2))
    assert 'minął dziś' in _nudge(u3)['text']


@pytest.mark.parametrize('status', ['pending', 'approved'])
def test_wplata_wgrana_lub_zatwierdzona_milczy(db, make_user, zamowienie, status):
    from modules.orders.models import PaymentConfirmation
    u = make_user()
    o = zamowienie(u, TERAZ + timedelta(days=1))
    db.session.add(PaymentConfirmation(order_id=o.id, payment_stage='product', amount=Decimal('42'),
                                       status=status, proof_file='x.jpg'))
    db.session.commit()
    assert _nudge(u) is None


def test_odrzucona_wplata_przypomina(db, make_user, zamowienie):
    from modules.orders.models import PaymentConfirmation
    u = make_user()
    o = zamowienie(u, TERAZ + timedelta(days=1))
    db.session.add(PaymentConfirmation(order_id=o.id, payment_stage='product', amount=Decimal('42'),
                                       status='rejected', proof_file='x.jpg'))
    db.session.commit()
    assert _nudge(u)['order_number'] == o.order_number


@pytest.mark.parametrize('status', ['anulowane'])
def test_zamowienie_zamkniete_milczy(db, make_user, zamowienie, status):
    u = make_user()
    o = zamowienie(u, TERAZ + timedelta(days=1))
    o.status = status
    db.session.commit()
    assert _nudge(u) is None


def test_bez_terminu_milczy(db, make_user, zamowienie):
    u = make_user()
    zamowienie(u, None)
    assert _nudge(u) is None


def test_cudze_zamowienie_nie_przypomina(db, make_user, zamowienie):
    u, inna = make_user(), make_user()
    zamowienie(inna, TERAZ + timedelta(days=1))
    assert _nudge(u) is None


def test_najpierw_przeterminowane_potem_najblizsze_i_licznik(db, make_user, zamowienie):
    u = make_user()
    zamowienie(u, TERAZ + timedelta(days=2))
    stare = zamowienie(u, TERAZ - timedelta(days=5))
    zamowienie(u, TERAZ + timedelta(days=1))
    n = _nudge(u)
    assert n['order_number'] == stare.order_number
    assert n['others'] == 2
    assert n['text'].endswith('…i jeszcze 2 inne płatności.')


def test_jedna_inna_platnosc(db, make_user, zamowienie):
    u = make_user()
    zamowienie(u, TERAZ + timedelta(days=2))
    zamowienie(u, TERAZ + timedelta(days=1))
    assert _nudge(u)['text'].endswith('…i jeszcze 1 inna płatność.')


def test_wysylka_kr_z_partii(db, make_user, make_order, make_product):
    """Etap wysyłki z Korei: termin z partii do Polski, kwota proxy_shipping_cost."""
    from modules.products.models import PolandOrder, PolandOrderItem, PolandOrderItemOrder
    u = make_user()
    o = make_order(u, status='w_drodze_polska', total_amount=42, order_type='pre_order', payment_stages=4,
                   proxy_shipping_cost=Decimal('12.50'))
    from modules.orders.models import PaymentConfirmation
    db.session.add(PaymentConfirmation(order_id=o.id, payment_stage='product', amount=Decimal('42'),
                                       status='approved', proof_file='x.jpg'))
    from modules.products.models import ProxyOrder, ProxyOrderItem
    p = make_product()
    proxy = ProxyOrder(order_number='PRX/T1', order_type='proxy')
    db.session.add(proxy)
    db.session.flush()
    ppoz = ProxyOrderItem(proxy_order_id=proxy.id, product_id=p.id, quantity=1,
                          unit_price=Decimal('10'), total_price=Decimal('10'))
    db.session.add(ppoz)
    db.session.flush()
    po = PolandOrder(order_number='PRX/PL/T1', proxy_order_id=proxy.id, status='zamowione',
                     payment_deadline=TERAZ + timedelta(days=1))
    db.session.add(po)
    db.session.flush()
    poz = PolandOrderItem(poland_order_id=po.id, proxy_order_item_id=ppoz.id, product_id=p.id, quantity=1)
    db.session.add(poz)
    db.session.flush()
    db.session.add(PolandOrderItemOrder(poland_order_item_id=poz.id, order_id=o.id, quantity=1))
    db.session.commit()
    n = _nudge(u)
    assert n['stage'] == 'shipping_kr'
    assert n['text'] == f'Jutro mija termin wpłaty za {o.order_number} (wysyłka z Korei)!'


def _wlacz_pupile(db):
    from modules.auth.models import Settings
    from modules.pets.config import reset_feature_cache
    Settings.set_value('pets_enabled', 'true', type='boolean')
    Settings.set_value('pets_rollout_pct', 100, type='integer')
    db.session.commit()
    reset_feature_cache()


def test_api_zwraca_przypomnienie(db, client, login, make_user, zamowienie, monkeypatch):
    import modules.pets.payment_nudge as pn
    u = make_user(profile_completed=True)
    o = zamowienie(u, TERAZ + timedelta(days=2))
    _wlacz_pupile(db)
    login(u)
    monkeypatch.setattr(pn, 'utcnow', lambda: TERAZ)
    odp = client.get('/client/pupile/api/przypomnienie-platnosci')
    assert odp.status_code == 200
    dane = odp.get_json()
    assert dane['ok'] is True
    assert dane['nudge']['order_number'] == o.order_number
    assert dane['nudge']['url'].endswith('/client/payment-confirmations')


def test_api_bez_platnosci(db, client, login, make_user):
    u = make_user(profile_completed=True)
    _wlacz_pupile(db)
    login(u)
    assert client.get('/client/pupile/api/przypomnienie-platnosci').get_json() == {'ok': True, 'nudge': None}


def test_include_towarzysza_laduje_skrypt():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / 'templates' / 'components' / 'pet_companion.html').read_text()
    assert 'js/components/pet-pay-nudge.js' in html
