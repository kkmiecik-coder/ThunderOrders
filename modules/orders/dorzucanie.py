"""Ręczne dorzucenie zamówienia klientki do jej istniejącego zlecenia wysyłki (paczki).

Spec: docs/superpowers/specs/2026-12-27-wms-dorzuc-zamowienie-design.md

Klientka złożyła zlecenie, a potem doszło jej kolejne zamówienie — admin dopina je
w WMS-ie tak, jakby klientka sama zaznaczyła je w formularzu. Reguły dopuszczenia
zamówienia są TE SAME co w formularzu klientki (shipping_service): dozwolony status,
bramki cła, brak innego zlecenia. Nie kopiujemy ich — pytamy te same funkcje.

Funkcje NIE commitują — robi to trasa, żeby całość była jedną transakcją.
"""
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from extensions import db
from modules.orders.models import Order, ShippingRequestOrder
from utils.timeutil import utcnow

# Zamówienia, których nie ma sensu proponować: już pojechały albo są zamknięte.
ZAMKNIETE_STATUSY = ('anulowane', 'do_zwrotu', 'zwrocone', 'czesciowo_zwrocone',
                     'wyslane', 'dostarczone')

# Zlecenia, do których nic już nie dorzucimy — karton wyjechał albo zlecenie nie żyje.
ZLECENIE_ZAMKNIETE = {
    'wyslane': 'Paczka jest już wysłana — nie można nic do niej dorzucić.',
    'dostarczone': 'Paczka jest już dostarczona — nie można nic do niej dorzucić.',
    'anulowane': 'Zlecenie jest anulowane — nie można nic do niego dorzucić.',
}


