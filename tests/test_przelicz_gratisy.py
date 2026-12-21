"""Przeliczanie gratisów wstecz („Przelicz gratisy”).

21.12.2026, Soundwave 3.0: gratis „do 2 kart 1 ID” dodany do strony po tym,
jak wpadło 14 zamówień — żadne z nich nie dostało ID, bo gratisy liczą się
tylko przy składaniu zamówienia.
"""
from decimal import Decimal

import pytest


@pytest.fixture
def strona(db, make_user, make_product):
    from modules.offers.models import OfferPage, OfferSection, OfferSetItem, OfferSetBonus
    from modules.products.models import VariantGroup

    autor = make_user(role='admin', email='autor-pg@example.com', profile_completed=True)
    czlonkowie = [make_product(name=f'SW - {imie}', sale_price=30) for imie in ('HJ', 'SH', 'YH')]
    komplet = make_product(name='SW - OT8', sale_price=200)
    karta_id = make_product(name='SW - ID', sale_price=0)
    grupa = VariantGroup(name='SW karty')
    db.session.add(grupa)
    db.session.flush()
    for p in czlonkowie:
        grupa.products.append(p)

    page = OfferPage(name='Soundwave test', token=OfferPage.generate_token(), status='active',
                     page_type='exclusive', created_by=autor.id)
    db.session.add(page)
    db.session.flush()
    sekcja = OfferSection(offer_page_id=page.id, section_type='set', sort_order=0,
                          set_name='SW set', set_product_id=komplet.id, set_max_sets=5)
    db.session.add(sekcja)
    db.session.flush()
    db.session.add(OfferSetItem(section_id=sekcja.id, variant_group_id=grupa.id,
                                quantity_per_set=1, sort_order=0))
    bonus = OfferSetBonus(section_id=sekcja.id, trigger_type='quantity_threshold',
                          threshold_value=Decimal('2'), bonus_product_id=karta_id.id,
                          bonus_quantity=1, count_full_set=True, repeatable=True, is_active=True)
    db.session.add(bonus)
    db.session.commit()
    return {'page': page, 'sekcja': sekcja, 'czlonkowie': czlonkowie, 'komplet': komplet,
            'id': karta_id, 'bonus': bonus, 'autor': autor}


@pytest.fixture
def zamow(db, make_order):
    from modules.orders.models import OrderItem

    def _zamow(strona, klientka, produkty, status='nowe', full_set=0):
        o = make_order(klientka, offer_page_id=strona['page'].id, status=status)
        for p in produkty:
            db.session.add(OrderItem(order_id=o.id, product_id=p.id, quantity=1,
                                     price=p.sale_price, total=p.sale_price))
        if full_set:
            k = strona['komplet']
            db.session.add(OrderItem(order_id=o.id, product_id=k.id, quantity=full_set,
                                     price=k.sale_price, total=k.sale_price * full_set,
                                     is_full_set=True))
        db.session.commit()
        return o
    return _zamow


def _gratisy(order):
    return sum(i.quantity for i in order.items if i.is_bonus)


