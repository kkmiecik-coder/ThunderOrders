"""Uzgadnianie przypięć partii do Polski z zamówieniami klientów (PolandOrderItemOrder).

Przypięcia wynikają z przydziału FIFO (`_allocate_batch_units_to_orders`). Ten moduł
porównuje je z tym, co jest w bazie, i doprowadza do zgodności:
  • brakujące — dodaje,
  • z inną ilością — poprawia ilość,
  • wskazujące zamówienie spoza przydziału FIFO — usuwa.

Funkcje NIE robią commita — robi go wołający. Partii utworzonych przed
`PROG_PRZYPIEC` nie dotykamy (ich przypięcia mają historyczne płatności).
Używane przez aplikację i przez scripts/backfill_poland_order_links.py.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

PROG_PRZYPIEC = datetime(2026, 8, 8, tzinfo=timezone.utc)


@dataclass
class ZmianaPrzypiecia:
    rodzaj: str            # 'dodaj' | 'popraw' | 'usun'
    poland_order_item_id: int
    order_id: int
    ilosc: int             # docelowa ilość (dla 'usun' — ilość usuwana)
    ilosc_byla: int = 0


def uzgodnij_z_przydzialem(pozycje):
    """Jak `uzgodnij_przypiecia`, ale zwraca też pełny przydział FIFO:
    (zmiany, {pozycja.id: {order_id: ilość}}). Bez zapisu."""
    from modules.products.models import PolandOrderItemOrder
    from modules.products.routes import _allocate_batch_units_to_orders

    zmiany = []
    przydzial = {}
    for pozycja in pozycje:
        oczekiwane = dict(_allocate_batch_units_to_orders(pozycja))
        przydzial[pozycja.id] = oczekiwane
        istniejace = {
            l.order_id: l for l in
            PolandOrderItemOrder.query.filter_by(poland_order_item_id=pozycja.id).all()
        }

        for order_id, ilosc in oczekiwane.items():
            link = istniejace.get(order_id)
            if link is None:
                zmiany.append(ZmianaPrzypiecia('dodaj', pozycja.id, order_id, ilosc, 0))
            elif link.quantity != ilosc:
                zmiany.append(ZmianaPrzypiecia('popraw', pozycja.id, order_id, ilosc, link.quantity))

        for order_id, link in istniejace.items():
            if order_id not in oczekiwane:
                zmiany.append(ZmianaPrzypiecia('usun', pozycja.id, order_id,
                                               link.quantity, link.quantity))
    return zmiany, przydzial


def uzgodnij_przypiecia(pozycje):
    """Liczy zmiany przypięć dla podanych pozycji partii (bez zapisu)."""
    return uzgodnij_z_przydzialem(pozycje)[0]


def zastosuj_przypiecia(zmiany):
    """Dodaje/poprawia/usuwa przypięcia w sesji. NIE robi commita."""
    from extensions import db
    from modules.products.models import PolandOrderItemOrder

    for z in zmiany:
        link = PolandOrderItemOrder.query.filter_by(
            poland_order_item_id=z.poland_order_item_id, order_id=z.order_id
        ).first()
        if z.rodzaj == 'dodaj' and link is None:
            db.session.add(PolandOrderItemOrder(
                poland_order_item_id=z.poland_order_item_id, order_id=z.order_id,
                quantity=z.ilosc,
            ))
        elif z.rodzaj == 'popraw' and link is not None:
            link.quantity = z.ilosc
        elif z.rodzaj == 'usun' and link is not None:
            db.session.delete(link)
    # flush, żeby kolejne zapytania w tej samej sesji widziały zmiany
    db.session.flush()


def odswiez_przypiecia_produktow(product_ids: Iterable[int]) -> int:
    """Uzgadnia przypięcia nieanulowanych partii (od `PROG_PRZYPIEC`) dla produktów.

    Zwraca liczbę zmian. Bez commita."""
    from modules.products.models import PolandOrder, PolandOrderItem

    product_ids = list(set(product_ids))
    if not product_ids:
        return 0
    pozycje = (
        PolandOrderItem.query
        .join(PolandOrder, PolandOrderItem.poland_order_id == PolandOrder.id)
        .filter(PolandOrderItem.product_id.in_(product_ids),
                PolandOrder.status != 'anulowane',
                PolandOrder.created_at >= PROG_PRZYPIEC)
        .order_by(PolandOrder.created_at.asc(), PolandOrder.id.asc(), PolandOrderItem.id.asc())
        .all()
    )
    zmiany = uzgodnij_przypiecia(pozycje)
    zastosuj_przypiecia(zmiany)
    return len(zmiany)
