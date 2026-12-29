"""Przepisanie CAŁEGO zamówienia: czy wpłata idzie z nim, czy nowa klientka płaci sama.

Zgłoszenie 29.12.2026 (EX/4012): opłacone zamówienie przepisane w całości, a potem
ręcznie wyzerowane „zapłacono” — dashboard nowej klientki pokazywał 42 zł do zapłaty,
strona płatności uważała etap za opłacony i nie dało się zapłacić.
"""
from decimal import Decimal

import pytest

from tests.przepisanie_helpers import zamowienie_klientki


@pytest.fixture(autouse=True)
def _strona(db, strona_sprzedazy):
    """Zamówienia powstają z offer_page_id=1 (FK); zamknięta strona = można płacić."""
    strona_sprzedazy.is_fully_closed = True
    db.session.commit()


@pytest.fixture
def osoby(make_user):
    return (make_user(role='admin', email='admin@example.com'),
            make_user(email='ania@example.com', first_name='Ania', last_name='Nowak'),
            make_user(email='basia@example.com', first_name='Basia', last_name='Kowal'))


def _wplata(db, order, etap, kwota, status='approved', plik='zbiorczy.png'):
    from modules.orders.models import PaymentConfirmation
    conf = PaymentConfirmation(order_id=order.id, payment_stage=etap, amount=Decimal(str(kwota)),
                               status=status, proof_file=plik)
    db.session.add(conf)
    db.session.commit()
    return conf


@pytest.fixture
def oplacone(db, make_product, make_order, osoby):
    _, ania, _ = osoby
    p = make_product()
    a = zamowienie_klientki(db, None, make_order, [(p.id, 1, 42)], user=ania,
                            paid_amount=42, status='oczekujace')
    return a, _wplata(db, a, 'product', 42)


def test_domyslnie_wplata_idzie_z_zamowieniem(db, osoby, oplacone):
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, _, basia = osoby
    a, conf = oplacone

    wynik = przepisz_cale_zamowienie(a, basia, admin)
    db.session.commit()

    assert wynik.wplata_poszla is True
    assert conf.status == 'approved' and a.paid_amount == Decimal('42')
    assert a.remaining_to_pay == Decimal('0.00')


def test_nowa_placi_sama_kwota_i_etap_sa_zgodne(db, osoby, oplacone):
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, _, basia = osoby
    a, conf = oplacone

    wynik = przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.commit()

    assert wynik.wplata_poszla is False
    # dashboard (paid_amount) i strona płatności (potwierdzenia) mówią to samo
    assert a.remaining_to_pay == Decimal('42.00')
    assert a.product_payment_status == 'rejected'
    assert a.can_upload_product_payment is True
    # wiersz i dowód zostają w historii, kwota bez zmian, dowód ukryty przed Basią
    assert conf.amount == Decimal('42') and conf.proof_file == 'zbiorczy.png'
    assert conf.proof_hidden_for_client is True
    assert 'Ania' not in conf.rejection_reason and 'ania@' not in conf.rejection_reason


def test_nowa_placi_sama_dotyczy_wszystkich_etapow(db, osoby, oplacone):
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, _, basia = osoby
    a, _ = oplacone
    a.payment_stages = 4
    a.proxy_shipping_cost, a.customs_vat_sale_cost = Decimal('5'), Decimal('8')
    a.paid_amount = Decimal('55')
    _wplata(db, a, 'korean_shipping', 5)
    _wplata(db, a, 'customs_vat', 8, plik=None)

    przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.commit()

    assert a.paid_amount == Decimal('0')
    assert a.remaining_to_pay == Decimal('55.00')
    assert a.can_upload_stage_2 is True and a.can_upload_stage_3 is True


def test_nie_rusza_innych_zamowien_z_tego_samego_przelewu(db, make_product, make_order,
                                                          osoby, oplacone):
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, ania, basia = osoby
    a, _ = oplacone
    p = make_product()
    drugie = zamowienie_klientki(db, None, make_order, [(p.id, 1, 30)], user=ania, paid_amount=30)
    conf_drugiego = _wplata(db, drugie, 'product', 30)

    przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.commit()

    assert conf_drugiego.status == 'approved'
    assert conf_drugiego.proof_hidden_for_client is False
    assert drugie.paid_amount == Decimal('30')


def test_komentarz_zapisuje_kwote_do_rozliczenia(db, osoby, oplacone):
    from modules.orders.models import OrderComment
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, _, basia = osoby
    a, _ = oplacone

    przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.commit()

    tresc = OrderComment.query.filter_by(order_id=a.id).one().comment
    assert '42.00 zł' in tresc and 'Płatność za produkt' in tresc


def test_oczekujaca_wplata_blokuje(db, make_product, make_order, osoby):
    from modules.orders.transfer import TransferError, przepisz_cale_zamowienie
    admin, ania, basia = osoby
    p = make_product()
    a = zamowienie_klientki(db, None, make_order, [(p.id, 1, 42)], user=ania)
    _wplata(db, a, 'product', 42, status='pending')

    with pytest.raises(TransferError, match='czeka na sprawdzenie'):
        przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.rollback()
    assert a.user_id == ania.id


def test_nowa_klientka_moze_wgrac_wlasny_dowod(db, app, osoby, oplacone, monkeypatch):
    from modules.client import payment_confirmation_service as serwis
    from modules.orders.transfer import przepisz_cale_zamowienie
    admin, _, basia = osoby
    a, conf = oplacone
    przepisz_cale_zamowienie(a, basia, admin, wplata_za_karta=False)
    db.session.commit()
    monkeypatch.setattr(serwis, '_submit_ocr', lambda *x: None)
    monkeypatch.setattr(serwis, '_notify_admins', lambda *x: None)
    etapy = [{'order_id': a.id, 'stages': ['product']}]

    assert a in serwis.get_confirmation_orders(basia.id)['payable']
    assert serwis.validate_bulk_upload(basia.id, etapy) == (True, None)
    with app.test_request_context():
        serwis.record_bulk_payment_proofs(basia, etapy, 'basia.png', None)

    assert conf.status == 'pending' and conf.proof_file == 'basia.png'
    assert conf.amount == Decimal('42') and conf.proof_hidden_for_client is False


@pytest.mark.parametrize('follows, zostaje', [(True, Decimal('0')), (False, Decimal('42'))])
def test_trasa_przekazuje_wybor(client, db, login, osoby, oplacone, follows, zostaje):
    from modules.orders.models import Order
    admin, _, basia = osoby
    a, _ = oplacone
    login(admin)

    r = client.post(f'/admin/orders/{a.id}/transfer', json={
        'client_id': basia.id, 'mode': 'whole', 'payment_follows': follows, 'notify': False})

    assert r.status_code == 200, r.get_json()
    assert db.session.get(Order, a.id).remaining_to_pay == zostaje


def test_okno_podaje_wplacona_kwote(client, login, osoby, oplacone):
    admin, _, _ = osoby
    a, _ = oplacone
    login(admin)
    html = client.get(f'/admin/orders/{a.id}').get_data(as_text=True)
    assert 'data-paid="42.00"' in html
