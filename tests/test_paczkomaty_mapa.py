"""Mapa paczkomatów InPost (Geowidget v5) w formularzu adresu.

Mapa działa tylko z kluczem z Managera Paczek (Moje konto → API → Geowidget),
który admin wkleja w Ustawieniach zamówień. Bez klucza formularz ma samą
wyszukiwarkę. Mapa żyje na osobnej, małej stronie w ramce (iframe) — tylko tam
luzujemy zasady bezpieczeństwa (CSP) dla skryptów InPostu.
"""
import pytest

KLUCZ = 'testowy-klucz-geowidget'
MAPA = '/client/shipping/mapa-paczkomatow'


@pytest.fixture
def z_kluczem(db):
    from modules.auth.models import Settings
    Settings.set_value('inpost_geowidget_token', KLUCZ)
    db.session.commit()


@pytest.fixture
def klientka(login, make_user):
    login(make_user(profile_completed=True))


def test_mapa_bez_klucza_nie_istnieje(client, klientka):
    assert client.get(MAPA).status_code == 404


def test_mapa_z_kluczem(client, klientka, z_kluczem):
    odp = client.get(MAPA)
    html = odp.get_data(as_text=True)
    assert odp.status_code == 200
    assert '<inpost-geowidget' in html
    assert f'token="{KLUCZ}"' in html
    assert 'config="parcelCollect"' in html
    assert 'https://geowidget.inpost.pl/inpost-geowidget.js' in html


def test_mapa_wymaga_logowania(client, z_kluczem):
    assert client.get(MAPA).status_code in (302, 401)


def test_luzniejsze_csp_tylko_na_stronie_mapy(client, klientka, z_kluczem):
    csp_mapy = client.get(MAPA).headers['Content-Security-Policy']
    assert 'https://geowidget.inpost.pl' in csp_mapy
    assert "frame-ancestors 'self'" in csp_mapy

    csp_adresow = client.get('/client/shipping/addresses').headers['Content-Security-Policy']
    assert 'geowidget.inpost.pl' not in csp_adresow


def test_przycisk_mapy_tylko_z_kluczem(client, klientka, db):
    html = client.get('/client/shipping/addresses').get_data(as_text=True)
    assert 'id="inpostMapBtn"' not in html

    from modules.auth.models import Settings
    Settings.set_value('inpost_geowidget_token', KLUCZ)
    db.session.commit()
    html = client.get('/client/shipping/addresses').get_data(as_text=True)
    assert 'id="inpostMapBtn"' in html
    assert KLUCZ not in html  # klucz tylko na stronie mapy, nie w formularzu


def test_admin_zapisuje_i_czysci_klucz(client, login, make_user, db):
    from modules.auth.models import Settings
    login(make_user(role='admin', email='admin-mapa@example.com', profile_completed=True))

    odp = client.post('/admin/orders/settings/inpost-map', data={'token': f'  {KLUCZ}  '})
    assert odp.status_code == 302
    assert Settings.get_value('inpost_geowidget_token') == KLUCZ

    client.post('/admin/orders/settings/inpost-map', data={'token': ''})
    assert (Settings.get_value('inpost_geowidget_token') or '') == ''


def test_admin_odrzuca_klucz_z_dziwnymi_znakami(client, login, make_user):
    from modules.auth.models import Settings
    login(make_user(role='admin', email='admin-mapa2@example.com', profile_completed=True))
    client.post('/admin/orders/settings/inpost-map', data={'token': 'abc"><script>'})
    assert (Settings.get_value('inpost_geowidget_token') or '') == ''


def test_klientka_nie_ustawi_klucza(client, klientka):
    from modules.auth.models import Settings
    odp = client.post('/admin/orders/settings/inpost-map', data={'token': KLUCZ})
    assert odp.status_code in (302, 403)
    assert (Settings.get_value('inpost_geowidget_token') or '') == ''


def test_ustawienia_maja_pole_klucza(client, login, make_user):
    login(make_user(role='admin', email='admin-mapa3@example.com', profile_completed=True))
    html = client.get('/admin/orders/settings').get_data(as_text=True)
    assert 'id="inpostGeowidgetToken"' in html
