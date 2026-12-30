"""Sumy wpłat liczone w bazie — osobno dla każdego etapu płatności.

Wpłata za jeden etap nie pokrywa innego: opłacone cło nie zmniejsza długu za
produkt, a nadpłata jednego zamówienia nie zjada długu drugiego. Warunki etapów
są te same co w `Order.total_to_pay`.
"""
from decimal import Decimal

from sqlalchemy import and_, case, func

from extensions import db
from modules.orders.models import Order, PaymentConfirmation


def _zatwierdzone_per_etap():
    def suma(etap):
        return func.sum(case((PaymentConfirmation.payment_stage == etap, PaymentConfirmation.amount),
                             else_=0)).label(etap)

    return (
        db.session.query(PaymentConfirmation.order_id.label('order_id'),
                         suma('product'), suma('korean_shipping'),
                         suma('customs_vat'), suma('domestic_shipping'))
        .filter(PaymentConfirmation.status == 'approved')
        .group_by(PaymentConfirmation.order_id)
        .subquery()
    )


def brakujace_wplaty():
    """(podzapytanie, wyrażenie) — podzapytanie dołączyć przez `outerjoin` po order_id."""
    w = _zatwierdzone_per_etap()

    def brak(naleznosc, wplacono, dotyczy=None):
        roznica = func.coalesce(naleznosc, 0) - func.coalesce(wplacono, 0)
        warunek = roznica > 0 if dotyczy is None else and_(dotyczy, roznica > 0)
        return case((warunek, roznica), else_=0)

    wyrazenie = (
        brak(Order.total_amount, w.c.product)
        + brak(Order.proxy_shipping_cost, w.c.korean_shipping, Order.payment_stages == 4)
        + brak(Order.customs_vat_sale_cost, w.c.customs_vat,
               func.coalesce(Order.order_type, '') != 'on_hand')
        + brak(Order.shipping_cost, w.c.domestic_shipping)
    )
    return w, wyrazenie


def suma_do_zaplaty():
    """Ile klienci mają jeszcze zapłacić łącznie (bez anulowanych i zwrotów)."""
    from utils.offer_closure import CLOSED_ORDER_STATUSES

    w, brakuje = brakujace_wplaty()
    suma = (db.session.query(func.coalesce(func.sum(brakuje), 0))
            .select_from(Order).outerjoin(w, w.c.order_id == Order.id)
            .filter(~Order.status.in_(CLOSED_ORDER_STATUSES)).scalar())
    return Decimal(str(suma or 0)).quantize(Decimal('0.01'))
