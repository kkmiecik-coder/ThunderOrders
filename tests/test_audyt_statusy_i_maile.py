"""Poprawki z audytu 30.12.2026: ankiety, zamykanie strony, pakowanie i dostawa,
kaskada statusów paczek, wysyłka maili w jednym połączeniu, usuwanie konta."""
import smtplib
from datetime import timedelta
from decimal import Decimal

import pytest
from flask_mail import Message

from utils.timeutil import utcnow


# ---------- pomocnicze ----------

def _strona(db, make_user, **kwargs):
    from modules.offers.models import OfferPage
    kwargs.setdefault('status', 'ended')
    strona = OfferPage(name='Drop', token=OfferPage.generate_token(),
                       created_by=make_user(role='admin').id, **kwargs)
    db.session.add(strona)
    db.session.commit()
    return strona


def _pozycja(db, order, produkt, qty=1, **kwargs):
    from modules.orders.models import OrderItem
    item = OrderItem(order_id=order.id, product_id=produkt.id, quantity=qty,
                     price=Decimal('50.00'), total=Decimal('50.00') * qty, **kwargs)
    db.session.add(item)
    db.session.commit()
    return item


@pytest.fixture
def powiadomienia(monkeypatch):
    """Zapisuje, komu poszła informacja o zmianie statusu, zamiast ją wysyłać."""
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    wyslane = []
    monkeypatch.setattr(EmailManager, 'notify_status_change',
                        staticmethod(lambda order, *a, **k: wyslane.append(order.id)))
    monkeypatch.setattr(PushManager, 'notify_status_change',
                        staticmethod(lambda *a, **k: None))
    return wyslane


# ============================================================
# 1. Zapis ankiety
# ============================================================

def test_zapis_ankiety_zostawia_pytania_i_odpowiedzi(db, client, login, make_user):
    """Przeglądarka oddaje id pytania jako tekst (data-question-id)."""
    from modules.feedback.models import (
        FeedbackAnswer, FeedbackQuestion, FeedbackResponse, FeedbackSurvey)
    admin = make_user(role='admin', profile_completed=True)
    ankieta = FeedbackSurvey(name='Ankieta', token='ankieta-1', created_by=admin.id)
    db.session.add(ankieta)
    db.session.flush()
    zostaje = FeedbackQuestion(survey_id=ankieta.id, question_type='text',
                               content='Stare', sort_order=0)
    znika = FeedbackQuestion(survey_id=ankieta.id, question_type='text',
                             content='Do usunięcia', sort_order=1)
    odpowiedz = FeedbackResponse(survey_id=ankieta.id)
    db.session.add_all([zostaje, znika, odpowiedz])
    db.session.flush()
    db.session.add(FeedbackAnswer(response_id=odpowiedz.id, question_id=zostaje.id,
                                  answer_text='Super'))
    db.session.commit()
    id_zostaje, id_ankiety = zostaje.id, ankieta.id
    login(admin)

    odp = client.post(f'/admin/feedback/{id_ankiety}/save', json={
        'name': 'Ankieta',
        'questions': [
            {'id': str(id_zostaje), 'type': 'text', 'content': 'Nowa treść'},
            {'id': None, 'type': 'text', 'content': 'Dodane'},
        ],
    })

    assert odp.get_json()['success'] is True
    db.session.expire_all()
    pytania = (FeedbackQuestion.query.filter_by(survey_id=id_ankiety)
               .order_by(FeedbackQuestion.sort_order).all())
    assert [p.content for p in pytania] == ['Nowa treść', 'Dodane']
    assert pytania[0].id == id_zostaje
    assert [a.answer_text for a in FeedbackAnswer.query.all()] == ['Super']


# ============================================================
# 2. Zamykanie strony
# ============================================================

