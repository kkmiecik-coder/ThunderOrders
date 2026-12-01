"""Termin płatności na otwartej stronie sprzedaży (POST /admin/offers/<id>/payment-deadline)."""
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def wywolania(monkeypatch):
    zebrane = []

    def _fake(etap, order_ids, nowy_termin):
        zebrane.append((etap, sorted(order_ids), nowy_termin))
        return 1

    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', _fake)
    return zebrane


@pytest.fixture
def strona(db, make_user):
    from modules.offers.models import OfferPage
    page = OfferPage(name='Drop', token='tok-termin-1', page_type='preorder', status='active',
                     created_by=make_user(role='admin', profile_completed=True).id)
    db.session.add(page)
    db.session.commit()
    return page


def _post(client, page, body):
    return client.post(f'/admin/offers/{page.id}/payment-deadline', json=body)


def _za(dni):
    return (datetime.now() + timedelta(days=dni)).strftime('%Y-%m-%dT%H:%M')


def test_ustawienie_terminu_wola_maile_dla_nieoplaconych(app, db, client, login, make_user, make_order,
                                                         strona, wywolania):
    o1 = make_order(make_user(email='a@x.pl'), status='oczekujace', offer_page_id=strona.id)
    o2 = make_order(make_user(email='b@x.pl'), status='dostarczone', offer_page_id=strona.id)
    o3 = make_order(make_user(email='c@x.pl'), status='anulowane', offer_page_id=strona.id)
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))

    r = _post(client, strona, {'payment_deadline': _za(5)})
    assert r.status_code == 200
    assert r.get_json() == {'success': True, 'mails': 1}
    assert len(wywolania) == 1
    etap, ids, termin = wywolania[0]
    assert etap == 'product' and ids == sorted([o1.id, o2.id])
    assert termin.tzinfo is not None
    db.session.refresh(strona)
    assert strona.payment_deadline == termin


def test_wyczyszczenie_bez_maila(app, db, client, login, make_user, strona, wywolania):
    strona.payment_deadline = datetime.now(timezone.utc) + timedelta(days=3)
    db.session.commit()
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))

    r = _post(client, strona, {'payment_deadline': None})
    assert r.status_code == 200
    assert r.get_json() == {'success': True, 'mails': 0}
    db.session.refresh(strona)
    assert strona.payment_deadline is None
    assert wywolania == []


def test_przeszlosc_odmowa(app, db, client, login, make_user, strona, wywolania):
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    r = _post(client, strona, {'payment_deadline': _za(-1)})
    assert r.status_code == 400
    assert 'przyszłości' in r.get_json()['error']
    db.session.refresh(strona)
    assert strona.payment_deadline is None
    assert wywolania == []


def test_ten_sam_termin_bez_maila(app, db, client, login, make_user, strona, wywolania):
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    t = _za(4)
    assert _post(client, strona, {'payment_deadline': t}).status_code == 200
    assert len(wywolania) == 1
    r = _post(client, strona, {'payment_deadline': t})
    assert r.status_code == 200 and r.get_json()['mails'] == 0
    assert len(wywolania) == 1


def test_blad_maila_nie_psuje_zapisu(app, db, client, login, make_user, strona, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError('smtp')
    monkeypatch.setattr('utils.payment_deadlines.po_zmianie_terminu', _boom)
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    r = _post(client, strona, {'payment_deadline': _za(5)})
    assert r.status_code == 200 and r.get_json()['mails'] == 0
    db.session.refresh(strona)
    assert strona.payment_deadline is not None


def test_nie_admin_odmowa(app, db, client, login, make_user, strona, wywolania):
    login(make_user(role='client', email='k@x.pl'))
    r = _post(client, strona, {'payment_deadline': _za(5)})
    assert r.status_code in (302, 401, 403)
    assert wywolania == []


def test_zamkniecie_strony_nie_wysyla_maila_o_zmianie(app, db, client, login, make_user, strona, wywolania):
    strona.status = 'ended'
    db.session.commit()
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    r = client.post(f'/admin/offers/{strona.id}/close-complete', json={'payment_deadline': _za(5)})
    assert r.status_code == 200
    assert wywolania == []


def test_okno_zamkniecia_wypelnione(app, db, client, login, make_user, strona):
    strona.payment_deadline = datetime(2030, 1, 15, 11, 30, tzinfo=timezone.utc)  # 12:30 w Polsce
    strona.status = 'ended'
    strona.ends_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.session.commit()
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))

    # lista stron: przycisk "Zamknij całkowicie" niesie termin w czasie polskim
    html = client.get('/admin/offers').get_data(as_text=True)
    assert 'data-payment-deadline="2030-01-15T12:30"' in html

    # edytor: pole terminu, poza polami autozapisu
    html = client.get(f'/admin/offers/{strona.id}/edit').get_data(as_text=True)
    assert 'id="paymentDeadline"' in html
    assert 'value="2030-01-15T12:30"' in html


@pytest.fixture
def strona_exclusive(db, make_user):
    from modules.offers.models import OfferPage
    page = OfferPage(name='Excl', token='tok-termin-excl', page_type='exclusive', status='active',
                     created_by=make_user(role='admin', profile_completed=True).id)
    db.session.add(page)
    db.session.commit()
    return page


def test_exclusive_odmowa_400(app, db, client, login, make_user, make_order, strona_exclusive, wywolania):
    make_order(make_user(email='e@x.pl'), status='oczekujace', offer_page_id=strona_exclusive.id)
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))

    r = _post(client, strona_exclusive, {'payment_deadline': _za(5)})
    assert r.status_code == 400
    assert r.get_json()['error'] == ('Termin płatności dla strony exclusive ustawiasz '
                                     'przy zamykaniu strony.')
    db.session.refresh(strona_exclusive)
    assert strona_exclusive.payment_deadline is None
    assert wywolania == []


def test_edytor_exclusive_bez_pola_terminu(app, db, client, login, make_user, strona_exclusive):
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    html = client.get(f'/admin/offers/{strona_exclusive.id}/edit').get_data(as_text=True)
    assert 'id="paymentDeadline"' not in html
    assert 'id="btnSavePaymentDeadline"' not in html


def test_edytor_preorder_z_polem_terminu(app, db, client, login, make_user, strona):
    login(make_user(role='admin', email='adm@x.pl', profile_completed=True))
    html = client.get(f'/admin/offers/{strona.id}/edit').get_data(as_text=True)
    assert 'id="paymentDeadline"' in html
    assert 'id="btnSavePaymentDeadline"' in html
