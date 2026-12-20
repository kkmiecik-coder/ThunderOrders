"""Lista osób, które kupiły pełny set — osobno pod macierzą setów.

20.12.2026 Karolina: w podsumowaniu strony sprzedażowej chce widzieć, kto wziął
pełny set. Nie w samej macierzy, bo wcześniej komplet liczony jako członek
psuł liczenie setów (patrz test_set_komplet_w_grupie.py).
"""
import pytest


@pytest.fixture
def strona_z_setem(db, make_user, make_product, make_order):
    from modules.offers.models import OfferPage, OfferSection, OfferSetItem
    from modules.orders.models import OrderItem
    from modules.products.models import VariantGroup

    autor = make_user(role='admin', email='autor-ps@example.com', profile_completed=True)
    czlonek = make_product(name='GH6 - Hongjoong', sale_price=50)
    ot8 = make_product(name='GH6 - OT8', sale_price=380)
    grupa = VariantGroup(name='GH6 karty')
    db.session.add(grupa)
    db.session.flush()
    grupa.products.append(czlonek)

    page = OfferPage(name='GH6 pełne sety', token=OfferPage.generate_token(),
                     status='ended', is_fully_closed=True,
                     page_type='exclusive', created_by=autor.id)
    db.session.add(page)
    db.session.flush()
    sekcja = OfferSection(offer_page_id=page.id, section_type='set', sort_order=0,
                          set_name='GH6 set', set_product_id=ot8.id, set_max_sets=5)
    db.session.add(sekcja)
    db.session.flush()
    db.session.add(OfferSetItem(section_id=sekcja.id, variant_group_id=grupa.id,
                                quantity_per_set=1, sort_order=0))

    def zamow(klientka, produkt, ilosc, status='oczekujace'):
        o = make_order(klientka, offer_page_id=page.id, status=status)
        db.session.add(OrderItem(order_id=o.id, product_id=produkt.id, quantity=ilosc,
                                 price=produkt.sale_price, total=produkt.sale_price * ilosc,
                                 is_full_set=(produkt is ot8)))

    anna = make_user(email='anna-ps@example.com', first_name='Anna', last_name='Pełnosetowa')
    ola = make_user(email='ola-ps@example.com', first_name='Ola', last_name='Dwusetowa')
    karta = make_user(email='karta-ps@example.com', first_name='Kasia', last_name='Tylkokarta')
    anulowana = make_user(email='anul-ps@example.com', first_name='Ewa', last_name='Anulowana')
    zamow(anna, ot8, 1)
    zamow(ola, ot8, 2)
    zamow(karta, czlonek, 1)
    zamow(anulowana, ot8, 1, status='anulowane')
    db.session.commit()
    return page, autor


def _lista_pelnych_setow(html):
    start = html.index('class="full-set-buyers"')
    return html[start:html.index('</div>', start)]


def test_podsumowanie_pokazuje_kto_kupil_pelny_set(client, login, strona_z_setem):
    page, autor = strona_z_setem
    login(autor)

    resp = client.get(f'/admin/offers/{page.id}/summary')
    assert resp.status_code == 200
    lista = _lista_pelnych_setow(resp.data.decode())

    assert 'Kupiły pełny set:' in lista
    assert 'Anna Pełnosetowa' in lista
    assert 'Ola Dwusetowa' in lista and '×2' in lista
    assert 'Tylkokarta' not in lista       # kupiła samą kartę członka
    assert 'Anulowana' not in lista        # zamówienie anulowane


def test_podglad_na_zywo_pokazuje_kto_kupil_pelny_set(client, db, login, strona_z_setem):
    page, autor = strona_z_setem
    page.status = 'active'
    page.is_fully_closed = False      # podgląd na żywo jest dla stron jeszcze otwartych
    db.session.commit()
    login(autor)

    resp = client.get(f'/admin/offers/{page.id}/live')
    assert resp.status_code == 200
    lista = _lista_pelnych_setow(resp.data.decode())
    assert 'Anna Pełnosetowa' in lista
    assert 'Ola Dwusetowa' in lista
    assert 'Tylkokarta' not in lista


def test_bez_pelnych_setow_nie_ma_pustej_listy(client, db, login, strona_z_setem):
    from modules.orders.models import Order, OrderItem

    page, autor = strona_z_setem
    login(autor)
    OrderItem.query.filter(OrderItem.is_full_set == True).delete()
    db.session.commit()

    html = client.get(f'/admin/offers/{page.id}/summary').data.decode()
    assert 'class="full-set-buyers"' not in html