@pytest.mark.parametrize('status', ['anulowane', 'do_zwrotu', 'zwrocone', 'czesciowo_zwrocone'])
def test_zamkniecie_strony_nie_rusza_zakonczonych_zamowien(
        app, db, make_user, make_order, make_product, powiadomienia, monkeypatch, status):
    from utils import offer_closure
    import utils.email_sender as es
    strona = _strona(db, make_user)
    zakonczone = make_order(make_user(), status=status, offer_page_id=strona.id,
                            total_amount=Decimal('77.00'))
    _pozycja(db, zakonczone, make_product())
    zywe = make_order(make_user(), offer_page_id=strona.id)
    _pozycja(db, zywe, make_product())
    adresaci = []
    monkeypatch.setattr(es, 'send_email_batch',
                        lambda msgs: adresaci.extend(m.recipients[0] for m in msgs))

    with app.test_request_context():
        offer_closure.close_offer_page(strona.id, strona.created_by, send_emails=True)

    db.session.expire_all()
    assert zakonczone.status == status
    assert zakonczone.total_amount == Decimal('77.00')
    assert powiadomienia == [zywe.id]
    assert adresaci == [zywe.user.email]
    assert zywe.status == 'oczekujace'


def test_zamkniecie_strony_nie_daje_setu_zamowieniu_do_zwrotu(
        app, db, make_user, make_order, make_product, powiadomienia, monkeypatch):
    """Zamówienie do zwrotu nie zajmuje miejsca w secie klientce, która czeka."""
    from modules.offers.models import OfferSection, OfferSetItem
    from utils import offer_closure
    monkeypatch.setattr(offer_closure, 'send_closure_emails', lambda *a, **k: None)
    strona = _strona(db, make_user)
    a, b = make_product(), make_product()
    sekcja = OfferSection(offer_page_id=strona.id, section_type='set', set_name='Set',
                          sort_order=0)
    db.session.add(sekcja)
    db.session.flush()
    for i, p in enumerate((a, b)):
        db.session.add(OfferSetItem(section_id=sekcja.id, product_id=p.id,
                                    quantity_per_set=1, sort_order=i))
    db.session.commit()
    t0 = utcnow() - timedelta(days=1)
    zwrot = make_order(make_user(), status='do_zwrotu', offer_page_id=strona.id, created_at=t0)
    _pozycja(db, zwrot, a)
    czeka = make_order(make_user(), offer_page_id=strona.id,
                       created_at=t0 + timedelta(minutes=1))
    _pozycja(db, czeka, a)
    _pozycja(db, czeka, b)

    with app.test_request_context():
        offer_closure.close_offer_page(strona.id, strona.created_by, send_emails=False)

    db.session.expire_all()
    assert czeka.status == 'oczekujace'
    assert all(i.is_set_fulfilled is not False for i in czeka.items)


def test_zamkniecie_przelicza_kwote_zamowienia_ktore_samo_anulowalo(
        app, db, make_user, make_order, make_product, powiadomienia, monkeypatch):
    """Pominięcie zakończonych dotyczy stanu SPRZED zamknięcia, nie po nim."""
    from modules.admin.models import ActivityLog
    from utils import offer_closure
    strona = _strona(db, make_user)
    order = make_order(make_user(), offer_page_id=strona.id, total_amount=Decimal('50.00'))
    _pozycja(db, order, make_product(), is_set_fulfilled=False)

    with app.test_request_context():
        offer_closure.close_offer_page(strona.id, strona.created_by, send_emails=False)

    assert order.status == 'anulowane'
    assert ActivityLog.query.filter_by(
        action='offer_closure_fulfillment', entity_id=order.id).count() == 1


# ============================================================
# 3. Składanie zamówienia bez rezerwacji
# ============================================================

def _zloz_bez_rezerwacji(app, db, make_user, make_order, wiek):
    from modules.offers.place_order import place_offer_order
    strona = _strona(db, make_user, status='active')
    user = make_user()
    order = make_order(user, offer_page_id=strona.id, created_at=utcnow() - wiek)
    with app.test_request_context():
        ok, wynik = place_offer_order(page=strona, session_id='sesja', user=user)
    return order, ok, wynik