def test_dwie_karty_dostaja_jedno_id_jedna_karta_nic(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc
    hj, sh, yh = strona['czlonkowie']
    dwie = zamow(strona, make_user(email='a@pg.pl'), [hj, sh])
    jedna = zamow(strona, make_user(email='b@pg.pl'), [yh])

    apply_bonus_recalc(strona['page'])
    db.session.commit()

    assert _gratisy(dwie) == 1
    assert _gratisy(jedna) == 0
    item = next(i for i in dwie.items if i.is_bonus)
    assert item.product_id == strona['id'].id
    assert item.bonus_source_section_id == strona['sekcja'].id
    assert item.price == 0


def test_karty_z_kilku_zamowien_licza_sie_razem_gratis_do_najnowszego(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc
    hj, sh, yh = strona['czlonkowie']
    k = make_user(email='c@pg.pl')
    pierwsze = zamow(strona, k, [hj])
    drugie = zamow(strona, k, [sh, yh])          # razem 3 karty → 1 ID

    apply_bonus_recalc(strona['page'])
    db.session.commit()

    assert _gratisy(pierwsze) == 0
    assert _gratisy(drugie) == 1


def test_pelny_set_liczy_sie_jak_wszystkie_karty(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc
    o = zamow(strona, make_user(email='d@pg.pl'), [], full_set=1)   # 3 karty w secie → 1 ID

    apply_bonus_recalc(strona['page'])
    db.session.commit()
    assert _gratisy(o) == 1


def test_drugie_przeliczenie_nic_nie_dubluje(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc, plan_bonus_recalc
    hj, sh, _ = strona['czlonkowie']
    o = zamow(strona, make_user(email='e@pg.pl'), [hj, sh])

    apply_bonus_recalc(strona['page'])
    db.session.commit()
    assert plan_bonus_recalc(strona['page']) == []
    apply_bonus_recalc(strona['page'])
    db.session.commit()
    assert _gratisy(o) == 1


def test_recznie_dodane_id_sie_liczy(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import plan_bonus_recalc
    from modules.orders.models import OrderItem
    hj, sh, _ = strona['czlonkowie']
    o = zamow(strona, make_user(email='f@pg.pl'), [hj, sh])
    # „Dodaj gratis” na stronie zamówienia nie zapisuje sekcji
    db.session.add(OrderItem(order_id=o.id, product_id=strona['id'].id, quantity=1,
                             price=0, total=0, is_bonus=True))
    db.session.commit()

    assert plan_bonus_recalc(strona['page']) == []


def test_anulowane_i_wyslane(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc
    hj, sh, yh = strona['czlonkowie']
    anulowane = zamow(strona, make_user(email='g@pg.pl'), [hj, sh], status='anulowane')
    wyslane = zamow(strona, make_user(email='h@pg.pl'), [sh, yh], status='wyslane')

    rows = apply_bonus_recalc(strona['page'])
    db.session.commit()

    assert _gratisy(anulowane) == 0
    assert _gratisy(wyslane) == 0
    assert len(rows) == 1 and rows[0]['skipped'] and rows[0]['order_id'] == wyslane.id


def test_limit_sztuk_gratisu(db, make_user, strona, zamow):
    from modules.offers.bonus_recalc import apply_bonus_recalc
    strona['bonus'].max_available = 1
    db.session.commit()
    hj, sh, yh = strona['czlonkowie']
    pierwsza = zamow(strona, make_user(email='i@pg.pl'), [hj, sh])
    druga = zamow(strona, make_user(email='j@pg.pl'), [sh, yh])

    apply_bonus_recalc(strona['page'])
    db.session.commit()
    assert _gratisy(pierwsza) == 1
    assert _gratisy(druga) == 0


def test_kolejne_zamowienie_po_przeliczeniu_nie_daje_drugiego_id(db, make_user, strona, zamow):
    """Po przeliczeniu gratis ma sekcję, więc składanie zamówienia go widzi."""
    from modules.offers.bonus_recalc import plan_bonus_recalc, apply_bonus_recalc
    hj, sh, yh = strona['czlonkowie']
    k = make_user(email='k@pg.pl')
    zamow(strona, k, [hj, sh])
    apply_bonus_recalc(strona['page'])
    db.session.commit()

    zamow(strona, k, [yh])                       # 3 karty → nadal 1 ID
    assert plan_bonus_recalc(strona['page']) == []


def test_endpoint_podglad_i_zapis(client, db, login, make_user, strona, zamow):
    hj, sh, _ = strona['czlonkowie']
    o = zamow(strona, make_user(email='l@pg.pl', first_name='Zuza', last_name='Testowa'), [hj, sh])
    login(strona['autor'])
    url = f"/admin/offers/{strona['page'].id}/bonuses/recalc"

    podglad = client.get(url).get_json()
    assert podglad['success'] and len(podglad['rows']) == 1
    assert podglad['rows'][0]['customer'] == 'Zuza Testowa'
    assert _gratisy(o) == 0                        # podgląd nic nie zapisuje

    wynik = client.post(url).get_json()
    assert wynik['success'] and wynik['added'] == 1
    db.session.expire_all()
    assert _gratisy(o) == 1


def test_mod_nie_moze_przeliczac(client, login, make_user, strona):
    login(make_user(role='mod', email='mod@pg.pl', profile_completed=True))
    resp = client.post(f"/admin/offers/{strona['page'].id}/bonuses/recalc")
    assert resp.status_code in (302, 403)


def test_przycisk_w_podgladzie_na_zywo_i_podsumowaniu(client, db, login, strona):
    page = strona['page']
    login(strona['autor'])

    live = client.get(f'/admin/offers/{page.id}/live').data.decode()
    assert 'id="bonusRecalcBtn"' in live and 'id="bonusRecalcModal"' in live
    assert 'offer-bonus-recalc.js' in live
    assert f'/admin/offers/{page.id}/bonuses/recalc' in live

    page.status = 'ended'
    page.is_fully_closed = True
    db.session.commit()
    summary = client.get(f'/admin/offers/{page.id}/summary').data.decode()
    assert 'id="bonusRecalcBtn"' in summary and 'id="bonusRecalcModal"' in summary


def test_mod_nie_widzi_przycisku(client, login, make_user, strona):
    login(make_user(role='mod', email='mod2@pg.pl', profile_completed=True))
    live = client.get(f"/admin/offers/{strona['page'].id}/live").data.decode()
    assert 'bonusRecalcBtn' not in live
