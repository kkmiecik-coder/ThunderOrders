"""E4: zmiana terminu płatności w zleceniu wysyłki woła wspólną reakcję."""
from datetime import datetime, timezone

import pytest

STARY = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def wolania(monkeypatch):
    zebrane = []
    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu',
                        lambda etap, ids, termin: zebrane.append((etap, sorted(ids), termin)) or 1)
    return zebrane


def _zlecenie(db, make_user, make_order, deadline):
    from modules.orders.models import (OrderStatus, ShippingRequest, ShippingRequestOrder,
                                       ShippingRequestStatus)
    if not OrderStatus.query.filter_by(slug='spakowane').first():
        db.session.add(OrderStatus(slug='spakowane', name='Spakowane', is_active=True))
        db.session.commit()
    if not ShippingRequestStatus.query.filter_by(slug='czeka_na_oplacenie').first():
        db.session.add(ShippingRequestStatus(slug='czeka_na_oplacenie', name='Czeka',
                                             sort_order=1, is_active=True))
    user = make_user()
    sr = ShippingRequest(request_number=ShippingRequest.generate_request_number(),
                         user_id=user.id, status='czeka_na_oplacenie',
                         payment_deadline=deadline)
    db.session.add(sr)
    db.session.flush()
    ids = []
    for _ in range(2):
        o = make_order(user=user, status='spakowane')
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=o.id))
        ids.append(o.id)
    db.session.commit()
    return sr, sorted(ids)


def _put(client, db, make_user, login, sr, wartosc):
    login(make_user(role='admin', email='adm-e4@example.com', profile_completed=True))
    return client.put(f'/admin/orders/shipping-requests/{sr.id}',
                      json={'payment_deadline': wartosc})


def test_none_na_wartosc_bez_wolania(client, db, make_user, make_order, login, wolania):
    sr, _ = _zlecenie(db, make_user, make_order, None)
    r = _put(client, db, make_user, login, sr, '2026-12-20T23:59')
    assert r.status_code == 200, r.get_json()
    assert wolania == []


def test_ten_sam_termin_bez_wolania(client, db, make_user, make_order, login, wolania):
    from utils.timeutil import format_pl_input
    sr, _ = _zlecenie(db, make_user, make_order, STARY)
    same = format_pl_input(sr.payment_deadline)
    r = _put(client, db, make_user, login, sr, same)
    assert r.status_code == 200, r.get_json()
    assert wolania == []


def test_pusty_termin_bez_wolania(client, db, make_user, make_order, login, wolania):
    sr, _ = _zlecenie(db, make_user, make_order, STARY)
    r = _put(client, db, make_user, login, sr, '')
    assert r.status_code == 200, r.get_json()
    assert wolania == []


def test_zmiana_istniejacego_terminu_woła_raz(client, db, make_user, make_order, login, wolania):
    sr, ids = _zlecenie(db, make_user, make_order, STARY)
    r = _put(client, db, make_user, login, sr, '2026-12-30T23:59')
    assert r.status_code == 200, r.get_json()
    assert len(wolania) == 1
    etap, order_ids, termin = wolania[0]
    assert etap == 'domestic_shipping'
    assert order_ids == ids
    assert termin.tzinfo is not None
    assert (termin.year, termin.month, termin.day) == (2026, 12, 30)


def test_blad_powiadomienia_nie_psuje_zapisu(client, db, make_user, make_order, login, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('smtp')
    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', boom)
    sr, _ = _zlecenie(db, make_user, make_order, STARY)
    r = _put(client, db, make_user, login, sr, '2026-12-30T23:59')
    assert r.status_code == 200, r.get_json()


def test_zmiana_na_termin_z_przeszlosci_bez_wolania(client, db, make_user, make_order, login, wolania):
    """Termin w przeszłości to korekta zapisu, nie nowy termin do zapłaty — bez maila."""
    sr, _ = _zlecenie(db, make_user, make_order, STARY)
    r = _put(client, db, make_user, login, sr, '2020-01-15T23:59')
    assert r.status_code == 200, r.get_json()
    assert wolania == []


def test_blad_powiadomienia_wycofuje_sesje(client, db, make_user, make_order, login, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('smtp')
    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', boom)
    sr, _ = _zlecenie(db, make_user, make_order, STARY)
    rollbacki = []
    oryginal = db.session.rollback
    monkeypatch.setattr(db.session, 'rollback', lambda: (rollbacki.append(1), oryginal())[1])
    r = _put(client, db, make_user, login, sr, '2026-12-30T23:59')
    assert r.status_code == 200, r.get_json()
    assert rollbacki, 'po błędzie powiadomienia sesja musi być wycofana'
