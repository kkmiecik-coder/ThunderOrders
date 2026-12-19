import pytest

from tests.gift_helpers import add_pool, add_types, set_stock

BASE = '/admin/rozdzial-gratisow'


@pytest.fixture
def admin(login, make_user):
    u = make_user(role='admin')
    login(u)
    return u


@pytest.fixture
def setup(db, make_user, make_product, strona_sprzedazy):
    """Produkt-gratis ustawiony jako bonus na stronie oferty."""
    from modules.offers.models import OfferSection, OfferSetBonus
    bonus = make_product(name='Gratis')
    section = OfferSection(offer_page_id=strona_sprzedazy.id, section_type='set')
    db.session.add(section)
    db.session.commit()
    db.session.add(OfferSetBonus(section_id=section.id, trigger_type='quantity_threshold',
                                 threshold_value=1, bonus_product_id=bonus.id))
    db.session.commit()
    return bonus, strona_sprzedazy


def _campaign(db, bonus, page, status='szkic', types=('Typ A', 'Typ B'), quantities=None, race=True):
    from datetime import timedelta
    from modules.gift_cards.models import GiftCampaign, GiftCampaignPage
    from utils.timeutil import utcnow
    c = GiftCampaign(name='Akcja', status=status,
                     race_at=utcnow() + timedelta(days=1) if race else None)
    db.session.add(c)
    db.session.commit()
    db.session.add(GiftCampaignPage(campaign_id=c.id, offer_page_id=page.id))
    db.session.commit()
    add_pool(db, c, bonus)
    add_types(db, c, {name: (quantities[i] if quantities else None) for i, name in enumerate(types)})
    return c


def _qty(c, t):
    """Ilość rodzaju w (jedynej) puli akcji."""
    return c.stock_map().get((c.pools[0].id, t.id))


def _entitled(db, make_user, make_order, bonus, page, qty=1):
    from modules.orders.models import OrderItem
    u = make_user()
    o = make_order(u, offer_page_id=page.id)
    item = OrderItem(order_id=o.id, product_id=bonus.id, quantity=qty, price=0, total=0, is_bonus=True)
    db.session.add(item)
    db.session.commit()
    return u, item


def test_list_requires_admin(client, login, make_user):
    login(make_user(role='client'))
    assert client.get(BASE).status_code in (302, 403)


def test_list_and_form_render(client, admin, db, setup):
    bonus, page = setup
    _campaign(db, bonus, page)
    assert 'Akcja' in client.get(BASE).get_data(as_text=True)
    html = client.get(BASE + '/nowa').get_data(as_text=True)
    assert 'Gratis' in html and 'Rodzaje kart' in html


def test_form_lists_products_given_as_gratis_in_orders(client, admin, db, make_user, make_product,
                                                      make_order, strona_sprzedazy):
    """Gratis dodany ręcznie / ze starej oferty (bez ustawienia na stronie) też jest do wyboru."""
    reczny = make_product(name='Gratis reczny')
    zwykly = make_product(name='Album zwykly')
    _entitled(db, make_user, make_order, reczny, strona_sprzedazy)
    from modules.orders.models import OrderItem
    o = make_order(make_user(), offer_page_id=strona_sprzedazy.id)
    db.session.add(OrderItem(order_id=o.id, product_id=zwykly.id, quantity=1, price=10, total=10,
                             is_bonus=False))
    db.session.commit()

    html = client.get(BASE + '/nowa').get_data(as_text=True)
    gratis_block = html.split('data-gc-kind="gratis"')[1].split('data-gc-kind="zakup"')[0]
    assert 'Gratis reczny' in gratis_block
    assert 'Album zwykly' not in gratis_block


def test_form_lists_set_bonus_and_order_gratis_once_each(client, admin, db, setup, make_user, make_order):
    bonus, page = setup
    _entitled(db, make_user, make_order, bonus, page)
    html = client.get(BASE + '/nowa').get_data(as_text=True)
    assert html.count('<span>Gratis</span>') == 1
    assert f'type="checkbox" name="bonus_product_ids" value="{bonus.id}"' in html


def test_form_without_any_gratis_shows_hint(client, admin, db):
    html = client.get(BASE + '/nowa').get_data(as_text=True)
    assert 'Nie ma jeszcze żadnych gratisów' in html


