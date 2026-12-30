"""Konta, uprawnienia i wyświetlanie nazw: zbiór drobnych reguł, które mają trzymać.

Każdy test opisuje jedną regułę widoczną z zewnątrz (odpowiedź HTTP, wpis w bazie,
wyrenderowany HTML), nie sposób jej wykonania.
"""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from utils.timeutil import utcnow

HASLO = 'StareHaslo1'
NAZWA_Z_HTML = '<img src=x onerror=alert(1)>'
OBCY = 'obca-strona.example'


# ---------- adres sklepu w linkach ----------

@pytest.fixture
def adres(app):
    from flask import url_for
    app.add_url_rule('/_test/adres', 'test_adres',
                     lambda: url_for('auth.login', _external=True))
    return lambda **naglowki: app.test_client().get(
        '/_test/adres', headers=naglowki).get_data(as_text=True)


def test_link_ignoruje_przekazany_naglowek_hosta(adres):
    assert OBCY not in adres(**{'X-Forwarded-Host': OBCY})


def test_link_przy_nieznanym_hoscie_prowadzi_do_sklepu(adres):
    assert '//thunderorders.cloud/' in adres(Host=OBCY)


@pytest.mark.parametrize('host', ['thunderorders.cloud', 'localhost:5001', '127.0.0.1:8090'])
def test_link_przy_znanym_hoscie_zostaje_bez_zmian(adres, host):
    assert f'//{host}/' in adres(Host=host)


def test_dodatkowy_host_z_konfiguracji(app, adres):
    app.config['ALLOWED_HOSTS'] = app.config['ALLOWED_HOSTS'] + ['192.168.1.20']
    assert '//192.168.1.20:5001/' in adres(Host='192.168.1.20:5001')


# ---------- poczta ----------

@pytest.mark.parametrize('nazwa', ['development', 'production', 'testing'])
def test_poczta_nie_pisze_rozmowy_z_serwerem_do_dziennika(nazwa):
    from flask import Flask
    from flask_mail import Mail
    from config import config
    probna = Flask('probna')
    probna.config.from_object(config[nazwa])
    assert not Mail(probna).state.debug


# ---------- nazwy od klientów w panelu ----------

@pytest.fixture
def admin(login, make_user):
    a = make_user(role='admin', profile_completed=True)
    login(a)
    return a


def test_okno_kolekcji_klienta_pokazuje_nazwe_jako_tekst(client, db, make_user, admin):
    from modules.client.models import CollectionItem
    u = make_user()
    db.session.add(CollectionItem(user_id=u.id, name=NAZWA_Z_HTML))
    db.session.commit()
    html = client.get(f'/admin/clients/{u.id}/stat-detail/collection').get_data(as_text=True)
    assert '<img' not in html
    assert '&lt;img' in html


def test_okno_adresow_klienta_pokazuje_nazwe_jako_tekst(client, db, make_user, admin):
    from modules.auth.models import ShippingAddress
    u = make_user()
    db.session.add(ShippingAddress(user_id=u.id, address_type='home', name=NAZWA_Z_HTML,
                                   shipping_city=NAZWA_Z_HTML, is_active=True))
    db.session.commit()
    html = client.get(f'/admin/clients/{u.id}/stat-detail/addresses').get_data(as_text=True)
    assert '<img' not in html
    assert html.count('&lt;img') == 2


@pytest.mark.parametrize('zamknieta, koncowka', [(True, 'summary'), (False, 'live')])
def test_nazwisko_nie_zamyka_skryptu_na_stronie_sprzedazy(
        client, db, make_user, make_order, admin, zamknieta, koncowka):
    from modules.offers.models import OfferPage
    u = make_user(first_name='</script><script>alert(1)', last_name='X')
    strona = OfferPage(name='S', token='t-porzadki', status='ended' if zamknieta else 'active',
                       page_type='exclusive', created_by=admin.id, is_fully_closed=zamknieta)
    db.session.add(strona)
    db.session.commit()
    make_order(u, order_type='exclusive', offer_page_id=strona.id)
    r = client.get(f'/admin/offers/{strona.id}/{koncowka}')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert '</script><script>alert(1)' not in html
    # Dane dla JS nadal są poprawnym JSON-em z pełnym nazwiskiem.
    zmienna = 'SUMMARY_ORDERS' if zamknieta else 'LIVE_ORDERS'
    surowe = html.split(f'window.{zmienna} = ')[1].split(';\n')[0]
    assert json.loads(surowe)[0]['customer_name'].startswith('</script><script>alert(1)')


