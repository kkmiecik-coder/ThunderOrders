"""
Wyszukiwarka paczkomatów InPost dla formularza adresu klientki.

Strona inpost.pl na telefonie cofa mapę przy przewijaniu (23.12.2026), więc klientka
szuka paczkomatu u nas: po kodzie pocztowym (najbliższe, z odległością), po mieście
albo po kodzie paczkomatu. Pytamy publiczne API punktów InPost (bez klucza) z serwera —
przeglądarka nie może, bo InPost odrzuca zapytania z innych domen (CORS).

Do InPost idzie tylko wpisane miasto / kod pocztowy / kod paczkomatu — żadnych danych
klientki.
"""
import logging
import re

import requests

logger = logging.getLogger(__name__)

API_URL = 'https://api-shipx-pl.easypack24.net/v1/points'
TIMEOUT_S = 6
MAX_WYNIKOW = 40

_KOD_POCZTOWY = re.compile(r'^(\d{2})-?(\d{3})$')
# Kody paczkomatów: 3 litery + cyfry + opcjonalny sufiks (RDZ01M, WAW123APP, KRA01BAPP)
_KOD_PACZKOMATU = re.compile(r'^[A-Z]{3}\d{1,4}[A-Z]{0,4}$')
# Miasto: litery (też polskie), spacje, myślnik, kropka
_MIASTO = re.compile(r"^[^\W\d_][\w .'-]*$", re.UNICODE)

KOMUNIKAT_AWARII = 'Wyszukiwarka InPost chwilowo nie odpowiada. Spróbuj za chwilę albo wpisz dane ręcznie.'


def parse_query(q):
    """Rozpoznaje zapytanie -> ('post_code' | 'name' | 'city', wartość) albo None."""
    q = ' '.join((q or '').split())
    if len(q) < 2:
        return None
    m = _KOD_POCZTOWY.match(q)
    if m:
        return ('post_code', f'{m.group(1)}-{m.group(2)}')
    if _KOD_PACZKOMATU.match(q.upper()) and any(c.isdigit() for c in q):
        return ('name', q.upper())
    if _MIASTO.match(q) and not any(c.isdigit() for c in q):
        return ('city', q)
    return None


def _punkt(item):
    adres = item.get('address_details') or {}
    ulica = ' '.join(x for x in (adres.get('street') or '', adres.get('building_number') or '') if x).strip()
    if ulica and adres.get('flat_number'):
        ulica = f"{ulica}/{adres['flat_number']}"
    return {
        'code': item.get('name') or '',
        'address': ' '.join(ulica.split()),
        'post_code': adres.get('post_code') or '',
        'city': adres.get('city') or '',
        'description': item.get('location_description') or '',
        'distance_m': item.get('distance'),
        # PaczkoPunkt (punkt w sklepie, nie automat) — API zwraca go razem z paczkomatami
        'is_pop': (item.get('name') or '').upper().startswith('POP-'),
    }


def search_points(q):
    """
    Szuka paczkomatów. Zwraca {'items': [...], 'too_many': bool, 'error': str|None}.

    Pozycja: code, address („Reymonta 3”), post_code, city, description, distance_m
    (tylko przy szukaniu po kodzie pocztowym).
    """
    parsed = parse_query(q)
    if parsed is None:
        return {'items': [], 'too_many': False,
                'error': 'Wpisz miasto, kod pocztowy (np. 41-922) albo kod paczkomatu.'}
    rodzaj, wartosc = parsed

    params = {
        'type': 'parcel_locker',
        'status': 'Operating',
        'per_page': MAX_WYNIKOW,
        'fields': 'name,address_details,location_description,distance',
    }
    if rodzaj == 'post_code':
        params.update(relative_post_code=wartosc, sort_by='distance_to_relative_point')
    elif rodzaj == 'name':
        params['name'] = wartosc
    else:
        params['city'] = wartosc

    try:
        odp = requests.get(API_URL, params=params, timeout=TIMEOUT_S)
        odp.raise_for_status()
        dane = odp.json() or {}
    except (requests.RequestException, ValueError) as e:
        logger.warning('InPost points API: %s', e)
        return {'items': [], 'too_many': False, 'error': KOMUNIKAT_AWARII}

    items = [_punkt(i) for i in (dane.get('items') or []) if i.get('name')]
    if rodzaj == 'city':
        items.sort(key=lambda p: (p['address'].lower(), p['code']))
    try:
        razem = int(dane.get('count') or len(items))
    except (TypeError, ValueError):
        razem = len(items)
    return {'items': items, 'too_many': razem > len(items), 'error': None}