def test_create_campaign_with_card_types(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    from utils.timeutil import to_pl
    bonus, page = setup
    resp = client.post(BASE + '/nowa', data={
        'name': 'ATEEZ unit', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'race_at': '2026-11-20T20:00', 'type_name': ['Hongjoong + Seonghwa', 'Yunho + Yeosang'],
        'type_existing_image': ['', '']})
    assert resp.status_code == 302
    c = GiftCampaign.query.one()
    assert [t.name for t in c.card_types] == ['Hongjoong + Seonghwa', 'Yunho + Yeosang']
    assert to_pl(c.race_at).hour == 20
    assert c.offer_page_ids == [page.id] and c.bonus_product_ids == [bonus.id]
    assert c.status == 'szkic'
    assert client.get(f'{BASE}/{c.id}/edytuj').status_code == 200


def _post_new(client, bonus, page, names, quantities):
    return client.post(BASE + '/nowa', data={
        'name': 'Akcja z ilosciami', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': names, 'type_existing_image': [''] * len(names), f'type_quantity_{bonus.id}': quantities})


def test_create_with_quantities_saves_them_and_blank_stays_empty(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    resp = _post_new(client, bonus, page, ['San', 'Yunho', 'Wooyoung'], ['12', '', '0'])
    assert resp.status_code == 302
    c = GiftCampaign.query.one()
    assert [(t.name, _qty(c, t)) for t in c.card_types] == [('San', 12), ('Yunho', None), ('Wooyoung', 0)]
    html = client.get(f'{BASE}/{c.id}/edytuj').get_data(as_text=True)
    assert f'name="type_quantity_{bonus.id}"' in html and 'value="12"' in html


def test_create_with_invalid_quantity_shows_error_and_keeps_input(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    resp = _post_new(client, bonus, page, ['San', 'Yunho'], ['5', 'dużo'])
    assert resp.status_code == 200
    assert GiftCampaign.query.count() == 0
    html = resp.get_data(as_text=True)
    assert 'Yunho' in html and 'value="5"' in html


def test_create_without_quantity_field_still_works(client, admin, db, setup):
    """Stary kształt formularza (bez pola ilości) nadal zapisuje akcję z pustymi ilościami."""
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    resp = client.post(BASE + '/nowa', data={
        'name': 'Bez ilosci', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': ['San'], 'type_existing_image': ['']})
    assert resp.status_code == 302
    c = GiftCampaign.query.one()
    assert _qty(c, c.card_types[0]) is None


def test_create_without_types_saves_draft(client, admin, db, setup):
    """Szkic da się zapisać bez rodzajów kart — dodaje się je później przez „Edytuj”."""
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    resp = client.post(BASE + '/nowa', data={'name': 'X', 'offer_page_ids': [page.id],
                                             'bonus_product_ids': [bonus.id]})
    assert resp.status_code == 302
    c = GiftCampaign.query.one()
    assert c.status == 'szkic' and c.card_types == []
    assert c.bonus_product_ids == [bonus.id] and c.offer_page_ids == [page.id]
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Nie ma jeszcze rodzajów kart' in html
    assert client.get(f'{BASE}/{c.id}/edytuj').status_code == 200


def test_types_can_be_added_later_to_draft(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, types=())
    resp = client.post(f'{BASE}/{c.id}/edytuj', data={
        'name': 'Akcja', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': ['San', 'Yunho'], 'type_existing_image': ['', '']})
    assert resp.status_code == 302
    db.session.refresh(c)
    assert [t.name for t in c.card_types] == ['San', 'Yunho']


def test_publish_without_types_is_blocked(client, admin, db, setup, make_user, make_order,
                                          maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c = _campaign(db, bonus, page, types=())
    _entitled(db, make_user, make_order, bonus, page)
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/publikuj')
    assert db.session.get(GiftCampaign, c.id).status == 'szkic' and outbox == []
    with client.session_transaction() as sess:
        assert any('rodzaj karty' in msg for cat, msg in sess['_flashes'] if cat == 'error')


def test_still_requires_pages_and_products(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    resp = client.post(BASE + '/nowa', data={'name': 'X'})
    assert resp.status_code == 200
    assert GiftCampaign.query.count() == 0


def test_edit_non_draft_keeps_types(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta')
    ids = [t.id for t in c.card_types]
    resp = client.post(f'{BASE}/{c.id}/edytuj', data={'name': 'Nowa nazwa', 'race_at': '2026-12-01T10:30'})
    assert resp.status_code == 302
    db.session.refresh(c)
    assert c.name == 'Nowa nazwa' and [t.id for t in c.card_types] == ids


def test_publish_sends_invites_and_opens(client, admin, db, setup, make_user, make_order, maile_synchronicznie, app):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c = _campaign(db, bonus, page)
    _entitled(db, make_user, make_order, bonus, page)
    with mail.record_messages() as outbox:
        resp = client.post(f'{BASE}/{c.id}/publikuj', follow_redirects=True)
    assert r'Wys\u0142ano 1 zaprosze' in resp.get_data(as_text=True)
    assert db.session.get(GiftCampaign, c.id).status == 'otwarta'
    assert len(outbox) == 1


def test_close(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta')
    client.post(f'{BASE}/{c.id}/zamknij')
    db.session.refresh(c)
    assert c.status == 'zamknieta'


def test_distribute_without_quantities_shows_error(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta')
    resp = client.post(f'{BASE}/{c.id}/rozdziel')
    assert resp.status_code == 302
    db.session.refresh(c)
    assert c.status == 'zamknieta'
    with client.session_transaction() as sess:
        assert any('ilości' in m for _, m in sess['_flashes'])


def test_quantities_reject_invalid(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta')
    t1, t2 = c.card_types
    p = c.pools[0].id
    client.post(f'{BASE}/{c.id}/ilosci', data={f'quantity_{p}_{t1.id}': '3', f'quantity_{p}_{t2.id}': '-1'})
    db.session.expire_all()
    assert _qty(c, t1) is None


def test_full_flow_close_quantities_distribute_approve(client, admin, db, setup, make_user, make_order,
                                                        maile_synchronicznie):
    from modules.gift_cards.models import GiftCampaign
    from modules.gift_cards.service import item_gift_label
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta')
    u, item = _entitled(db, make_user, make_order, bonus, page, qty=2)
    client.post(f'{BASE}/{c.id}/zamknij')
    t1, t2 = c.card_types
    p = c.pools[0].id
    client.post(f'{BASE}/{c.id}/ilosci', data={f'quantity_{p}_{t1.id}': '1', f'quantity_{p}_{t2.id}': '1'})
    client.post(f'{BASE}/{c.id}/rozdziel')
    assert db.session.get(GiftCampaign, c.id).status == 'rozdzielona'
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Zatwierdź i wyślij maile' in html and 'data-assignment-id' in html
    client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'zatwierdzona'
    db.session.refresh(item)
    assert item_gift_label(item) == 'Typ A, Typ B'
    assert 'Cofnij zatwierdzenie' in client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    client.post(f'{BASE}/{c.id}/cofnij')
    assert db.session.get(GiftCampaign, c.id).status == 'rozdzielona'


def test_swap_over_stock_allowed_summary_shows_excess_and_blocks_approve(client, admin, db, setup, make_user,
                                                                         make_order, maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftAssignment, GiftCampaign
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta', quantities=[1, 1])
    _entitled(db, make_user, make_order, bonus, page)
    _entitled(db, make_user, make_order, bonus, page)
    client.post(f'{BASE}/{c.id}/rozdziel')
    a, b = GiftAssignment.query.order_by(GiftAssignment.id).all()
    a_type, b_type = a.card_type_id, b.card_type_id
    resp = client.post(f'{BASE}/{c.id}/zamien', json={'assignment_id': a.id, 'type_id': b_type})
    assert resp.get_json() == {'success': True}
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert '2 / 1' in html and 'o 1 za dużo' in html and '0 / 1' in html
    assert 'Nie można zatwierdzić przydziału' in html
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'rozdzielona' and outbox == []
    # Druga zamiana kończy wymianę między osobami — można zatwierdzić.
    client.post(f'{BASE}/{c.id}/zamien', json={'assignment_id': b.id, 'type_id': a_type})
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'za dużo' not in html and 'Nie można zatwierdzić przydziału' not in html
    client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'zatwierdzona'


def test_swap_endpoint_success(client, admin, db, setup, make_user, make_order):
    from modules.gift_cards.models import GiftAssignment
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta', quantities=[1, 1])
    _entitled(db, make_user, make_order, bonus, page)
    client.post(f'{BASE}/{c.id}/rozdziel')
    a = GiftAssignment.query.one()
    other = next(t.id for t in c.card_types if t.id != a.card_type_id)
    resp = client.post(f'{BASE}/{c.id}/zamien', json={'assignment_id': a.id, 'type_id': other})
    assert resp.get_json() == {'success': True}
    db.session.refresh(a)
    assert a.card_type_id == other


def _second_page(db, make_user):
    from modules.offers.models import OfferPage
    p = OfferPage(name='Druga', token=OfferPage.generate_token(), status='active',
                  created_by=make_user(role='admin').id)
    db.session.add(p)
    db.session.commit()
    return p


def _page(db, make_user, name):
    from modules.offers.models import OfferPage
    p = OfferPage(name=name, token=OfferPage.generate_token(), status='active',
                  created_by=make_user(role='admin').id)
    db.session.add(p)
    db.session.commit()
    return p


def test_form_lists_only_pages_with_gratis(client, admin, db, setup, make_user, make_order, make_product):
    bonus, page = setup                                   # strona z gratisem ustawionym w secie
    z_zamowien = _page(db, make_user, 'Strona z recznym gratisem')
    _entitled(db, make_user, make_order, make_product(name='Inny gratis'), z_zamowien)
    bez = _page(db, make_user, 'Strona bez gratisow')
    from modules.orders.models import OrderItem
    o = make_order(make_user(), offer_page_id=bez.id)
    db.session.add(OrderItem(order_id=o.id, product_id=make_product().id, quantity=1, price=10, total=10,
                             is_bonus=False))
    db.session.commit()

    html = client.get(BASE + '/nowa').get_data(as_text=True)
    gratis_block = html.split('data-gc-kind="gratis"')[1].split('data-gc-kind="zakup"')[0]
    assert f'type="checkbox" name="offer_page_ids" value="{page.id}"' in gratis_block
    assert 'Strona z recznym gratisem' in gratis_block
    assert 'Strona bez gratisow' not in gratis_block


def test_edit_form_keeps_already_selected_page_without_gratis(client, admin, db, setup, make_user):
    bonus, page = setup
    bez = _page(db, make_user, 'Wybrana bez gratisow')
    c = _campaign(db, bonus, bez)
    html = client.get(f'{BASE}/{c.id}/edytuj').get_data(as_text=True)
    assert 'Wybrana bez gratisow' in html


def _edit_pages(client, c, bonus, page_ids):
    return client.post(f'{BASE}/{c.id}/edytuj', data={
        'name': 'Akcja', 'offer_page_ids': page_ids, 'bonus_product_ids': [bonus.id],
        'type_name': ['Typ A', 'Typ B'], 'type_existing_image': ['', '']})


def test_edit_draft_keeps_same_page_and_adds_second(client, admin, db, setup, make_user):
    bonus, page = setup
    c = _campaign(db, bonus, page)
    second = _second_page(db, make_user)
    resp = _edit_pages(client, c, bonus, [page.id, second.id])
    assert resp.status_code == 302
    db.session.refresh(c)
    assert sorted(c.offer_page_ids) == sorted([page.id, second.id])


def test_edit_draft_removes_a_page(client, admin, db, setup, make_user):
    bonus, page = setup
    c = _campaign(db, bonus, page)
    second = _second_page(db, make_user)
    _edit_pages(client, c, bonus, [page.id, second.id])
    resp = _edit_pages(client, c, bonus, [second.id])
    assert resp.status_code == 302
    db.session.refresh(c)
    assert c.offer_page_ids == [second.id]


# ---- Strażnik zatwierdzenia (I1) ----

def _distributed(client, db, bonus, page, make_user, make_order, qty=1):
    c = _campaign(db, bonus, page, status='zamknieta', quantities=[2, 2])
    u, item = _entitled(db, make_user, make_order, bonus, page, qty=qty)
    other, _ = _entitled(db, make_user, make_order, bonus, page)
    client.post(f'{BASE}/{c.id}/rozdziel')
    return c, u, item


def test_cancelled_order_after_distribute_banner_and_approve_blocked(client, admin, db, setup, make_user,
                                                                    make_order, maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    item.order.status = 'anulowane'; db.session.commit()
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Nie można zatwierdzić przydziału' in html
    assert f'{u.full_name} — nie ma już uprawnień do kart' in html
    # Osoba bez uprawnień nadal widnieje w tabeli razem ze swoją kartą.
    assert html.count('bez uprawnień') == 1 and html.count('data-assignment-id') == 2
    assert 'disabled>Zatwierdź i wyślij maile' in html and 'disabled>Zatwierdź bez maili' in html
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'rozdzielona' and outbox == []
    with client.session_transaction() as sess:
        assert any('rozdziel karty ponownie' in m for _, m in sess['_flashes'])
    # Ponowny rozdział naprawia sytuację.
    client.post(f'{BASE}/{c.id}/rozdziel')
    assert 'Nie można zatwierdzić przydziału' not in client.get(f'{BASE}/{c.id}').get_data(as_text=True)


def test_quantity_lowered_after_distribute_blocks_approve(client, admin, db, setup, make_user, make_order,
                                                          maile_synchronicznie):
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order, qty=2)
    item.quantity = 1; db.session.commit()
    assert 'zmieniła się ilość gratisu (2 → 1)' in client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'rozdzielona'


# ---- Publikacja i zatwierdzenie tylko raz (M1, M2) ----

def test_publish_requires_race_at(client, admin, db, setup, make_user, make_order, maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c = _campaign(db, bonus, page, race=False)
    _entitled(db, make_user, make_order, bonus, page)
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/publikuj')
    assert db.session.get(GiftCampaign, c.id).status == 'szkic' and outbox == []
    with client.session_transaction() as sess:
        assert ('error', 'Ustaw datę i godzinę startu zgłoszeń przed publikacją.') in sess['_flashes']


def _stale_campaign(monkeypatch, db, new_status):
    """Symuluje drugie, równoczesne kliknięcie: obiekt akcji ma stary status, w bazie jest już nowy."""
    from sqlalchemy import text
    import modules.gift_cards.routes_admin as routes
    real = routes._get_campaign

    def stale(cid):
        campaign = real(cid)
        _ = campaign.status  # załadowany stary status
        db.session.execute(text('UPDATE gift_campaigns SET status = :s WHERE id = :id'),
                           {'s': new_status, 'id': cid})
        return campaign

    monkeypatch.setattr(routes, '_get_campaign', stale)


def test_second_publish_sends_no_extra_mails(client, admin, db, setup, make_user, make_order,
                                             maile_synchronicznie, monkeypatch):
    from extensions import mail
    bonus, page = setup
    c = _campaign(db, bonus, page)
    _entitled(db, make_user, make_order, bonus, page)
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/publikuj')
        client.post(f'{BASE}/{c.id}/publikuj')
    assert len(outbox) == 1
    # Równoczesne kliknięcie: status już zmieniony w bazie -> żadnych maili.
    c2 = _campaign(db, bonus, page)
    _stale_campaign(monkeypatch, db, 'otwarta')
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c2.id}/publikuj')
    assert outbox == []
    with client.session_transaction() as sess:
        assert ('error', 'Akcja została już opublikowana.') in sess['_flashes']


def test_concurrent_approve_sends_no_extra_mails(client, admin, db, setup, make_user, make_order,
                                                 maile_synchronicznie, monkeypatch):
    from extensions import mail
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    _stale_campaign(monkeypatch, db, 'zatwierdzona')
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz')
    assert outbox == []
    with client.session_transaction() as sess:
        assert ('error', 'Ta akcja została już zatwierdzona.') in sess['_flashes']


# ---- Grafiki rodzajów: tylko własne pliki akcji (I5) ----

@pytest.fixture
def static_tmp(app, tmp_path, monkeypatch):
    """Podmiana katalogu aplikacji na tymczasowy — testy nie dotykają prawdziwego static/."""
    monkeypatch.setattr(app, 'root_path', str(tmp_path))
    uploads = tmp_path / 'static' / 'uploads' / 'gift_cards' / 'compressed'
    uploads.mkdir(parents=True)
    secret = tmp_path / 'static' / 'sekret.txt'
    secret.write_text('nie ruszac')
    outside = tmp_path / 'poza.txt'
    outside.write_text('nie ruszac')
    return uploads, secret, outside


def test_crafted_existing_image_is_ignored(client, admin, db, setup, static_tmp):
    from modules.gift_cards.models import GiftCardType
    uploads, secret, outside = static_tmp
    bonus, page = setup
    c = _campaign(db, bonus, page)
    resp = client.post(f'{BASE}/{c.id}/edytuj', data={
        'name': 'Akcja', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': ['Typ A', 'Typ B'],
        'type_existing_image': ['uploads/gift_cards/../sekret.txt', '../poza.txt']})
    assert resp.status_code == 302
    assert [t.image_path for t in GiftCardType.query.filter_by(campaign_id=c.id)] == [None, None]
    assert secret.exists() and outside.exists()


def test_existing_image_of_this_campaign_is_kept(client, admin, db, setup, static_tmp):
    from modules.gift_cards.models import GiftCardType
    uploads, _, _ = static_tmp
    (uploads / 'a.png').write_bytes(b'x')
    bonus, page = setup
    c = _campaign(db, bonus, page)
    c.card_types[0].image_path = 'uploads/gift_cards/compressed/a.png'
    db.session.commit()
    client.post(f'{BASE}/{c.id}/edytuj', data={
        'name': 'Akcja', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': ['Typ A', 'Typ B'],
        'type_existing_image': ['uploads/gift_cards/compressed/a.png', '']})
    paths = [t.image_path for t in GiftCardType.query.filter_by(campaign_id=c.id).order_by(GiftCardType.sort_order)]
    assert paths == ['uploads/gift_cards/compressed/a.png', None]
    assert (uploads / 'a.png').exists()


def test_delete_type_image_only_inside_uploads(app, static_tmp):
    from modules.gift_cards.routes_admin import _delete_type_image
    uploads, secret, outside = static_tmp
    (uploads / 'b.png').write_bytes(b'x')
    with app.app_context():
        _delete_type_image('uploads/gift_cards/../sekret.txt')
        _delete_type_image('uploads/gift_cards/../../../poza.txt')
        _delete_type_image('../poza.txt')
        _delete_type_image('uploads/gift_cards/compressed/b.png')
    assert secret.exists() and outside.exists()
    assert not (uploads / 'b.png').exists()


# ---- Plik Excel z rozdziału ----

def _excel(client, cid):
    from io import BytesIO
    from openpyxl import load_workbook
    resp = client.get(f'{BASE}/{cid}/excel')
    assert resp.status_code == 200
    assert 'spreadsheetml' in resp.headers['Content-Type']
    assert '.xlsx' in resp.headers['Content-Disposition']
    return load_workbook(BytesIO(resp.data))


def _cells(ws):
    return [[c for c in row] for row in ws.iter_rows(values_only=True)]


def test_excel_has_clients_and_summary(client, admin, db, setup, make_user, make_order):
    bonus, page = setup
    c, u, _ = _distributed(client, db, bonus, page, make_user, make_order, qty=2)
    u.first_name, u.last_name = 'Ola', 'Nowak'
    db.session.commit()
    wb = _excel(client, c.id)
    assert wb.sheetnames == ['Klientki', 'Podsumowanie']

    rows = _cells(wb['Klientki'])
    flat = [v for row in rows for v in row if v is not None]
    assert 'Ola Nowak' in flat
    assert u.email not in flat  # bez maili klientek
    assert 'E-mail' not in flat
    header = next(row for row in rows if row and row[0] == 'Miejsce')
    assert 'Typ A' in header and 'Typ B' in header
    user_row = next(row for row in rows if 'Ola Nowak' in row)
    # 2 karty przydzielone, rozpisane na rodzaje
    assert user_row[header.index('Kart')] == 2
    per_type = sum(user_row[header.index(t)] or 0 for t in ('Typ A', 'Typ B'))
    assert per_type == 2

    summary = _cells(wb['Podsumowanie'])
    type_a = next(row for row in summary if row and row[0] == 'Typ A')
    type_b = next(row for row in summary if row and row[0] == 'Typ B')
    assert type_a[1] + type_b[1] == 3  # 2 + 1 karta drugiej osoby
    assert type_a[2] == 2 and type_b[2] == 2  # wpisane ilości


def test_excel_blocked_in_draft(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='szkic')
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert f'{BASE}/{c.id}/excel' not in html
    assert client.get(f'{BASE}/{c.id}/excel').status_code == 302


def test_excel_available_when_open_without_assignments(client, admin, db, setup, make_user, make_order):
    import json
    from modules.gift_cards.models import GiftParticipant
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta', types=('San', 'Yunho'))
    u, _ = _entitled(db, make_user, make_order, bonus, page, qty=2)
    u.first_name, u.last_name = 'Ola', 'Nowak'
    san, yunho = c.card_types
    db.session.add(GiftParticipant(campaign_id=c.id, user_id=u.id, ranking_json=json.dumps([yunho.id, san.id]),
                                   notes='Proszę o Yunho'))
    db.session.commit()
    assert f'{BASE}/{c.id}/excel' in client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    rows = _cells(_excel(client, c.id)['Klientki'])
    header = next(row for row in rows if row and row[0] == 'Miejsce')
    assert header.index('Ranking') == header.index('Kart') + 1
    user_row = next(row for row in rows if 'Ola Nowak' in row)
    assert user_row[header.index('Ranking')] == '1. Yunho, 2. San'
    assert user_row[header.index('Kart')] == 2  # ile kart się należy — potrzebne przy rozdziale ręcznym
    assert user_row[header.index('Przydzielone karty')] in (None, '')
    assert user_row[header.index('Uwagi klientki')] == 'Proszę o Yunho'


def test_excel_filename_prefix_by_kind(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta')
    assert 'filename=gratisy_' in client.get(f'{BASE}/{c.id}/excel').headers['Content-Disposition']
    c.kind = 'zakup'; db.session.commit()
    assert 'filename=karty_' in client.get(f'{BASE}/{c.id}/excel').headers['Content-Disposition']


def test_excel_requires_admin(client, login, make_user, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='rozdzielona')
    login(make_user(role='client'))
    resp = client.get(f'{BASE}/{c.id}/excel')
    assert resp.status_code in (302, 403)


# ---- Pule: kilka gratisów w jednej akcji ----

def _post_two_pools(client, page, b50, b100, names, q50, q100, url=None):
    return client.post(url or BASE + '/nowa', data={
        'name': 'Aniteez', 'offer_page_ids': [page.id], 'bonus_product_ids': [b50.id, b100.id],
        'type_name': names, 'type_existing_image': [''] * len(names),
        f'type_quantity_{b50.id}': q50, f'type_quantity_{b100.id}': q100})


def test_create_with_two_pools_saves_quantities_per_pool(client, admin, db, setup, make_product):
    from modules.gift_cards.models import GiftCampaign
    b50, page = setup
    b100 = make_product(name='Benefit 100k')
    resp = _post_two_pools(client, page, b50, b100, ['San', 'Yunho'], ['15', '7'], ['6', ''])
    assert resp.status_code == 302
    c = GiftCampaign.query.one()
    assert c.bonus_product_ids == [b50.id, b100.id]
    p50, p100 = c.pools
    san, yunho = c.card_types
    stock = c.stock_map()
    assert (stock[(p50.id, san.id)], stock[(p50.id, yunho.id)]) == (15, 7)
    assert (stock[(p100.id, san.id)], stock[(p100.id, yunho.id)]) == (6, None)
    html = client.get(f'{BASE}/{c.id}/edytuj').get_data(as_text=True)
    assert f'name="type_quantity_{b100.id}"' in html and 'Benefit 100k' in html


def test_edit_draft_dropping_pool_keeps_other_pool_quantities(client, admin, db, setup, make_product):
    from modules.gift_cards.models import GiftCampaign
    b50, page = setup
    b100 = make_product(name='Benefit 100k')
    _post_two_pools(client, page, b50, b100, ['San'], ['15'], ['6'])
    c = GiftCampaign.query.one()
    client.post(f'{BASE}/{c.id}/edytuj', data={
        'name': 'Aniteez', 'offer_page_ids': [page.id], 'bonus_product_ids': [b50.id],
        'type_name': ['San'], 'type_existing_image': [''], f'type_quantity_{b50.id}': ['15']})
    db.session.expire_all()
    c = db.session.get(GiftCampaign, c.id)
    assert c.bonus_product_ids == [b50.id]
    assert list(c.stock_map().values()) == [15]


def test_quantities_grid_saves_each_pool(client, admin, db, setup, make_product):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='zamknieta')
    p100 = add_pool(db, c, make_product(name='Benefit 100k'))
    p50 = c.pools[0]
    t1, t2 = c.card_types
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert f'name="quantity_{p100.id}_{t2.id}"' in html
    client.post(f'{BASE}/{c.id}/ilosci', data={
        f'quantity_{p50.id}_{t1.id}': '3', f'quantity_{p50.id}_{t2.id}': '4',
        f'quantity_{p100.id}_{t1.id}': '1', f'quantity_{p100.id}_{t2.id}': '0'})
    db.session.expire_all()
    assert c.stock_map() == {(p50.id, t1.id): 3, (p50.id, t2.id): 4, (p100.id, t1.id): 1, (p100.id, t2.id): 0}


def test_detail_and_excel_show_pools_and_client_notes(client, admin, db, setup, make_user, make_order,
                                                      make_product):
    from modules.gift_cards.models import GiftParticipant
    from modules.orders.models import OrderItem
    b50, page = setup
    c = _campaign(db, b50, page, status='zamknieta', types=('San', 'Yunho'), quantities=[2, 2])
    b100 = make_product(name='Benefit 100k')
    p100 = add_pool(db, c, b100)
    set_stock(db, p100, {t: 1 for t in c.card_types})
    u, item = _entitled(db, make_user, make_order, b50, page)
    u.first_name, u.last_name = 'Ola', 'Nowak'
    db.session.add(OrderItem(order_id=item.order_id, product_id=b100.id, quantity=1, price=0, total=0,
                             is_bonus=True))
    db.session.add(GiftParticipant(campaign_id=c.id, user_id=u.id, notes='Proszę bez Yunho'))
    db.session.commit()
    client.post(f'{BASE}/{c.id}/rozdziel')

    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Proszę bez Yunho' in html
    assert 'gc-pool-tag' in html and 'Benefit 100k' in html

    wb = _excel(client, c.id)
    rows = _cells(wb['Klientki'])
    header = next(row for row in rows if row and row[0] == 'Miejsce')
    assert 'San — Benefit 100k' in header and 'Uwagi klientki' in header
    ola = next(row for row in rows if 'Ola Nowak' in row)
    assert ola[header.index('Kart')] == 2
    assert ola[header.index('Uwagi klientki')] == 'Proszę bez Yunho'
    assert 'Benefit 100k:' in ola[header.index('Przydzielone karty')]
    summary = [v for row in _cells(wb['Podsumowanie']) for v in row if v]
    assert 'Benefit 100k' in summary and 'Gratis' in summary


def test_edit_form_ticks_selected_page_and_gratis(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page)
    html = client.get(f'{BASE}/{c.id}/edytuj').get_data(as_text=True)
    assert f'name="offer_page_ids" value="{page.id}" checked' in html
    assert f'name="bonus_product_ids" value="{bonus.id}" checked' in html
    assert 'Ctrl/Cmd' not in html


# ---- Zatwierdzenie bez maili i zakończenie bez rozdziału ----

def test_approve_without_mails_sends_nothing_and_hides(client, admin, db, setup, make_user, make_order,
                                                       maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz', data={'bez_maili': '1'})
    c = db.session.get(GiftCampaign, c.id)
    assert c.status == 'zatwierdzona' and c.results_hidden is True
    assert len(outbox) == 0


def test_approve_with_mails_unchanged(client, admin, db, setup, make_user, make_order, maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz')
    c = db.session.get(GiftCampaign, c.id)
    assert c.status == 'zatwierdzona' and c.results_hidden is False
    assert len(outbox) == 2


def test_revert_clears_hidden_then_approve_with_mails_sends(client, admin, db, setup, make_user, make_order,
                                                            maile_synchronicznie):
    from extensions import mail
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    client.post(f'{BASE}/{c.id}/zatwierdz', data={'bez_maili': '1'})
    client.post(f'{BASE}/{c.id}/cofnij')
    assert db.session.get(GiftCampaign, c.id).results_hidden is False
    with mail.record_messages() as outbox:
        client.post(f'{BASE}/{c.id}/zatwierdz')
    assert db.session.get(GiftCampaign, c.id).status == 'zatwierdzona'
    assert len(outbox) == 2


def test_finish_manual_only_from_closed(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta')
    client.post(f'{BASE}/{c.id}/zakoncz')
    assert db.session.get(GiftCampaign, c.id).status == 'otwarta'
    client.post(f'{BASE}/{c.id}/zamknij')
    client.post(f'{BASE}/{c.id}/zakoncz')
    assert db.session.get(GiftCampaign, c.id).status == 'zakonczona'
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Zakończona (rozdział ręczny)' in html and 'Wznów' in html
    client.post(f'{BASE}/{c.id}/wznow')
    assert db.session.get(GiftCampaign, c.id).status == 'zamknieta'


def test_detail_shows_both_approve_buttons_and_finish_button(client, admin, db, setup, make_user, make_order):
    bonus, page = setup
    closed = _campaign(db, bonus, page, status='zamknieta')
    assert 'Zakończ bez rozdziału' in client.get(f'{BASE}/{closed.id}').get_data(as_text=True)
    c, u, item = _distributed(client, db, bonus, page, make_user, make_order)
    html = client.get(f'{BASE}/{c.id}').get_data(as_text=True)
    assert 'Zatwierdź i wyślij maile' in html and 'Zatwierdź bez maili' in html
    assert 'name="bez_maili"' in html


# ---- Rodzaj akcji w formularzu ----

def _regular_purchase(db, make_user, make_order, product, page, qty=1):
    from modules.orders.models import OrderItem
    o = make_order(make_user(), offer_page_id=page.id)
    db.session.add(OrderItem(order_id=o.id, product_id=product.id, quantity=qty, price=10, total=10 * qty,
                             is_bonus=False))
    db.session.commit()


def test_form_saves_purchase_kind_and_products(client, admin, db, setup, make_product):
    from modules.gift_cards.models import GiftCampaign
    _, page = setup
    pc = make_product(name='Trading PC')
    client.post(BASE + '/nowa', data={
        'name': 'Trading', 'kind': 'zakup', 'offer_page_ids': [page.id], 'bonus_product_ids': [pc.id],
        'type_name': ['San'], 'type_existing_image': [''], f'type_quantity_{pc.id}': ['']})
    c = GiftCampaign.query.filter_by(name='Trading').one()
    assert c.kind == 'zakup' and c.bonus_product_ids == [pc.id]


def test_kind_ignored_after_publish(client, admin, db, setup):
    bonus, page = setup
    c = _campaign(db, bonus, page, status='otwarta')
    client.post(f'{BASE}/{c.id}/edytuj', data={'name': 'Nowa nazwa', 'kind': 'zakup'})
    db.session.refresh(c)
    assert c.name == 'Nowa nazwa' and c.kind == 'gratis'


def test_purchase_product_list_contains_regular_bought_products(client, admin, db, setup, make_user,
                                                                make_order, make_product):
    _, page = setup
    pc = make_product(name='Trading PC')
    _regular_purchase(db, make_user, make_order, pc, page)
    html = client.get(BASE + '/nowa').get_data(as_text=True)
    purchase_block = html.split('data-gc-kind="zakup"')[1]
    assert 'Trading PC' in purchase_block
    assert 'Szukaj produktu' in purchase_block


def test_invalid_kind_falls_back_to_gratis(client, admin, db, setup):
    from modules.gift_cards.models import GiftCampaign
    bonus, page = setup
    client.post(BASE + '/nowa', data={
        'name': 'Dziwna', 'kind': 'cokolwiek', 'offer_page_ids': [page.id], 'bonus_product_ids': [bonus.id],
        'type_name': ['San'], 'type_existing_image': ['']})
    assert GiftCampaign.query.filter_by(name='Dziwna').one().kind == 'gratis'


def test_edit_purchase_draft_shows_purchase_block_selected(client, admin, db, setup, make_product):
    _, page = setup
    pc = make_product(name='Trading PC')
    from modules.gift_cards.models import GiftCampaign, GiftCampaignPage
    c = GiftCampaign(name='T', kind='zakup'); db.session.add(c); db.session.commit()
    db.session.add(GiftCampaignPage(campaign_id=c.id, offer_page_id=page.id)); db.session.commit()
    add_pool(db, c, pc)
    html = client.get(f'{BASE}/{c.id}/edytuj').get_data(as_text=True)
    assert 'name="kind" value="zakup" checked' in html
    purchase_block = html.split('data-gc-kind="zakup"')[1]
    assert f'name="bonus_product_ids" value="{pc.id}" checked' in purchase_block
