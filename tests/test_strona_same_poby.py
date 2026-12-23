"""Kratka „sprzedaż samych POB-ów” w ustawieniach strony exclusive."""


def _strona(db, make_user, page_type='exclusive', pob_only=False):
    from modules.offers.models import OfferPage
    autor = make_user(role='admin')
    strona = OfferPage(name='Drop', token=OfferPage.generate_token(), status='draft',
                       page_type=page_type, created_by=autor.id, pob_only=pob_only)
    db.session.add(strona)
    db.session.commit()
    return strona


def test_nowa_strona_domyslnie_nie_jest_z_pobow(db, make_user):
    assert _strona(db, make_user).pob_only is False


def test_zapis_wlacza_i_wylacza_same_poby(db, client, login, make_user):
    strona = _strona(db, make_user)
    login(make_user(role='admin', email='admin-pob-zapis@example.com', profile_completed=True))

    odp = client.post(f'/admin/offers/{strona.id}/save', json={'pob_only': True})
    assert odp.status_code == 200, odp.get_json()
    db.session.refresh(strona)
    assert strona.pob_only is True

    client.post(f'/admin/offers/{strona.id}/save', json={'pob_only': False})
    db.session.refresh(strona)
    assert strona.pob_only is False


def test_zapis_bez_pola_nie_zmienia_ustawienia(db, client, login, make_user):
    strona = _strona(db, make_user, pob_only=True)
    login(make_user(role='admin', email='admin-pob-auto@example.com', profile_completed=True))

    client.post(f'/admin/offers/{strona.id}/save', json={'name': 'Nowa nazwa'})
    db.session.refresh(strona)
    assert strona.pob_only is True


def test_preorder_nie_moze_byc_z_samych_pobow(db, client, login, make_user):
    strona = _strona(db, make_user, page_type='preorder')
    login(make_user(role='admin', email='admin-pob-pre@example.com', profile_completed=True))

    client.post(f'/admin/offers/{strona.id}/save', json={'pob_only': True})
    db.session.refresh(strona)
    assert strona.pob_only is False


def test_kratka_w_edycji_tylko_dla_exclusive(db, client, login, make_user):
    exc = _strona(db, make_user)
    pre = _strona(db, make_user, page_type='preorder')
    login(make_user(role='admin', email='admin-pob-edit@example.com', profile_completed=True))

    assert 'id="pobOnlyToggle"' in client.get(f'/admin/offers/{exc.id}/edit').get_data(as_text=True)
    assert 'id="pobOnlyToggle"' not in client.get(f'/admin/offers/{pre.id}/edit').get_data(as_text=True)


# --- Przełącznik na podsumowaniu (zamknięte strony nie mają przycisku „Edytuj”) ---

def _zamknieta(db, make_user, page_type='exclusive'):
    strona = _strona(db, make_user, page_type=page_type)
    strona.status = 'ended'
    strona.is_fully_closed = True
    db.session.commit()
    return strona


def test_przelacznik_na_podsumowaniu_exclusive(db, client, login, make_user):
    strona = _zamknieta(db, make_user)
    login(make_user(role='admin', email='admin-pob-sum@example.com', profile_completed=True))

    html = client.get(f'/admin/offers/{strona.id}/summary').get_data(as_text=True)
    assert 'id="pobOnlySummaryToggle"' in html


def test_brak_przelacznika_na_podsumowaniu_preorderu(db, client, login, make_user):
    strona = _zamknieta(db, make_user, page_type='preorder')
    login(make_user(role='admin', email='admin-pob-sum2@example.com', profile_completed=True))

    html = client.get(f'/admin/offers/{strona.id}/summary').get_data(as_text=True)
    assert 'id="pobOnlySummaryToggle"' not in html


def test_endpoint_ustawia_same_poby_na_zamknietej_stronie(db, client, login, make_user):
    strona = _zamknieta(db, make_user)
    login(make_user(role='admin', email='admin-pob-end@example.com', profile_completed=True))

    odp = client.post(f'/admin/offers/{strona.id}/pob-only', json={'pob_only': True})
    assert odp.status_code == 200, odp.get_json()
    assert odp.get_json()['pob_only'] is True
    db.session.refresh(strona)
    assert strona.pob_only is True

    client.post(f'/admin/offers/{strona.id}/pob-only', json={'pob_only': False})
    db.session.refresh(strona)
    assert strona.pob_only is False


def test_endpoint_odrzuca_preorder(db, client, login, make_user):
    strona = _zamknieta(db, make_user, page_type='preorder')
    login(make_user(role='admin', email='admin-pob-end2@example.com', profile_completed=True))

    odp = client.post(f'/admin/offers/{strona.id}/pob-only', json={'pob_only': True})
    assert odp.status_code == 400
    db.session.refresh(strona)
    assert strona.pob_only is False


def test_endpoint_tylko_dla_admina(db, client, login, make_user):
    strona = _zamknieta(db, make_user)
    login(make_user(role='mod', email='mod-pob@example.com', profile_completed=True))

    odp = client.post(f'/admin/offers/{strona.id}/pob-only', json={'pob_only': True})
    assert odp.status_code in (302, 403)
    db.session.refresh(strona)
    assert strona.pob_only is False
