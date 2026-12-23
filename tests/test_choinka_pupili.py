"""Choinka w domku pupili (spec 2026-12-23-choinka-pupili-design.md) — logika w node + wpięcie w stronę."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which('node') is None, reason='brak node')


@pytest.fixture(scope='module')
def wynik():
    r = subprocess.run(['node', str(ROOT / 'tests' / 'js' / 'xmas_tree.js')], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_sezon_1_grudnia_do_6_stycznia_czas_polski(wynik):
    assert wynik['season'] == {'nov30_2359': False, 'dec1_0000': True, 'jan6_2359': True,
                               'jan7_0000': False, 'utc_edge': True}


def test_rok_sezonu_i_klucz(wynik):
    assert wynik['seasonYear'] == 2026
    assert wynik['key'] == 'pets_xmas_2026_7'


def test_bombki_po_kolei_potem_gwiazda(wynik):
    assert wynik['placed'] == list(range(12)) + ['star', None]
    assert wynik['dressedBeforeStar'] is False
    assert wynik['dressed'] is True
    assert wynik['colors'] == [i % 6 for i in range(12)]


def test_zly_kolor_i_brak_mutacji(wynik):
    assert wynik['badColor'] == 0
    assert wynik['noMutate'] is None


def test_zapis_odczyt_i_brudne_dane(wynik):
    assert wynik['memory'] == [2, None, 1]
    assert wynik['broken'] is True
    assert wynik['cleaned'] == [[None, 3, None, None, None], False]
    assert wynik['blocked'] == 4


def test_strona_pupili_laduje_logike_przed_pokojem():
    html = (ROOT / 'templates' / 'client' / 'pets' / 'home.html').read_text()
    assert html.index('js/pet/xmas-tree.js') < html.index('js/pet/world/room.js')


def test_towarzysz_laduje_logike_swiat_przed_rigiem():
    """Czapki mikołajowe rysuje pet-rig.js — potrzebuje PetXmas na każdej stronie z pupilem."""
    html = (ROOT / 'templates' / 'components' / 'pet_companion.html').read_text()
    assert html.index('js/pet/xmas-tree.js') < html.index('js/components/pet-rig.js')


def test_czapka_tylko_dla_zywych_pupili():
    rig = (ROOT / 'static' / 'js' / 'components' / 'pet-rig.js').read_text()
    memorial = rig[rig.index('function mountMemorial'):]
    assert 'SANTA_HAT' in rig[:rig.index('function mountMemorial')]
    assert 'SANTA_HAT' not in memorial