def test_wygasly_koszyk_nie_udaje_sukcesu_starym_zamowieniem(app, db, make_user, make_order):
    _, ok, wynik = _zloz_bez_rezerwacji(app, db, make_user, make_order, timedelta(minutes=10))
    assert ok is False
    assert wynik['error'] == 'no_reservations'


def test_podwojne_klikniecie_dalej_oddaje_zlozone_zamowienie(app, db, make_user, make_order):
    order, ok, wynik = _zloz_bez_rezerwacji(
        app, db, make_user, make_order, timedelta(seconds=20))
    assert ok is True
    assert wynik['already_placed'] is True and wynik['order_id'] == order.id


# ============================================================
# 4. Pakowanie w WMS
# ============================================================

def _zlecenie_w_sesji(db, make_user, make_order, make_product, statusy):
    from modules.orders.models import ShippingRequest, ShippingRequestOrder
    from modules.orders.wms_models import WmsSession, WmsSessionOrder
    klient = make_user()
    sr = ShippingRequest(request_number='WYS/000777', user_id=klient.id, status='oplacone')
    sesja = WmsSession(session_token='tok-audyt', user_id=make_user(role='admin').id,
                       status='active')
    db.session.add_all([sr, sesja])
    db.session.flush()
    orders = []
    for status in statusy:
        o = make_order(klient, status=status)
        _pozycja(db, o, make_product(), picked=True, picked_quantity=1)
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=o.id))
        db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=o.id))
        orders.append(o)
    db.session.commit()
    return sr, sesja, orders


@pytest.mark.parametrize('status', [
    'anulowane', 'do_zwrotu', 'zwrocone', 'czesciowo_zwrocone', 'wyslane', 'dostarczone'])
def test_pakowanie_pomija_zamowienie_ktore_nie_jedzie(
        app, db, make_user, make_order, make_product, status):
    from modules.orders.wms_packing import pack_shipping_request_group
    sr, sesja, (dobre, zle) = _zlecenie_w_sesji(
        db, make_user, make_order, make_product, ['dostarczone_gom', status])

    wynik = pack_shipping_request_group(sesja, sr)
    db.session.commit()

    assert dobre.status == 'spakowane'
    assert zle.status == status
    assert [o['id'] for o in wynik['orders']] == [dobre.id]
    # Magazyn musi się dowiedzieć, czego NIE wkładać do kartonu.
    assert zle.order_number in wynik['low_stock_warning']


def test_pakowanie_samych_anulowanych_odmawia_i_mowi_dlaczego(
        app, db, make_user, make_order, make_product):
    from modules.orders.wms_packing import PackingGroupError, pack_shipping_request_group
    sr, sesja, (zle,) = _zlecenie_w_sesji(
        db, make_user, make_order, make_product, ['anulowane'])

    with pytest.raises(PackingGroupError) as blad:
        pack_shipping_request_group(sesja, sr)

    assert zle.order_number in blad.value.message
    assert zle.status == 'anulowane'


# ============================================================
# 5. Dostarczenie zlecenia
# ============================================================

@pytest.mark.parametrize('status', ['anulowane', 'do_zwrotu', 'zwrocone', 'czesciowo_zwrocone'])
def test_dostarczenie_paczki_nie_rusza_zakonczonych_zamowien(
        app, db, make_user, make_order, make_product, status):
    from modules.client.models import CollectionItem
    from modules.orders.models import ShippingRequest, ShippingRequestOrder
    from modules.orders.wms_utils import dostarcz_zlecenie
    user = make_user()
    sr = ShippingRequest(request_number='WYS/000778', user_id=user.id, status='wyslane')
    db.session.add(sr)
    db.session.flush()
    jedzie, nie_jedzie = make_order(user, status='wyslane'), make_order(user, status=status)
    for o in (jedzie, nie_jedzie):
        _pozycja(db, o, make_product())
        db.session.add(ShippingRequestOrder(shipping_request_id=sr.id, order_id=o.id))
    db.session.commit()

    wynik = dostarcz_zlecenie(sr, source='klient', powiadom=False)

    assert jedzie.status == 'dostarczone'
    assert nie_jedzie.status == status
    assert [o.id for o in wynik['zmienione_zamowienia']] == [jedzie.id]
    assert CollectionItem.query.filter_by(user_id=user.id).count() == 1


