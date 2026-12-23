"""Zmiana statusu w „Zamówienia produktów” (proxy / Polska) — po udanym zapisie strona
nie może pokazywać „Wystąpił błąd podczas zmiany statusu”.

Od 23.10.2026 kod po udanej zmianie sięgał po nieistniejącą zmienną `now`, więc
przeglądarka wpadała w obsługę błędu, choć status zapisał się poprawnie.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SKRYPT = Path(__file__).parent / 'js' / 'stock_orders_status.js'


@pytest.mark.skipif(shutil.which('node') is None, reason='brak node')
@pytest.mark.parametrize('zakladka', ['proxy', 'polska'])
def test_udana_zmiana_statusu_bez_falszywego_bledu(zakladka):
    wynik = subprocess.run(['node', str(SKRYPT), zakladka], capture_output=True, text=True,
                           timeout=30)
    assert wynik.returncode == 0, wynik.stderr
    toasty = json.loads(wynik.stdout)

    assert {'msg': 'Status zmieniony', 'type': 'success'} in toasty
    assert not [t for t in toasty if t['type'] == 'error'], toasty
