"""
Zamówienia produktów: filtry, sortowanie i paginacja po stronie serwera.

Wcześniej robił to JavaScript na wyrenderowanych wierszach — po podzieleniu
listy na strony filtrowałby tylko widoczne pozycje, więc logika musiała trafić
do zapytania.
"""
from datetime import datetime, timezone

import pytest

from utils.timeutil import pl_input_to_utc


@pytest.fixture
def admin(make_user, login):
    user = make_user(role='admin', email='admin@example.com', profile_completed=True)
    login(user)
    return user


@pytest.fixture
def make_proxy_order(db):
    def _make(number, status='zamowiono', amount=100, created_at=None):
        from modules.products.models import ProxyOrder
        order = ProxyOrder(
            order_number=number,
            order_type='proxy',
            status=status,
            total_amount_pln=amount,
            created_at=created_at or datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc),
        )
        db.session.add(order)
        db.session.commit()
        return order
    return _make


@pytest.fixture
def make_poland_order(db, make_proxy_order):
    licznik = {'n': 0}

    def _make(number, status='zamowione', archived=False, tracking=None):
        from modules.products.models import PolandOrder
        # PolandOrder.proxy_order_id jest NOT NULL — każde zlecenie do Polski
        # wywodzi się z zamówienia proxy.
        licznik['n'] += 1
        zrodlo = make_proxy_order(f'PRX/ZR{licznik["n"]:03d}')
        order = PolandOrder(
            order_number=number,
            proxy_order_id=zrodlo.id,
            status=status,
            is_archived=archived,
            tracking_number=tracking,
            total_amount=50,
            created_at=datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc),
        )
        db.session.add(order)
        db.session.commit()
        return order
    return _make


def _numery(resp, prefix):
    """Numery zamówień widoczne w odpowiedzi, w kolejności renderowania."""
    import re
    return re.findall(rf'data-order-number="({re.escape(prefix)}[^"]*)"', resp.text)


def test_proxy_tab_filters_by_order_number(app, admin, client, make_proxy_order):
    make_proxy_order('PRX/00001')
    make_proxy_order('PRX/00002')

    resp = client.get('/admin/products/stock-orders?tab=proxy&q=00002')
    assert resp.status_code == 200
    assert _numery(resp, 'PRX') == ['PRX/00002']


def test_proxy_tab_filters_by_status(app, admin, client, make_proxy_order):
    make_proxy_order('PRX/00001', status='zamowiono')
    make_proxy_order('PRX/00002', status='anulowane')

    resp = client.get('/admin/products/stock-orders?tab=proxy&status=anulowane')
    assert _numery(resp, 'PRX') == ['PRX/00002']


def test_proxy_tab_filters_by_date_range_includes_whole_end_day(app, admin, client, make_proxy_order):
    """Data „do" ma obejmować cały dzień — created_at trzyma też godzinę (doba polska)."""
    make_proxy_order('PRX/00001', created_at=pl_input_to_utc(datetime(2026, 5, 10, 23, 30)))
    make_proxy_order('PRX/00002', created_at=pl_input_to_utc(datetime(2026, 5, 12, 8, 0)))

    resp = client.get('/admin/products/stock-orders?tab=proxy&date_from=2026-05-10&date_to=2026-05-10')
    assert _numery(resp, 'PRX') == ['PRX/00001']


def test_proxy_tab_sorts_by_amount(app, admin, client, make_proxy_order):
    make_proxy_order('PRX/00001', amount=10)
    make_proxy_order('PRX/00002', amount=900)

    rosnaco = client.get('/admin/products/stock-orders?tab=proxy&sort=amount&dir=asc')
    assert _numery(rosnaco, 'PRX') == ['PRX/00001', 'PRX/00002']

    malejaco = client.get('/admin/products/stock-orders?tab=proxy&sort=amount&dir=desc')
    assert _numery(malejaco, 'PRX') == ['PRX/00002', 'PRX/00001']


def test_proxy_tab_paginates(app, admin, client, make_proxy_order):
    for i in range(25):
        make_proxy_order(f'PRX/{i:05d}')

    pierwsza = client.get('/admin/products/stock-orders?tab=proxy&per_page=10')
    assert len(_numery(pierwsza, 'PRX')) == 10

    druga = client.get('/admin/products/stock-orders?tab=proxy&per_page=10&page=3')
    assert len(_numery(druga, 'PRX')) == 5


