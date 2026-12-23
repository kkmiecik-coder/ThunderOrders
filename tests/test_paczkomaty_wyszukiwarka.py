"""Wyszukiwarka paczkomatów InPost w formularzu adresu (miasto / kod pocztowy / kod paczkomatu).

Strona inpost.pl na telefonie cofa mapę przy przewijaniu, więc klientka szuka
paczkomatu u nas: wpisuje miasto albo kod pocztowy, klika wynik, a pola formularza
wypełniają się same. Nasz serwer pyta publiczne API punktów InPost (przeglądarka
nie może, bo InPost blokuje zapytania z innych domen).
"""
from unittest.mock import patch

import pytest
import requests

from modules.client import inpost_points as ip


def _punkt(name, city='Radzionków', post_code='41-922', street='Reymonta', nr='3',
           opis='Lidl', distance=None):
    p = {'name': name, 'location_description': opis,
         'address_details': {'city': city, 'post_code': post_code, 'street': street,
                             'building_number': nr, 'flat_number': None}}
    if distance is not None:
        p['distance'] = distance
    return p


class _Odp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def _api(items, count=None):
    return _Odp({'items': items, 'count': len(items) if count is None else count})


@pytest.mark.parametrize('q, oczekiwane', [
    ('41-922', ('post_code', '41-922')),
    ('41922', ('post_code', '41-922')),
    (' 41-922 ', ('post_code', '41-922')),
    ('RDZ01M', ('name', 'RDZ01M')),
    ('rdz01m', ('name', 'RDZ01M')),
    ('WAW123APP', ('name', 'WAW123APP')),
    ('Radzionków', ('city', 'Radzionków')),
    ('  tarnowskie   góry ', ('city', 'tarnowskie góry')),
])
def test_rozpoznaje_rodzaj_zapytania(q, oczekiwane):
    assert ip.parse_query(q) == oczekiwane


@pytest.mark.parametrize('q', ['', '  ', 'a', '<script>'])
def test_odrzuca_puste_i_dziwne_zapytania(q):
    assert ip.parse_query(q) is None


def test_kod_pocztowy_szuka_najblizszych():
    with patch.object(ip.requests, 'get', return_value=_api([
            _punkt('RDZ02M', distance=232), _punkt('RDZ03M', street='Norwida', nr='2', distance=280)])) as get:
        wynik = ip.search_points('41-922')

    params = get.call_args.kwargs['params']
    assert params['relative_post_code'] == '41-922'
    assert params['sort_by'] == 'distance_to_relative_point'
    assert params['type'] == 'parcel_locker'
    assert params['status'] == 'Operating'
    assert get.call_args.kwargs['timeout'] <= 10
    assert wynik['error'] is None
    assert wynik['items'][0] == {
        'code': 'RDZ02M', 'address': 'Reymonta 3', 'post_code': '41-922',
        'city': 'Radzionków', 'description': 'Lidl', 'distance_m': 232, 'is_pop': False,
    }
    assert [p['code'] for p in wynik['items']] == ['RDZ02M', 'RDZ03M']


def test_miasto_sortuje_po_ulicy_i_ostrzega_gdy_za_duzo():
    with patch.object(ip.requests, 'get', return_value=_api(
            [_punkt('WAW2M', city='Warszawa', street='Żelazna'),
             _punkt('WAW1M', city='Warszawa', street='Aleje Jerozolimskie')], count=1663)) as get:
        wynik = ip.search_points('Warszawa')

    assert get.call_args.kwargs['params']['city'] == 'Warszawa'
    assert [p['code'] for p in wynik['items']] == ['WAW1M', 'WAW2M']
    assert wynik['too_many'] is True


def test_kod_paczkomatu_szuka_po_nazwie():
    with patch.object(ip.requests, 'get', return_value=_api([_punkt('RDZ01M')])) as get:
        wynik = ip.search_points('rdz01m')
    assert get.call_args.kwargs['params']['name'] == 'RDZ01M'
    assert wynik['items'][0]['code'] == 'RDZ01M'


def test_brak_lokalu_i_brak_ulicy_nie_psuja_adresu():
    p = _punkt('ABC01M', street=None, nr=None)
    with patch.object(ip.requests, 'get', return_value=_api([p])):
        assert ip.search_points('41-922')['items'][0]['address'] == ''


@pytest.mark.parametrize('blad', [requests.Timeout('t'), requests.ConnectionError('c')])
def test_awaria_inpostu_daje_czytelny_komunikat(blad):
    with patch.object(ip.requests, 'get', side_effect=blad):
        wynik = ip.search_points('41-922')
    assert wynik['items'] == []
    assert 'InPost' in wynik['error']


def test_blad_http_inpostu_daje_czytelny_komunikat():
    with patch.object(ip.requests, 'get', return_value=_Odp({}, status=503)):
        wynik = ip.search_points('Radzionków')
    assert wynik['items'] == []
    assert 'InPost' in wynik['error']


def test_endpoint_wymaga_logowania(client):
    odp = client.get('/client/shipping/paczkomaty?q=41-922')
    assert odp.status_code in (302, 401)


def test_endpoint_zwraca_punkty(client, login, make_user):
    login(make_user(profile_completed=True))
    with patch.object(ip.requests, 'get', return_value=_api([_punkt('RDZ02M', distance=232)])):
        odp = client.get('/client/shipping/paczkomaty?q=41-922')
    assert odp.status_code == 200
    dane = odp.get_json()
    assert dane['success'] is True
    assert dane['items'][0]['code'] == 'RDZ02M'


def test_endpoint_odrzuca_zle_zapytanie(client, login, make_user):
    login(make_user(profile_completed=True))
    with patch.object(ip.requests, 'get') as get:
        odp = client.get('/client/shipping/paczkomaty?q=x')
    assert odp.status_code == 400
    assert get.called is False


def test_formularz_ma_wyszukiwarke(client, login, make_user):
    login(make_user(profile_completed=True))
    html = client.get('/client/shipping/addresses').get_data(as_text=True)
    assert 'id="inpostSearchInput"' in html
    assert 'id="inpostSearchResults"' in html


def test_paczkopunkt_oznaczony():
    with patch.object(ip.requests, 'get', return_value=_api([_punkt('POP-RDZ6')])):
        assert ip.search_points('Radzionków')['items'][0]['is_pop'] is True