class DorzucanieError(Exception):
    """Dorzucenie niemożliwe — komunikat po polsku, do pokazania adminowi."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


@dataclass
class WynikDorzucenia:
    paczka: object               # zlecenie, przy którym wisi junction (zbiorcze albo zwykłe)
    zlecenie_klientki: object    # zlecenie klientki: źródłowe w zbiorczej, inaczej = paczka
    sesje: list = field(default_factory=list)   # otwarte sesje WMS, do których doszło


def _paczka_i_zrodla(sr):
    """(paczka, zlecenia klientek) dla zlecenia, w którym kliknięto „Dorzuć”.

    Paczka zbiorcza trzyma wiersze junction za uczestników (ślad source_request_id),
    więc dorzucone zamówienie musi zawisnąć przy NIEJ i wskazać zlecenie źródłowe
    swojej klientki — dokładnie tak, jak robi to scalanie (consolidation.py).
    - zwykłe zlecenie: (sr, [sr])
    - zlecenie źródłowe w paczce: (paczka zbiorcza, [sr]) — tylko jego właścicielka
    - paczka zbiorcza: (sr, źródła w kolejności uczestników — wiodące pierwsze)
    """
    if sr.is_consolidated_source and sr.consolidated_into:
        return sr.consolidated_into, [sr]
    if sr.is_consolidation:
        return sr, [u['source_request'] for u in sr.consolidation_participants]
    return sr, [sr]


def blokada_zlecenia(sr):
    """Powód, dla którego do zlecenia nie da się nic dorzucić, albo None."""
    paczka, zrodla = _paczka_i_zrodla(sr)
    if paczka.status in ZLECENIE_ZAMKNIETE:
        return ZLECENIE_ZAMKNIETE[paczka.status]
    if not any(z.user_id for z in zrodla):
        return 'Zlecenie nie ma przypisanej klientki.'
    return None


def _powod_niegotowosci(order):
    """Dlaczego tego zamówienia nie da się teraz dorzucić (None = można)."""
    from modules.client.shipping_service import allowed_request_statuses

    if order.status not in allowed_request_statuses():
        return (f'Jeszcze nie w magazynie do wysyłki '
                f'(status: {order.status_display_name}).')
    if order.is_customs_vat_not_set:
        return 'Cło/VAT jeszcze nieustalone.'
    if not order.is_customs_vat_settled:
        return 'Cło/VAT nieopłacone.'
    return None


def _w_jakims_zleceniu(order):
    return db.session.query(ShippingRequestOrder.id).filter(
        ShippingRequestOrder.order_id == order.id).first() is not None


def _kandydaci_klientki(user_id):
    """Niezamknięte zamówienia klientki, które nie leżą w żadnym zleceniu."""
    w_zleceniach = db.session.query(ShippingRequestOrder.order_id).filter(
        ShippingRequestOrder.order_id == Order.id).exists()
    zamowienia = Order.query.filter(
        Order.user_id == user_id,
        ~Order.status.in_(ZAMKNIETE_STATUSY),
        ~w_zleceniach,
    ).order_by(Order.created_at.desc()).all()

    wynik = []
    for o in zamowienia:
        powod = _powod_niegotowosci(o)
        wynik.append({
            'id': o.id,
            'order_number': o.order_number,
            'status_display_name': o.status_display_name,
            'items_count': o.items_count,
            'total_amount': float(o.total_amount or 0),
            'gotowe': powod is None,
            'powod': powod,
        })
    return wynik


def klientki_do_dorzucenia(sr):
    """Klientki paczki z ich wolnymi zamówieniami — jedna pozycja na OSOBĘ.

    W paczce zbiorczej jedna klientka bywa kilka razy (WYS/202 i WYS/203 tej samej
    osoby) — okienko ma ją pokazać raz, stąd grupowanie po user_id.
    """
    _, zrodla = _paczka_i_zrodla(sr)
    po_klientce = {}
    for z in zrodla:
        if not z.user_id:
            continue
        wpis = po_klientce.get(z.user_id)
        if wpis is None:
            wpis = po_klientce[z.user_id] = {
                'user_id': z.user_id,
                'name': (z.user.full_name if z.user else '') or z.addressee_name or '',
                'zlecenia': [],
            }
        wpis['zlecenia'].append(z.request_number)
    wynik = []
    for wpis in po_klientce.values():
        wpis['zlecenie'] = ', '.join(wpis.pop('zlecenia'))
        wpis['kandydaci'] = _kandydaci_klientki(wpis['user_id'])
        wynik.append(wpis)
    return wynik


def kandydaci_do_dorzucenia(sr):
    """Wolne zamówienia wszystkich klientek paczki (lista płaska)."""
    return [k for wpis in klientki_do_dorzucenia(sr) for k in wpis['kandydaci']]


def odczytaj_doplate(surowa):
    """Kwota dopłaty z pola okienka: puste = 0, przecinek dozwolony, nie ujemna."""
    if surowa in (None, ''):
        return Decimal('0.00')
    try:
        kwota = Decimal(str(surowa).strip().replace(',', '.') or '0').quantize(Decimal('0.01'))
    except Exception:
        raise DorzucanieError(f'Dopłata „{surowa}” nie jest kwotą.')
    if kwota < 0:
        raise DorzucanieError('Dopłata nie może być ujemna.')
    return kwota


def _aktywne_sesje_zlecenia(sr):
    """Otwarte sesje WMS, w których pakuje się to zlecenie."""
    from modules.orders.wms_models import WmsSession, WmsSessionOrder, WmsSessionShippingRequest

    order_ids = [ro.order_id for ro in sr.request_orders]
    przez_zamowienia = db.session.query(WmsSessionOrder.session_id).filter(
        WmsSessionOrder.order_id.in_(order_ids or [-1]))
    przez_zlecenie = db.session.query(WmsSessionShippingRequest.session_id).filter(
        WmsSessionShippingRequest.shipping_request_id == sr.id)
    return WmsSession.query.filter(
        WmsSession.status == 'active',
        db.or_(WmsSession.id.in_(przez_zamowienia), WmsSession.id.in_(przez_zlecenie)),
    ).order_by(WmsSession.id).all()


def _dolacz_do_sesji(sr, order):
    """Dokłada zamówienie do otwartych sesji pakowania zlecenia.

    Tylko „Dostarczone GOM” — ta sama reguła, co przy zakładaniu sesji
    (_validate_orders_for_wms). Zamówienie już spakowane nie ma czego zbierać.
    """
    from modules.orders.wms import WMS_LOCK_TIMEOUT_MINUTES
    from modules.orders.wms_models import WmsSessionOrder

    if order.status != 'dostarczone_gom':
        return []
    now = utcnow()
    if order.wms_locked_at and order.wms_locked_at > now - timedelta(minutes=WMS_LOCK_TIMEOUT_MINUTES):
        return []   # pakuje się już gdzie indziej — nie podbieramy

    sesje = _aktywne_sesje_zlecenia(sr)
    for sesja in sesje:
        # Z bazy, nie z relacji: przy kilku zamówieniach naraz wczytana lista
        # nie widzi wierszy dodanych przed chwilą i kolejność by się powtórzyła.
        ostatni = db.session.query(db.func.max(db.func.coalesce(WmsSessionOrder.sort_order, 0))
                                   ).filter(WmsSessionOrder.session_id == sesja.id).scalar()
        ostatni = -1 if ostatni is None else ostatni
        db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=order.id,
                                       sort_order=ostatni + 1))
    if sesje:
        order.wms_locked_at = now
        order.wms_session_id = sesje[0].id
    return sesje


def _przelicz_status(sr, order):
    """Status zwykłego zlecenia po dorzuceniu — z danych, jak przy powrocie do WMS."""
    from modules.orders.wms_utils import zlecenie_rozliczone

    if sr.status == 'spakowane' and order.status != 'spakowane':
        # W kartonie brakuje nowej rzeczy — paczka wraca do pakowania.
        sr.status = 'oplacone' if zlecenie_rozliczone(sr) else 'czeka_na_oplacenie'
    elif sr.status == 'oplacone' and not zlecenie_rozliczone(sr):
        sr.status = 'czeka_na_oplacenie'
    elif sr.status == 'czeka_na_wycene':
        from modules.orders.routes import przelicz_status_finansowy_zlecenia
        przelicz_status_finansowy_zlecenia(sr)


def _przelicz_status_zbiorczej(paczka, zrodlo, order, doplata):
    """Statusy paczki zbiorczej i zlecenia klientki po dorzuceniu.

    Logistyka jest wspólna (jeden karton), finanse per uczestnik — te same zasady,
    co w consolidation.py i przy zatwierdzaniu wpłat (_sprawdz_oplacenie_konsolidacji).
    """
    from modules.orders.consolidation import (
        STATUSY_LOGISTYCZNE, STATUSY_WYPINAJACE_Z_PACZKI, _uczestnicy_z_bazy,
        propaguj_na_zrodla, status_najmniej_zaawansowany)
    from modules.orders.wms_utils import zlecenie_rozliczone

    if paczka.status == 'spakowane' and order.status != 'spakowane':
        # Karton trzeba otworzyć — jak „Zabierz do WMS” (reopen_orders_for_wms):
        # status z danych, a źródła schodzą razem z paczką.
        paczka.status = 'oplacone' if zlecenie_rozliczone(paczka) else 'czeka_na_oplacenie'
        propaguj_na_zrodla(paczka)

    aktywne = [o for o in zrodlo.display_orders if o.status not in STATUSY_WYPINAJACE_Z_PACZKI]
    rozliczone = bool(aktywne) and all(o.is_domestic_shipping_settled for o in aktywne)
    if zrodlo.status == 'oplacone' and not rozliczone:
        zrodlo.status = 'czeka_na_oplacenie'
    elif zrodlo.status == 'czeka_na_wycene' and doplata > 0:
        zrodlo.status = 'czeka_na_oplacenie'

    if paczka.status not in STATUSY_LOGISTYCZNE:
        paczka.status = status_najmniej_zaawansowany(_uczestnicy_z_bazy(paczka))


def dorzuc_zamowienie(sr, order, doplata=Decimal('0')):
    """Dopina zamówienie do paczki. Zwraca WynikDorzucenia.

    `sr` to zlecenie, w którym kliknięto „Dorzuć” — zwykłe, paczka zbiorcza albo
    zlecenie źródłowe w paczce. Rzuca DorzucanieError, gdy coś się nie nadaje.
    """
    from modules.client.shipping_service import _delivery_method_for

    blokada = blokada_zlecenia(sr)
    if blokada:
        raise DorzucanieError(blokada)
    doplata = odczytaj_doplate(doplata)
    if order is None:
        raise DorzucanieError('Nie wybrano zamówienia.')

    paczka, zrodla = _paczka_i_zrodla(sr)
    zrodlo = next((z for z in zrodla if z.user_id and z.user_id == order.user_id), None)
    if zrodlo is None:
        raise DorzucanieError('To zamówienie nie należy do klientki tej paczki.')
    zbiorcza = paczka is not zrodlo

    if order.status in ZAMKNIETE_STATUSY:
        raise DorzucanieError(f'{order.order_number} jest zamknięte '
                              f'(status: {order.status_display_name}).')
    if _w_jakims_zleceniu(order):
        raise DorzucanieError(f'{order.order_number} jest już w innej paczce.')
    powod = _powod_niegotowosci(order)
    if powod:
        raise DorzucanieError(f'{order.order_number}: {powod}')

    # Przez relację (order=…), żeby order.shipping_request widziało wiersz od razu.
    paczka.request_orders.append(ShippingRequestOrder(
        order=order, source_request_id=zrodlo.id if zbiorcza else None))
    db.session.flush()

    dm = _delivery_method_for(paczka)
    if dm and not order.delivery_method:
        order.delivery_method = dm

    if doplata > 0:
        order.shipping_cost = doplata
    # Snapshot kwoty tylko tam, gdzie już był (paczka zbiorcza ma NULL — patrz
    # display_shipping_cost); przy dopłacie zakładamy go zleceniu klientki.
    for z in {paczka, zrodlo}:
        if z.total_shipping_cost is not None or (doplata > 0 and z is zrodlo):
            z.total_shipping_cost = z.calculated_shipping_cost

    if zbiorcza:
        _przelicz_status_zbiorczej(paczka, zrodlo, order, doplata)
    else:
        _przelicz_status(paczka, order)
    return WynikDorzucenia(paczka=paczka, zlecenie_klientki=zrodlo,
                           sesje=_dolacz_do_sesji(paczka, order))


def dorzuc_zamowienia(sr, orders, doplata=Decimal('0')):
    """Dopina kilka zamówień JEDNEJ klientki naraz. Zwraca wspólny WynikDorzucenia.

    Dopłata jest jedna za całość i trafia na pierwsze zamówienie — klientka płaci raz.
    Pierwszy błąd przerywa wszystko (DorzucanieError); trasa robi wtedy rollback,
    więc nie dorzuca się nic.
    """
    doplata = odczytaj_doplate(doplata)
    if not orders:
        raise DorzucanieError('Nie wybrano zamówienia.')
    if len({o.user_id for o in orders}) > 1:
        # Każda klientka ma swój mail i swoją dopłatę.
        raise DorzucanieError('Zaznacz zamówienia tylko jednej klientki naraz.')

    sesje = {}
    for i, order in enumerate(orders):
        wynik = dorzuc_zamowienie(sr, order, doplata=doplata if i == 0 else Decimal('0'))
        sesje.update((s.id, s) for s in wynik.sesje)
    wynik.sesje = list(sesje.values())
    return wynik


def powiadom_o_dorzuceniu(sr, orders, doplata, mail=True):
    """Jeden mail do klientki o wszystkich dorzuconych zamówieniach (gdy admin zostawił ptaszek) + push o koszcie przy dopłacie.

    Push idzie także bez maila — dopłata to nowa należność, klientka ma ją zobaczyć.
    Błąd powiadomienia nie psuje dorzucenia (jest już zapisane).
    """
    from flask import current_app
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager

    try:
        if mail:
            EmailManager.notify_order_added_to_shipping_request(sr, orders, doplata)
    except Exception:
        current_app.logger.exception('Mail o dorzuceniu zamówień %s do %s nie poszedł',
                                     [o.order_number for o in orders], sr.request_number)
    if doplata > 0:
        order = orders[0]   # tu zapisana jest dopłata (dorzuc_zamowienia)
        try:
            PushManager.notify_cost_added(order, 'domestic_shipping', float(doplata))
        except Exception:
            current_app.logger.exception('Push o dopłacie dla %s nie poszedł', order.order_number)
