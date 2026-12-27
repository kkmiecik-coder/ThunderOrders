"""Ręczne dorzucenie zamówienia klientki do jej istniejącego zlecenia wysyłki (paczki).

Spec: docs/superpowers/specs/2026-12-27-wms-dorzuc-zamowienie-design.md

Klientka złożyła zlecenie, a potem doszło jej kolejne zamówienie — admin dopina je
w WMS-ie tak, jakby klientka sama zaznaczyła je w formularzu. Reguły dopuszczenia
zamówienia są TE SAME co w formularzu klientki (shipping_service): dozwolony status,
bramki cła, brak innego zlecenia. Nie kopiujemy ich — pytamy te same funkcje.

Funkcje NIE commitują — robi to trasa, żeby całość była jedną transakcją.
"""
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


def blokada_zlecenia(sr):
    """Powód, dla którego do zlecenia nie da się nic dorzucić, albo None."""
    if sr.status in ZLECENIE_ZAMKNIETE:
        return ZLECENIE_ZAMKNIETE[sr.status]
    if sr.is_consolidation or sr.is_consolidated_source:
        return ('To paczka zbiorcza (albo zlecenie w niej) — dorzucanie zamówień '
                'nie jest tu na razie obsługiwane.')
    if not sr.user_id:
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


def kandydaci_do_dorzucenia(sr):
    """Niezamknięte zamówienia klientki zlecenia, które nie leżą w żadnym zleceniu.

    Zwraca listę słowników dla okienka — gotowe do kliknięcia i wyszarzone z powodem.
    """
    if not sr.user_id:
        return []
    w_zleceniach = db.session.query(ShippingRequestOrder.order_id).filter(
        ShippingRequestOrder.order_id == Order.id).exists()
    zamowienia = Order.query.filter(
        Order.user_id == sr.user_id,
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
        ostatni = max((so.sort_order or 0 for so in sesja.session_orders), default=-1)
        db.session.add(WmsSessionOrder(session_id=sesja.id, order_id=order.id,
                                       sort_order=ostatni + 1))
    if sesje:
        order.wms_locked_at = now
        order.wms_session_id = sesje[0].id
    return sesje


def _przelicz_status(sr, order):
    """Status zlecenia po dorzuceniu — z danych, jak przy powrocie do WMS."""
    from modules.orders.wms_utils import zlecenie_rozliczone

    if sr.status == 'spakowane' and order.status != 'spakowane':
        # W kartonie brakuje nowej rzeczy — paczka wraca do pakowania.
        sr.status = 'oplacone' if zlecenie_rozliczone(sr) else 'czeka_na_oplacenie'
    elif sr.status == 'oplacone' and not zlecenie_rozliczone(sr):
        sr.status = 'czeka_na_oplacenie'
    elif sr.status == 'czeka_na_wycene':
        from modules.orders.routes import przelicz_status_finansowy_zlecenia
        przelicz_status_finansowy_zlecenia(sr)


def dorzuc_zamowienie(sr, order, doplata=Decimal('0')):
    """Dopina zamówienie do zlecenia. Zwraca otwarte sesje WMS, do których doszło.

    Rzuca DorzucanieError, gdy zlecenie albo zamówienie się nie nadaje.
    """
    from modules.client.shipping_service import _delivery_method_for

    blokada = blokada_zlecenia(sr)
    if blokada:
        raise DorzucanieError(blokada)
    doplata = odczytaj_doplate(doplata)
    if order is None or order.user_id != sr.user_id:
        raise DorzucanieError('To zamówienie nie należy do klientki tej paczki.')
    if order.status in ZAMKNIETE_STATUSY:
        raise DorzucanieError(f'{order.order_number} jest zamknięte '
                              f'(status: {order.status_display_name}).')
    if _w_jakims_zleceniu(order):
        raise DorzucanieError(f'{order.order_number} jest już w innej paczce.')
    powod = _powod_niegotowosci(order)
    if powod:
        raise DorzucanieError(f'{order.order_number}: {powod}')

    sr.request_orders.append(ShippingRequestOrder(order_id=order.id))
    db.session.flush()

    dm = _delivery_method_for(sr)
    if dm and not order.delivery_method:
        order.delivery_method = dm

    if doplata > 0:
        order.shipping_cost = doplata
    if doplata > 0 or sr.total_shipping_cost is not None:
        sr.total_shipping_cost = sr.calculated_shipping_cost

    _przelicz_status(sr, order)
    return _dolacz_do_sesji(sr, order)


def powiadom_o_dorzuceniu(sr, order, doplata, mail=True):
    """Mail do klientki (gdy admin zostawił ptaszek) + push o koszcie przy dopłacie.

    Push idzie także bez maila — dopłata to nowa należność, klientka ma ją zobaczyć.
    Błąd powiadomienia nie psuje dorzucenia (jest już zapisane).
    """
    from flask import current_app
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager

    try:
        if mail:
            EmailManager.notify_order_added_to_shipping_request(sr, order, doplata)
    except Exception:
        current_app.logger.exception('Mail o dorzuceniu zamówienia %s do %s nie poszedł',
                                     order.order_number, sr.request_number)
    if doplata > 0:
        try:
            PushManager.notify_cost_added(order, 'domestic_shipping', float(doplata))
        except Exception:
            current_app.logger.exception('Push o dopłacie dla %s nie poszedł', order.order_number)