def test_polska_and_archiwum_are_separate(app, admin, client, make_poland_order):
    make_poland_order('PL/00001', archived=False)
    make_poland_order('PL/00002', archived=True)

    biezace = client.get('/admin/products/stock-orders?tab=polska')
    assert _numery(biezace, 'PL') == ['PL/00001']

    archiwum = client.get('/admin/products/stock-orders?tab=archiwum')
    assert _numery(archiwum, 'PL') == ['PL/00002']


def test_polska_tab_filters_by_tracking(app, admin, client, make_poland_order):
    make_poland_order('PL/00001', tracking='KF-111')
    make_poland_order('PL/00002', tracking='KF-999')

    resp = client.get('/admin/products/stock-orders?tab=polska&tracking=999')
    assert _numery(resp, 'PL') == ['PL/00002']


def test_bad_date_in_url_does_not_break_the_page(app, admin, client, make_proxy_order):
    make_proxy_order('PRX/00001')

    resp = client.get('/admin/products/stock-orders?tab=proxy&date_from=nie-data')
    assert resp.status_code == 200
    assert _numery(resp, 'PRX') == ['PRX/00001']


def test_every_tab_renders_pagination_component(app, admin, client, make_proxy_order, make_poland_order):
    make_proxy_order('PRX/00001')
    make_poland_order('PL/00001')
    make_poland_order('PL/00002', archived=True)

    for tab in ('do_zamowienia', 'proxy', 'polska', 'archiwum'):
        resp = client.get(f'/admin/products/stock-orders?tab={tab}')
        assert resp.status_code == 200, tab
        assert 'data-server-filters' in resp.text, tab


def test_client_side_filtering_is_gone(app, admin, client, make_proxy_order):
    """Filtry w JS chowałyby wiersze tylko na bieżącej stronie — nie mogą wrócić."""
    make_proxy_order('PRX/00001')

    resp = client.get('/admin/products/stock-orders?tab=proxy')
    assert 'onclick="sortTable(' not in resp.text
    assert 'oninput="applyFilters' not in resp.text
    assert 'onchange="updateStatusFilter' not in resp.text


# ---------------------------------------------------------------------------
# Filtr cła (zakładki Polska i Archiwum)
#
# Stan cła partii wynika z pozycji: NULL = nie wpisano, 0 = bez podatku,
# > 0 = naliczono. „Bez cła" obejmuje też partie uzupełnione częściowo.
# ---------------------------------------------------------------------------

@pytest.fixture
def partia_z_clem(db, make_poland_order, make_product):
    """Partia z pozycjami o podanych stawkach cła (None = nie wpisano)."""
    def _make(number, stawki, status='zamowione', archived=False):
        from decimal import Decimal
        from modules.products.models import ProxyOrderItem, PolandOrderItem
        partia = make_poland_order(number, status=status, archived=archived)
        for stawka in stawki:
            produkt = make_product()
            proxy_item = ProxyOrderItem(proxy_order_id=partia.proxy_order_id,
                                        product_id=produkt.id, quantity=1,
                                        unit_price=Decimal('25'), total_price=Decimal('25'))
            db.session.add(proxy_item)
            db.session.flush()
            db.session.add(PolandOrderItem(
                poland_order_id=partia.id, proxy_order_item_id=proxy_item.id,
                product_id=produkt.id, quantity=1,
                customs_vat_percentage=None if stawka is None else Decimal(str(stawka)),
                customs_vat_amount=None if stawka is None else Decimal('0'),
            ))
        db.session.commit()
        return partia
    return _make


@pytest.fixture
def cztery_partie(partia_z_clem):
    partia_z_clem('PL/BRAK', [None, None])
    partia_z_clem('PL/CZESC', [23, None, None])
    partia_z_clem('PL/ZERO', [0, 0])
    partia_z_clem('PL/CLO', [23, 0])


def test_customs_filter_brak_includes_partial_batches(app, admin, client, cztery_partie):
    resp = client.get('/admin/products/stock-orders?tab=polska&customs=brak&sort=order_number&dir=asc')
    assert _numery(resp, 'PL/') == ['PL/BRAK', 'PL/CZESC']


def test_customs_filter_zero_and_naliczone(app, admin, client, cztery_partie):
    zero = client.get('/admin/products/stock-orders?tab=polska&customs=zero')
    assert _numery(zero, 'PL/') == ['PL/ZERO']

    clo = client.get('/admin/products/stock-orders?tab=polska&customs=naliczone')
    assert _numery(clo, 'PL/') == ['PL/CLO']


