"""
Przeliczanie gratisów wstecz na stronie exclusive.

Gratisy z sekcji set (OfferSetBonus) są dopisywane do zamówienia tylko w chwili
jego składania (`place_order._place_offer_order_attempt`). Gratis dodany do
strony PO złożeniu części zamówień nie trafia więc do starszych zamówień
(21.12.2026, Soundwave 3.0: 14 zamówień przed dodaniem „do 2 kart 1 ID”).

Ten moduł liczy, ile gratisów należy się każdej klientce na podstawie WSZYSTKICH
jej nieanulowanych zamówień na stronie — tymi samymi zasadami co przy składaniu
zamówienia (łącznie, z pełnymi setami) — odejmuje gratisy, które już ma,
i brakujące dopisuje do jej najnowszego zamówienia, które nie jest jeszcze
spakowane ani wysłane. Gratisów nigdy nie zabiera.

UWAGA: zasady naliczania są kopią tych z place_order.py (sekcja „bonus”).
Zmieniając jedno, zmień drugie.
"""
from collections import defaultdict
from decimal import Decimal

from extensions import db
from modules.offers.models import OfferSection, OfferSetBonus
from modules.orders.models import Order, OrderItem

# Do tych zamówień można jeszcze dopisać gratis — paczka nie jest spakowana.
STATUSES_OPEN_FOR_BONUS = (
    'nowe', 'oczekujace', 'dostarczone_proxy', 'w_drodze_polska',
    'urzad_celny', 'dostarczone_gom',
)


def _earned_count(bonus, qty_by_product, section_total, full_set_qty, full_set_total, product_set_info, section_id):
    """Ile razy (krotność) klientka zdobyła dany gratis — zasady jak w place_order."""
    if bonus.trigger_type == 'buy_products':
        required = bonus.required_products
        if not required:
            return 0
        bundles = []
        for req in required:
            if not req.min_quantity:
                continue
            qty = qty_by_product.get(req.product_id, 0)
            if bonus.count_full_set and full_set_qty > 0:
                qty += full_set_qty * product_set_info.get(req.product_id, {}).get('quantity_per_set', 1)
            bundles.append(qty // req.min_quantity)
        return min(bundles) if bundles else 0

    if bonus.trigger_type == 'price_threshold':
        if bonus.threshold_value is None or float(bonus.threshold_value) <= 0:
            return 0
        total = section_total + (full_set_total if bonus.count_full_set else Decimal('0'))
        if float(total) < float(bonus.threshold_value):
            return 0
        return int(float(total) // float(bonus.threshold_value)) if bonus.repeatable else 1

    if bonus.trigger_type == 'quantity_threshold':
        if bonus.threshold_value is None or int(bonus.threshold_value) <= 0:
            return 0
        qty = sum(q for pid, q in qty_by_product.items()
                  if product_set_info.get(pid, {}).get('section_id') == section_id)
        if bonus.count_full_set and full_set_qty > 0:
            items_per_set = sum(info['quantity_per_set'] for info in product_set_info.values()
                                if info['section_id'] == section_id)
            qty += full_set_qty * items_per_set
        threshold = int(bonus.threshold_value)
        if qty < threshold:
            return 0
        return qty // threshold if bonus.repeatable else 1

    return 0


def plan_bonus_recalc(page):
    """
    Lista brakujących gratisów na stronie (nic nie zapisuje).

    Zwraca listę słowników:
        order_id, order_number, customer, product_id, product_name, quantity,
        section_id, bonus_id, skipped (None albo powód, dla którego nie da się dopisać)
    """
    if page.page_type != 'exclusive':
        return []

    sections = OfferSection.query.filter_by(offer_page_id=page.id, section_type='set').all()
    product_set_info = {}
    for sec in sections:
        for set_item in sec.set_items:
            qps = set_item.quantity_per_set or 1
            for prod in set_item.get_products():
                product_set_info[prod.id] = {'section_id': sec.id, 'quantity_per_set': qps}

    bonuses = [
        (sec, b) for sec in sections
        for b in OfferSetBonus.query.filter_by(section_id=sec.id, is_active=True).order_by(OfferSetBonus.sort_order).all()
        if b.bonus_product_id and b.bonus_quantity
    ]
    if not bonuses:
        return []

    orders = (Order.query
              .filter(Order.offer_page_id == page.id, Order.status != 'anulowane')
              .order_by(Order.id.asc()).all())
    orders_by_user = defaultdict(list)
    for o in orders:
        orders_by_user[o.user_id].append(o)

    # Ile gratisów każdego rodzaju już rozdano (limit max_available)
    claimed = defaultdict(int)
    for o in orders:
        for it in o.items:
            if it.is_bonus:
                claimed[(it.product_id, it.bonus_source_section_id)] += it.quantity

    plan = []
    # Kolejność: kto pierwszy zamówił, ten pierwszy dostaje (ważne przy limicie)
    for user_id, user_orders in sorted(orders_by_user.items(), key=lambda kv: kv[1][0].id):
        items = [it for o in user_orders for it in o.items]
        target = next((o for o in reversed(user_orders) if o.status in STATUSES_OPEN_FOR_BONUS), None)

        for sec, bonus in bonuses:
            qty_by_product = defaultdict(int)
            section_total = Decimal('0')
            full_set_qty = 0
            full_set_total = Decimal('0')
            already = 0
            for it in items:
                if it.is_bonus:
                    # Gratis z tej sekcji albo dodany ręcznie (bez sekcji) tym samym produktem
                    if it.product_id == bonus.bonus_product_id and it.bonus_source_section_id in (sec.id, None):
                        already += it.quantity
                    continue
                if it.is_full_set:
                    if sec.set_product_id and it.product_id == sec.set_product_id:
                        full_set_qty += it.quantity
                        full_set_total += Decimal(str(it.total or 0))
                    continue
                if product_set_info.get(it.product_id, {}).get('section_id') == sec.id:
                    qty_by_product[it.product_id] += it.quantity
                    section_total += Decimal(str(it.total or 0))

            earned = _earned_count(bonus, qty_by_product, section_total, full_set_qty,
                                   full_set_total, product_set_info, sec.id)
            missing = earned * bonus.bonus_quantity - already
            if missing <= 0:
                continue

            if bonus.max_available is not None:
                left = bonus.max_available - claimed[(bonus.bonus_product_id, sec.id)]
                missing = min(missing, max(left, 0))
                if missing <= 0:
                    continue

            user = user_orders[0].user
            customer = user.full_name if user else None
            plan.append({
                'order_id': target.id if target else user_orders[-1].id,
                'order_number': target.order_number if target else user_orders[-1].order_number,
                'customer': customer or '-',
                'product_id': bonus.bonus_product_id,
                'product_name': bonus.bonus_product.name if bonus.bonus_product else '-',
                'quantity': missing,
                'section_id': sec.id,
                'bonus_id': bonus.id,
                'skipped': None if target else 'zamówienia są już spakowane lub wysłane',
            })
            if target:
                claimed[(bonus.bonus_product_id, sec.id)] += missing

    return plan


def apply_bonus_recalc(page):
    """Dopisuje brakujące gratisy. Zwraca plan (z pozycjami pominiętymi). Commit robi wywołujący."""
    plan = plan_bonus_recalc(page)
    for row in plan:
        if row['skipped']:
            continue
        db.session.add(OrderItem(
            order_id=row['order_id'],
            product_id=row['product_id'],
            quantity=row['quantity'],
            price=Decimal('0.00'),
            total=Decimal('0.00'),
            is_bonus=True,
            bonus_source_section_id=row['section_id'],
            picked=False,
        ))
    return plan