# ============================================================
# 6-7. Statusy zamówień a paczki z Korei
# ============================================================

T0 = utcnow() - timedelta(days=30)


def _partia_proxy(db, produkt, qty, nr, status='dostarczone_do_proxy'):
    from modules.products.models import ProxyOrder, ProxyOrderItem
    proxy = ProxyOrder(order_number=f'PRX/{nr}', order_type='proxy', status=status,
                       created_at=T0 + timedelta(days=nr))
    db.session.add(proxy)
    db.session.flush()
    poz = ProxyOrderItem(proxy_order_id=proxy.id, product_id=produkt.id, quantity=qty,
                         unit_price=Decimal('10'), total_price=Decimal('10') * qty)
    db.session.add(poz)
    db.session.commit()
    return proxy, poz


def _paczka_pl(db, produkt, qty, nr, status='zamowione'):
    from modules.products.models import PolandOrder, PolandOrderItem
    from modules.products.poland_links import odswiez_przypiecia_produktow
    proxy, poz = _partia_proxy(db, produkt, qty, nr)
    paczka = PolandOrder(order_number=f'PRX/PL/{nr}', proxy_order_id=proxy.id, status=status,
                         created_at=T0 + timedelta(days=nr))
    db.session.add(paczka)
    db.session.flush()
    db.session.add(PolandOrderItem(poland_order_id=paczka.id, proxy_order_item_id=poz.id,
                                   product_id=produkt.id, quantity=qty))
    db.session.flush()
    odswiez_przypiecia_produktow([produkt.id])
    db.session.commit()
    return paczka


def _zamowienie(db, make_user, make_order, produkty, minuta, status='oczekujace',
                order_type='exclusive', payment_stages=4):
    o = make_order(make_user(), status=status, order_type=order_type,
                   payment_stages=payment_stages, offer_page_id=1,
                   created_at=T0 + timedelta(minutes=minuta))
    for p in produkty:
        _pozycja(db, o, p)
    return o


@pytest.fixture
def paczki_po_progu(monkeypatch, strona_sprzedazy):
    """Przypięcia odświeżają się tylko dla partii od PROG_PRZYPIEC."""
    from modules.products import poland_links
    monkeypatch.setattr(poland_links, 'PROG_PRZYPIEC', T0 - timedelta(days=1))


def test_gom_nie_wyprzedza_drugiej_paczki(
        db, make_user, make_order, make_product, powiadomienia, paczki_po_progu):
    """Sztuki z paczki, która już dotarła, należą do kogoś innego."""
    from modules.products.routes import _update_client_orders_on_gom_delivery
    p = make_product()
    pierwsze = _zamowienie(db, make_user, make_order, [p], 1, status='dostarczone')
    drugie = _zamowienie(db, make_user, make_order, [p], 2, status='w_drodze_polska')
    _paczka_pl(db, p, 1, 1, status='dostarczone_gom')
    druga = _paczka_pl(db, p, 1, 2)

    _update_client_orders_on_gom_delivery()
    db.session.commit()
    assert drugie.status == 'w_drodze_polska'
    assert powiadomienia == []

    druga.status = 'dostarczone_gom'
    _update_client_orders_on_gom_delivery()
    db.session.commit()
    assert drugie.status == 'dostarczone_gom'
    assert pierwsze.status == 'dostarczone'