def test_customs_filter_works_in_archiwum(app, admin, client, partia_z_clem):
    partia_z_clem('PL/A-BRAK', [None], archived=True)
    partia_z_clem('PL/A-CLO', [23], archived=True)
    partia_z_clem('PL/BIEZACA', [None])

    resp = client.get('/admin/products/stock-orders?tab=archiwum&customs=brak')
    assert _numery(resp, 'PL/') == ['PL/A-BRAK']


def test_customs_filter_skips_cancelled_batches(app, admin, client, partia_z_clem):
    """Anulowanej partii nie trzeba dopisywać cła — nie wpada do „Bez cła"."""
    partia_z_clem('PL/ANUL', [None], status='anulowane')
    partia_z_clem('PL/BRAK', [None])

    resp = client.get('/admin/products/stock-orders?tab=polska&customs=brak')
    assert _numery(resp, 'PL/') == ['PL/BRAK']

    wszystkie = client.get('/admin/products/stock-orders?tab=polska')
    assert sorted(_numery(wszystkie, 'PL/')) == ['PL/ANUL', 'PL/BRAK']


def test_customs_filter_combines_with_other_filters(app, admin, client, cztery_partie):
    resp = client.get('/admin/products/stock-orders?tab=polska&customs=brak&q=CZESC')
    assert _numery(resp, 'PL/') == ['PL/CZESC']


def test_customs_filter_garbage_value_is_ignored(app, admin, client, cztery_partie):
    resp = client.get('/admin/products/stock-orders?tab=polska&customs=cokolwiek')
    assert resp.status_code == 200
    assert len(_numery(resp, 'PL/')) == 4


def test_customs_chips_show_counts(app, admin, client, cztery_partie):
    import re
    resp = client.get('/admin/products/stock-orders?tab=polska')
    liczby = dict(re.findall(r'data-customs-chip="(\w*)"[^>]*>.*?<span class="customs-chip-count">(\d+)</span>',
                             resp.text, re.S))
    assert liczby == {'': '4', 'brak': '2', 'zero': '1', 'naliczone': '1'}


def test_customs_chip_counts_respect_other_filters(app, admin, client, cztery_partie):
    import re
    resp = client.get('/admin/products/stock-orders?tab=polska&q=CZESC')
    liczby = dict(re.findall(r'data-customs-chip="(\w*)"[^>]*>.*?<span class="customs-chip-count">(\d+)</span>',
                             resp.text, re.S))
    assert liczby == {'': '1', 'brak': '1', 'zero': '0', 'naliczone': '0'}


def test_customs_badges_on_batch_number(app, admin, client, cztery_partie):
    resp = client.get('/admin/products/stock-orders?tab=polska')
    assert 'BRAK CŁA' in resp.text
    assert 'CŁO 1/3' in resp.text
    # Partie z wpisanym cłem (także 0%) nie dostają plakietki
    assert resp.text.count('class="customs-badge') == 2


def test_customs_chip_links_keep_other_filters_and_reset_page(app, admin, client, cztery_partie):
    import re, html
    resp = client.get('/admin/products/stock-orders?tab=archiwum&q=PL&customs=zero&page=2')
    linki = {k: html.unescape(v) for k, v in
             re.findall(r'data-customs-chip="(\w*)"[^>]*?href="([^"]*)"', resp.text, re.S)}
    assert 'customs=brak' in linki['brak'] and 'q=PL' in linki['brak'] and 'tab=archiwum' in linki['brak']
    assert 'customs=' not in linki['']
    assert 'page=' not in linki['brak']
    # Wybrany przycisk zostaje w formularzu pozostałych filtrów
    assert '<input type="hidden" name="customs" value="zero">' in resp.text


@pytest.mark.parametrize('tab, archived', [('polska', False), ('archiwum', True)])
def test_polska_status_filter_offers_urzad_celny(app, admin, client, make_poland_order, tab, archived):
    """Status „Urząd celny” był w zmianie statusu, ale brakowało go w filtrze."""
    make_poland_order('PL/00001', status='urzad_celny', archived=archived)
    make_poland_order('PL/00002', status='zamowione', archived=archived)

    wszystkie = client.get(f'/admin/products/stock-orders?tab={tab}')
    assert 'name="status" value="urzad_celny"' in wszystkie.text

    resp = client.get(f'/admin/products/stock-orders?tab={tab}&status=urzad_celny')
    assert _numery(resp, 'PL') == ['PL/00001']