def test_powiadomienie_wstawia_tresc_jako_tekst():
    import subprocess
    from pathlib import Path
    skrypt = Path(__file__).parent / 'js' / 'toast.js'
    r = subprocess.run(['node', str(skrypt)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    wynik = json.loads(r.stdout)
    assert '<img' not in wynik['html']
    assert wynik['tekst'] == NAZWA_Z_HTML


# ---------- przywracanie konta ----------

def _zaloguj_na_nieaktywne(client, u):
    r = client.post('/auth/login', data={'email': u.email, 'password': HASLO},
                    headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 403
    with client.session_transaction() as s:
        return s.get('reactivation_token')


def test_konto_wylaczone_przez_obsluge_nie_wraca_samo(client, db, make_user):
    admin = make_user(role='admin')
    u = make_user(profile_completed=True)
    u.set_password(HASLO)
    u.deactivate('powód', admin.id)
    db.session.commit()
    token = _zaloguj_na_nieaktywne(client, u)
    strona = client.get('/auth/account-deactivated').get_data(as_text=True)
    assert 'reactivate-form' not in strona
    client.post('/auth/reactivate-account', data={'token': token})
    db.session.refresh(u)
    assert u.is_active is False


def test_konto_wylaczone_przez_wlasciciela_mozna_przywrocic(client, db, make_user):
    u = make_user(profile_completed=True)
    u.set_password(HASLO)
    u.request_deletion()
    db.session.commit()
    token = _zaloguj_na_nieaktywne(client, u)
    assert 'reactivate-form' in client.get('/auth/account-deactivated').get_data(as_text=True)
    client.post('/auth/reactivate-account', data={'token': token})
    db.session.refresh(u)
    assert u.is_active is True


# ---------- logowanie przez Google/Facebook ----------

@pytest.fixture
def google(monkeypatch):
    """Podstawia odpowiedź Google; zwraca dict do nadpisania w teście."""
    import modules.auth.routes as ar
    dane = {'sub': 'g-1', 'email': 'ja@example.com', 'email_verified': True,
            'given_name': 'Jan', 'family_name': 'K'}
    klient = SimpleNamespace(authorize_access_token=lambda: {'userinfo': dane})
    monkeypatch.setattr(ar.oauth, 'create_client', lambda provider: klient)
    return dane


def _konto(db, make_user, potwierdzone):
    u = make_user(email='ja@example.com', profile_completed=True)
    u.email_verified = potwierdzone
    u.set_password(HASLO)
    db.session.commit()
    return u


def test_google_na_niepotwierdzonym_koncie_kasuje_stare_haslo(client, db, make_user, google):
    u = _konto(db, make_user, potwierdzone=False)
    client.get('/auth/callback/google')
    db.session.refresh(u)
    assert u.google_id == 'g-1' and u.email_verified is True
    assert not u.check_password(HASLO)


def test_google_na_potwierdzonym_koncie_zostawia_haslo(client, db, make_user, google):
    u = _konto(db, make_user, potwierdzone=True)
    client.get('/auth/callback/google')
    db.session.refresh(u)
    assert u.google_id == 'g-1'
    assert u.check_password(HASLO)


def test_google_z_niepotwierdzonym_mailem_nie_przejmuje_konta(client, db, make_user, google):
    u = _konto(db, make_user, potwierdzone=True)
    google['email_verified'] = False
    client.get('/auth/callback/google')
    db.session.refresh(u)
    assert u.google_id is None


@pytest.mark.parametrize('potwierdzone', [True, False])
def test_google_w_aplikacji_ta_sama_regula_hasla(client, db, make_user, monkeypatch, potwierdzone):
    import modules.api_mobile.auth_routes as ar
    monkeypatch.setattr(ar, 'verify_google_id_token',
                        lambda t: {'email': 'ja@example.com', 'sub': 'g-2'})
    u = _konto(db, make_user, potwierdzone=potwierdzone)
    assert client.post('/api/mobile/v1/auth/google', json={'id_token': 'x'}).status_code == 200
    db.session.refresh(u)
    assert u.google_id == 'g-2'
    assert u.check_password(HASLO) is potwierdzone


# ---------- limit prób kodu ----------

RODZAJE = {
    'reset': ('password_reset', 'generate_password_reset_code', 'verify_password_reset_code'),
    'mail': ('email_verification', 'generate_verification_code', 'verify_code'),
    'mail_ponownie': ('email_verification', 'resend_verification_code', 'verify_code'),
}


@pytest.fixture(params=RODZAJE)
def kod(request, make_user):
    przedrostek, generuj, sprawdz = RODZAJE[request.param]
    u = make_user()

    def _wyslany(kiedy):
        setattr(u, f'{przedrostek}_code_sent_at', kiedy)

    def _generuj():
        _wyslany(utcnow() - timedelta(seconds=61))
        getattr(u, generuj)()

    def _zly():
        return getattr(u, sprawdz)('zly')

    return SimpleNamespace(
        u=u, generuj=_generuj, zly=_zly, wyslany=_wyslany,
        surowe_generuj=getattr(u, generuj),
        zablokowany=lambda: bool(getattr(u, f'{przedrostek}_locked_until')
                                 and utcnow() < getattr(u, f'{przedrostek}_locked_until')),
        blokada_minela=lambda: setattr(u, f'{przedrostek}_locked_until',
                                       utcnow() - timedelta(seconds=1)),
        proby=lambda: getattr(u, f'{przedrostek}_attempts') or 0)


def test_nowy_kod_nie_zdejmuje_blokady(kod):
    kod.generuj()
    for _ in range(5):
        kod.zly()
    assert kod.zablokowany()
    kod.generuj()
    assert kod.zablokowany()


def test_proby_licza_sie_razem_dla_kolejnych_kodow(kod):
    for _ in range(5):
        kod.generuj()
        kod.zly()
    assert kod.zablokowany()


def test_po_uplywie_blokady_liczymy_od_nowa(kod):
    kod.generuj()
    for _ in range(5):
        kod.zly()
    kod.blokada_minela()
    kod.generuj()
    assert kod.proby() == 0
    kod.zly()
    assert not kod.zablokowany()


def test_po_blokadzie_ten_sam_kod_daje_znow_piec_prob(kod):
    kod.generuj()
    for _ in range(5):
        kod.zly()
    kod.blokada_minela()
    kod.zly()
    assert kod.proby() == 1 and not kod.zablokowany()


def test_stare_pomylki_nie_ciagna_sie_za_klientem(kod):
    kod.generuj()
    for _ in range(4):
        kod.zly()
    kod.wyslany(utcnow() - timedelta(days=2))
    kod.surowe_generuj()
    assert kod.proby() == 0


def test_w_czasie_blokady_nie_wysylamy_kodu_resetu(client, db, make_user, monkeypatch):
    import utils.email_manager as em
    wyslane = []
    monkeypatch.setattr(em.EmailManager, 'send_password_reset_code',
                        staticmethod(lambda user, code: wyslane.append(code) or True))
    u = make_user(email='blok@example.com')
    u.password_reset_attempts = 5
    u.password_reset_locked_until = utcnow() + timedelta(minutes=10)
    db.session.commit()
    r = client.post('/api/mobile/v1/auth/forgot-password', json={'email': u.email})
    assert r.status_code == 200
    assert wyslane == []


# ---------- aplikacja mobilna ----------

def test_wylaczone_konto_od_razu_traci_dostep_w_aplikacji(client, db, make_user):
    from flask_jwt_extended import create_access_token
    u = make_user()
    naglowki = {'Authorization': f'Bearer {create_access_token(identity=str(u.id))}'}
    assert client.get('/api/mobile/v1/orders', headers=naglowki).status_code == 200
    u.is_active = False
    db.session.commit()
    r = client.get('/api/mobile/v1/orders', headers=naglowki)
    assert r.status_code == 403
    assert r.get_json()['error']['code'] == 'account_inactive'


# ---------- uprawnienia ----------

def test_klient_nie_odswieza_kursow(client, make_user, login, monkeypatch):
    import utils.currency
    monkeypatch.setattr(utils.currency, 'get_exchange_rate', lambda w: {'rate': 1.0})
    login(make_user(profile_completed=True))
    assert client.post('/api/refresh-currency-rates').status_code == 403


@pytest.mark.parametrize('rola, kod_http', [('client', 403), ('mod', 200), ('admin', 200)])
def test_wyszukiwarka_produktow_tylko_dla_obslugi(client, make_user, login, rola, kod_http):
    login(make_user(role=rola, profile_completed=True))
    assert client.get('/api/products/search?q=al').status_code == kod_http


# ---------- kopia strony sprzedaży ----------

def test_kopia_strony_zachowuje_ustawienia_odbiorcow(client, db, make_user, admin):
    from modules.auth.models import UserGroup
    from modules.offers.models import OfferPage
    osoba = make_user()
    grupa = UserGroup(name='Grupa', created_by=admin.id)
    strona = OfferPage(name='P', token='t-pryw', status='draft', page_type='exclusive',
                       created_by=admin.id, is_private=True, pob_only=True, preview_enabled=False)
    strona.allowed_users = [osoba]
    strona.allowed_groups = [grupa]
    db.session.add_all([grupa, strona])
    db.session.commit()
    client.post(f'/admin/offers/{strona.id}/duplicate')
    kopia = OfferPage.query.filter(OfferPage.id != strona.id).one()
    assert (kopia.is_private, kopia.pob_only, kopia.preview_enabled) == (True, True, False)
    assert kopia.allowed_users == [osoba] and kopia.allowed_groups == [grupa]
    assert strona.allowed_users == [osoba] and strona.allowed_groups == [grupa]


# ---------- historia zamówienia ----------

def test_klient_nie_widzi_cudzych_nazwisk_w_historii(client, db, make_user, make_order, login):
    from modules.admin.models import ActivityLog
    ja = make_user(first_name='Wlasna', last_name='Osoba', profile_completed=True)
    poprzednia = make_user(first_name='Poprzednia', last_name='Klientka')
    obsluga = make_user(role='admin', first_name='Ktos', last_name='Zobslugi')
    o = make_order(ja)
    for kto in (ja, poprzednia, obsluga):
        db.session.add(ActivityLog(user_id=kto.id, action='order_created',
                                   entity_type='order', entity_id=o.id))
    db.session.commit()
    login(ja)
    html = client.get(f'/client/orders/{o.id}').get_data(as_text=True)
    historia = html.split('Historia (')[1]
    assert 'Klientka' not in html and 'Zobslugi' not in html
    assert 'Wlasna Osoba' in historia and 'Obsługa' in historia


# ---------- zdjęcia paczek ----------

def test_nazwa_zdjecia_paczki_ma_losowa_czesc():
    from modules.orders.wms import nazwa_zdjecia_paczki
    chwila = utcnow()
    a, b = nazwa_zdjecia_paczki(7, chwila), nazwa_zdjecia_paczki(7, chwila)
    assert a != b
    assert a.startswith('7_') and a.endswith('.jpg')
    assert len(a.rsplit('_', 1)[1]) >= 16 + len('.jpg')