def test_gom_oznacza_zamowienia_z_paczki_ktora_dotarla_pierwsza(
        db, make_user, make_order, make_product, powiadomienia, paczki_po_progu):
    from modules.products.routes import _update_client_orders_on_gom_delivery
    p = make_product()
    z_pierwszej = _zamowienie(db, make_user, make_order, [p], 1, status='w_drodze_polska')
    z_drugiej = _zamowienie(db, make_user, make_order, [p], 2, status='w_drodze_polska')
    _paczka_pl(db, p, 1, 1)
    _paczka_pl(db, p, 1, 2, status='dostarczone_gom')

    _update_client_orders_on_gom_delivery()

    assert z_pierwszej.status == 'w_drodze_polska'
    assert z_drugiej.status == 'dostarczone_gom'


def test_w_drodze_nie_obejmuje_zamowienia_bez_miejsca_w_paczce(
        db, make_user, make_order, make_product, powiadomienia, paczki_po_progu):
    from modules.products.routes import _update_client_orders_on_polska_ordered
    p = make_product()
    _zamowienie(db, make_user, make_order, [p], 1, status='dostarczone')
    czeka = _zamowienie(db, make_user, make_order, [p], 2)
    _paczka_pl(db, p, 1, 1, status='dostarczone_gom')

    _update_client_orders_on_polska_ordered()

    assert czeka.status == 'oczekujace'


def test_proxy_nie_oznacza_zamowienia_z_partii_w_drodze_do_proxy(
        db, make_user, make_order, make_product, powiadomienia, strona_sprzedazy):
    from modules.products.routes import _update_client_orders_if_fully_delivered
    p = make_product()
    _zamowienie(db, make_user, make_order, [p], 1, status='dostarczone')
    czeka = _zamowienie(db, make_user, make_order, [p], 2)
    _partia_proxy(db, p, 1, 1)
    druga, _ = _partia_proxy(db, p, 1, 2, status='zamowiono')

    _update_client_orders_if_fully_delivered('proxy')
    assert czeka.status == 'oczekujace'

    druga.status = 'dostarczone_do_proxy'
    _update_client_orders_if_fully_delivered('proxy')
    assert czeka.status == 'dostarczone_proxy'


def test_proxy_nieoznaczona_stara_partia_nie_blokuje_nowej(
        db, make_user, make_order, make_product, powiadomienia, strona_sprzedazy):
    """Na produkcji są partie, których nikt nie oznaczył jako dostarczone, choć
    towar dawno wyjechał — nie mogą zjadać sztuk z następnej partii."""
    from modules.products.routes import _update_client_orders_if_fully_delivered
    p = make_product()
    _zamowienie(db, make_user, make_order, [p], 1, status='dostarczone')
    czeka = _zamowienie(db, make_user, make_order, [p], 2)
    _partia_proxy(db, p, 1, 1, status='zamowiono')
    _partia_proxy(db, p, 1, 2)

    _update_client_orders_if_fully_delivered('proxy')

    assert czeka.status == 'dostarczone_proxy'


def test_preorder_z_czterema_etapami_rusza_z_nowe_gdy_jedzie_do_polski(
        db, make_user, make_order, make_product, powiadomienia, paczki_po_progu):
    from modules.products.routes import _update_client_orders_on_polska_ordered
    p = make_product()
    po = _zamowienie(db, make_user, make_order, [p], 1, status='nowe', order_type='pre_order')
    ex = _zamowienie(db, make_user, make_order, [p], 2, status='nowe')
    _paczka_pl(db, p, 2, 1)

    _update_client_orders_on_polska_ordered()

    assert po.status == 'w_drodze_polska'
    assert ex.status == 'nowe'      # exclusive przed zamknięciem strony zostaje


def test_wznowiona_paczka_od_razu_dostarczona_podbija_status(
        db, client, login, make_user, make_order, make_product, powiadomienia, paczki_po_progu):
    """Anulowanie kasuje przypięcia; wznowienie musi je odtworzyć PRZED liczeniem."""
    p = make_product()
    o = _zamowienie(db, make_user, make_order, [p], 1, status='w_drodze_polska')
    paczka = _paczka_pl(db, p, 1, 1)
    login(make_user(role='admin', profile_completed=True))
    url = f'/admin/products/poland-orders/{paczka.id}/status'

    assert client.put(url, json={'status': 'anulowane'}).status_code == 200
    assert client.put(url, json={'status': 'dostarczone_gom'}).status_code == 200

    db.session.expire_all()
    assert o.status == 'dostarczone_gom'


# ============================================================
# 8. Wysyłka wielu maili jednym połączeniem
# ============================================================

class _Serwer:
    """Udaje serwer pocztowy: `plan` mówi, co ma się stać przy kolejnych próbach."""

    def __init__(self, plan=(), blad_polaczenia=()):
        self.plan = list(plan)
        self.blad_polaczenia = list(blad_polaczenia)
        self.polaczenia = 0
        self.wyslane = []

    def connect(self):
        return _Polaczenie(self)


class _Polaczenie:
    def __init__(self, serwer):
        self.serwer = serwer
        self.zyje = False

    def __enter__(self):
        self.serwer.polaczenia += 1
        if self.serwer.blad_polaczenia:
            blad = self.serwer.blad_polaczenia.pop(0)
            if blad:
                raise blad
        self.zyje = True
        return self

    def __exit__(self, *a):
        if not self.zyje:
            raise smtplib.SMTPServerDisconnected('please run connect() first')

    def send(self, msg):
        if not self.zyje:
            raise smtplib.SMTPServerDisconnected('please run connect() first')
        blad = self.serwer.plan.pop(0) if self.serwer.plan else None
        if blad:
            if isinstance(blad, smtplib.SMTPServerDisconnected):
                self.zyje = False
            raise blad
        self.serwer.wyslane.append(msg.recipients[0])


def _maile(n):
    from utils.email_sender import _zaloguj_kolejkowanie
    maile = []
    for i in range(n):
        m = Message(subject='T', recipients=[f'u{i}@example.com'],
                    sender='noreply@example.com', body='x')
        m._email_log_id = _zaloguj_kolejkowanie(f'u{i}@example.com', 'T', 'order_status_change')
        maile.append(m)
    return maile


def _stany(db):
    from modules.admin.models import EmailLog
    db.session.expire_all()
    return [w.status for w in EmailLog.query.order_by(EmailLog.id).all()]


@pytest.fixture(params=['w_tle', 'od_razu'])
def wyslij(request, app, monkeypatch):
    """Obie drogi wysyłki mają zachowywać się tak samo."""
    import utils.email_sender as es
    monkeypatch.setattr(es.time, 'sleep', lambda s: None)

    def _wyslij(serwer, maile):
        monkeypatch.setattr(es.mail, 'connect', serwer.connect)
        if request.param == 'w_tle':
            es.send_async_email_batch(app, maile)
            return None
        return es.send_email_batch_sync(maile)
    return _wyslij


def _limit():
    return smtplib.SMTPSenderRefused(450, b'too many messages', 'noreply@example.com')


def test_zerwane_polaczenie_nie_gubi_reszty_maili(db, wyslij):
    serwer = _Serwer(plan=[None, smtplib.SMTPServerDisconnected('padlo')])
    wyslij(serwer, _maile(4))

    assert serwer.wyslane == [f'u{i}@example.com' for i in range(4)]
    assert serwer.polaczenia == 2
    assert _stany(db) == ['sent'] * 4


def test_limit_serwera_nie_zuzywa_nowych_logowan(db, wyslij):
    """450 = serwer żyje, tylko prosi, żeby poczekać. Każde nowe połączenie to
    kolejny AUTH, a tych też jest limit."""
    serwer = _Serwer(plan=[_limit(), _limit()])
    wyslij(serwer, _maile(2))

    assert serwer.wyslane == ['u0@example.com', 'u1@example.com']
    assert serwer.polaczenia == 1


def test_maile_odrzucone_przez_limit_ida_w_dogrywce(db, wyslij):
    from utils.email_sender import SMTP_MAX_RETRIES
    serwer = _Serwer(plan=[_limit()] * SMTP_MAX_RETRIES)
    wyniki = wyslij(serwer, _maile(3))

    assert serwer.wyslane == ['u1@example.com', 'u2@example.com', 'u0@example.com']
    assert _stany(db) == ['sent'] * 3
    assert wyniki in (None, [True, True, True])


def test_zly_adres_nie_idzie_w_dogrywce(db, wyslij):
    zly = smtplib.SMTPRecipientsRefused({'u0@example.com': (550, b'no')})
    serwer = _Serwer(plan=[zly])
    wyniki = wyslij(serwer, _maile(2))

    assert serwer.wyslane == ['u1@example.com']
    assert _stany(db) == ['failed', 'sent']
    assert wyniki in (None, [False, True])


def test_chwilowy_brak_polaczenia_na_starcie_nie_gubi_maili(db, wyslij):
    serwer = _Serwer(blad_polaczenia=[ConnectionRefusedError('nie teraz')])
    wyslij(serwer, _maile(2))

    assert serwer.wyslane == ['u0@example.com', 'u1@example.com']


def test_zle_haslo_nie_loguje_sie_osobno_dla_kazdego_maila(db, wyslij):
    zle_haslo = [smtplib.SMTPAuthenticationError(535, b'zle haslo') for _ in range(20)]
    serwer = _Serwer(blad_polaczenia=zle_haslo)
    wyniki = wyslij(serwer, _maile(5))

    assert serwer.polaczenia == 1
    assert _stany(db) == ['failed'] * 5
    assert wyniki in (None, [False] * 5)


# ============================================================
# 9. Usuwanie konta z zamówieniami
# ============================================================

def test_anonimizacja_konta_z_zamowieniem(db, make_user, make_order):
    from modules.orders.models import OrderComment, ShippingRequest
    user = make_user(email='jan@example.com', first_name='Jan', last_name='Kowalski')
    order = make_order(user, status='dostarczone')
    sr = ShippingRequest(request_number='WYS/000779', user_id=user.id, status='dostarczone')
    komentarz = OrderComment(order_id=order.id, user_id=user.id, comment='Hej')
    db.session.add_all([sr, komentarz])
    db.session.commit()

    user.anonymize()
    db.session.commit()

    db.session.expire_all()
    assert user.is_anonymized and user.first_name is None
    assert order.user_id == user.id
    assert sr.user_id == user.id and komentarz.user_id == user.id
    assert 'jan' not in order.customer_name.lower()


def test_usuniecie_klienta_z_zamowieniami_mowi_co_zrobic(
        db, client, login, make_user, make_order):
    from modules.auth.models import User
    klient = make_user()
    order = make_order(klient)
    login(make_user(role='admin', profile_completed=True))

    odp = client.post(f'/admin/clients/{klient.id}/delete')

    assert odp.status_code == 409
    assert 'zamówieni' in odp.get_json()['error']
    db.session.expire_all()
    assert db.session.get(User, order.user_id) is not None


def test_do_usunietego_konta_nie_ida_maile(app, db, make_user, maile_synchronicznie):
    from extensions import mail
    from utils.email_sender import prepare_email, send_email
    user = make_user()
    user.anonymize()
    db.session.commit()
    dane = dict(to=user.email, subject='S', template='order_status_change', user_name='Ala',
                order_number='ST/3', old_status='Nowe', new_status='Wysłane')

    with app.test_request_context():
        with mail.record_messages() as outbox:
            assert prepare_email(**dane) is None
            assert send_email(**dane) is False
    assert outbox == []
