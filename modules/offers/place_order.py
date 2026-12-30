"""
Offer Place Order Logic
Logika składania zamówień przez strony ofertowe
"""

import time
import logging
from datetime import timedelta

from flask_login import current_user
from decimal import Decimal
from sqlalchemy.exc import OperationalError
from extensions import db
from .models import OfferReservation, OfferPage, OfferSetBonus, OfferBonusRequiredProduct
from .reservation import (
    cleanup_expired_reservations, get_section_products_map, parse_quantity,
    INVALID_QUANTITY, PRODUCT_NOT_ON_PAGE, PAGE_NOT_ACTIVE, RESERVATION_DURATION,
)
from modules.orders.models import Order, OrderItem
from modules.orders.utils import (
    assign_order_number, get_order_prefix, order_number_placeholder,
)
from utils.activity_logger import log_activity
from utils.offer_auto_increase import check_and_apply_auto_increase
from utils.timeutil import iso_utc, utcnow

logger = logging.getLogger(__name__)

# Stały komunikat dla klienta przy padłym commicie — szczegóły wyjątku (SQL,
# constrainty) zostają wyłącznie w logu; str(e) wyciekał je do alertu w UI.
DATABASE_ERROR_MESSAGE = 'Błąd zapisu zamówienia. Spróbuj ponownie za chwilę.'

# Retry config dla MySQL 1213 deadlock w place_offer_order.
# Sortowanie po product_id eliminuje deterministyczne cykle, ale zostają
# rzadkie kolizje z cleanup, innymi transakcjami na orders, etc.
_PLACE_ORDER_MAX_DEADLOCK_RETRIES = 3


def build_ga_items(order_id):
    """
    Buduje listę pozycji zamówienia w formacie GA4 Enhanced Ecommerce (items[]).
    Wywoływane po commit — czyta pozycje z bazy joinując Product (nazwa + SKU).
    """
    from modules.products.models import Product
    rows = (
        db.session.query(OrderItem, Product)
        .join(Product, OrderItem.product_id == Product.id)
        .filter(OrderItem.order_id == order_id)
        .all()
    )
    items = []
    for order_item, product in rows:
        items.append({
            'item_id': product.sku or str(product.id),
            'item_name': product.name,
            'price': float(order_item.price or 0),
            'quantity': int(order_item.quantity or 0),
        })
    return items


def _is_deadlock(exc):
    """Sprawdza czy wyjątek to MySQL deadlock (errno 1213)."""
    msg = str(exc).lower()
    return '1213' in msg or 'deadlock' in msg


def check_product_availability(reservations, page_id, session_id):
    """
    Check if all reserved products are still available.

    Sprawdza faktyczną dostępność: section_max - total_ordered - reserved_by_others.
    Używa SELECT FOR UPDATE żeby uniknąć race condition przy jednoczesnych zamówieniach.

    Args:
        reservations (list): List of OfferReservation objects
        page_id (int): Offer page ID
        session_id (str): Current session ID (to exclude own reservations)

    Returns:
        tuple: (available: bool, error: dict or None)
    """
    import time
    from .models import OfferSection, OfferSetItem
    from modules.products.models import VariantGroup, variant_products
    from .reservation import get_section_max_for_product
    from sqlalchemy import func

    now = int(time.time())

    # Sortuj po product_id — wszystkie równoległe transakcje blokują w tej samej
    # kolejności, co eliminuje cycle wait i deadlocki MySQL 1213.
    reservations_sorted = sorted(reservations, key=lambda r: r.product_id)

    for reservation in reservations_sorted:
        product = reservation.product
        section_max = get_section_max_for_product(page_id, product.id)

        if section_max is None:
            continue  # Unlimited

        # Lock reservations for this product (prevents concurrent order race)
        locked_reservations = OfferReservation.query.filter(
            OfferReservation.offer_page_id == page_id,
            OfferReservation.product_id == product.id,
            OfferReservation.expires_at > now
        ).with_for_update().all()

        # Total reserved by OTHER sessions
        reserved_by_others = sum(
            r.quantity for r in locked_reservations if r.session_id != session_id
        )

        # Total already ordered (permanent)
        total_ordered = db.session.query(
            func.sum(OrderItem.quantity)
        ).join(Order).filter(
            Order.offer_page_id == page_id,
            Order.status != 'anulowane',
            OrderItem.product_id == product.id
        ).scalar() or 0

        available = section_max - int(total_ordered) - reserved_by_others

        if available < reservation.quantity:
            return False, {
                'error': 'insufficient_availability',
                'product_id': product.id,
                'product_name': product.name,
                'requested': reservation.quantity,
                'available': max(0, available),
                'message': f'Produkt "{product.name}" nie ma wystarczającej dostępności ({max(0, available)} szt.)'
            }

    return True, None


def place_offer_order(page, session_id, order_note=None, full_set_items=None, user=None,
                      bind_user=False):
    """
    Place an order from offer page (requires authenticated user).

    Wrapper z retry na MySQL deadlock 1213. Pierwsza próba i tak ma minimalne
    ryzyko deadlocku dzięki sortowaniu w check_product_availability — retry
    łapie edge case'y (kolizje z cleanup_expired_reservations, równoległe
    aktualizacje na orders/order_items).

    Bezpieczeństwo retry: deadlock zawsze powoduje pełny rollback w MySQL,
    więc poprzednia próba nie zostawia żadnych częściowo zapisanych danych.
    Numer zamówienia wynika z ID rekordu (nadawany po flushu), więc kolejny
    attempt dostaje własny, świeży numer.

    Args:
        bind_user (bool): gdy True, konsumuje wyłącznie rezerwacje należące do
            `user` (OfferReservation.user_id == user.id) — wzorem D7 dla tras
            mobilnych, gdzie cudze session_id nie może posłużyć do złożenia
            zamówienia z nie swoich rezerwacji. Web: False (bez zmian).

    Returns:
        tuple: (success: bool, result: dict)
    """
    last_error = None
    for attempt in range(1, _PLACE_ORDER_MAX_DEADLOCK_RETRIES + 1):
        try:
            return _place_offer_order_attempt(
                page, session_id, order_note, full_set_items, user, bind_user
            )
        except OperationalError as e:
            last_error = e
            db.session.rollback()
            if _is_deadlock(e) and attempt < _PLACE_ORDER_MAX_DEADLOCK_RETRIES:
                wait = 0.1 * attempt
                logger.warning(
                    f"Deadlock on place_offer_order (page {page.id}, attempt "
                    f"{attempt}/{_PLACE_ORDER_MAX_DEADLOCK_RETRIES}), "
                    f"retrying in {wait}s"
                )
                time.sleep(wait)
                continue
            # Nie deadlock lub wyczerpaliśmy retry — przekazujemy błąd dalej
            raise

    # Nie powinno tu dojść (raise w pętli), ale safety:
    raise last_error


def _place_offer_order_attempt(page, session_id, order_note=None, full_set_items=None, user=None,
                               bind_user=False):
    """
    Pojedyncza próba złożenia zamówienia z offer page.

    Args:
        page (OfferPage): Offer page object
        session_id (str): User session ID
        order_note (str, optional): Order note/comment
        full_set_items (list, optional): List of full set items [{'product_id': int, 'quantity': int}]
        user (User, optional): Authenticated user; fallback to flask_login.current_user
        bind_user (bool): gdy True, dokłada filtr OfferReservation.user_id == user.id
            (trasy mobilne — wzorem D7); odsiane wszystko -> naturalna ścieżka no_reservations

    Returns:
        tuple: (success: bool, result: dict)
    """
    from modules.products.models import Product

    if user is None:
        from flask_login import current_user as _cu
        user = _cu._get_current_object()

    if full_set_items is None:
        full_set_items = []

    # 0. Koniec sprzedaży pilnowany w serwisie (wspólnym dla weba i apki) — status
    #    zmienia się leniwie, więc po ends_at sam 'active' nie wystarcza.
    if not page.can_order:
        return False, dict(PAGE_NOT_ACTIVE)

    # 1. Cleanup expired reservations
    cleanup_expired_reservations(page.id)

    # 2. Get user's reservations
    reservations_q = OfferReservation.query.filter_by(
        session_id=session_id,
        offer_page_id=page.id
    )
    if bind_user:
        reservations_q = reservations_q.filter(OfferReservation.user_id == user.id)
    reservations = reservations_q.all()

    # Każda pozycja musi mieć ilość >= 1 i produkt wystawiony na TEJ stronie —
    # inaczej ujemna ilość daje ujemną kwotę, a obcy produkt dałoby się zamówić
    # z katalogu przez dowolną stronę.
    if reservations:
        page_product_ids = set(get_section_products_map(page.id).keys())
        for reservation in reservations:
            if not isinstance(reservation.quantity, int) or reservation.quantity < 1:
                return False, dict(INVALID_QUANTITY)
            if reservation.product_id not in page_product_ids:
                return False, {**PRODUCT_NOT_ON_PAGE, 'product_id': reservation.product_id}

    # Filter full set items to only those with a valid quantity >= 1
    _valid_full_set_items = []
    for fs in full_set_items:
        if not isinstance(fs, dict) or not fs.get('product_id'):
            continue
        fs_qty = parse_quantity(fs.get('quantity'), default=None)
        if fs_qty is None:
            continue
        _valid_full_set_items.append({**fs, 'quantity': fs_qty})
    full_set_items = _valid_full_set_items

    # Check if there are any items to order (reservations OR full set items)
    if not reservations and not full_set_items:
        # Podwójne kliknięcie: poprzednie żądanie zdążyło złożyć zamówienie i zużyć
        # rezerwacje. Liczy się tylko zamówienie sprzed chwili — krótszej niż życie
        # rezerwacji, bo wtedy kolejny koszyk nie mógł jeszcze wygasnąć. Starsze to
        # inny zakup i podziękowanie za nie ukrywałoby, że nowy się nie udał.
        existing_order = Order.query.filter(
            Order.offer_page_id == page.id,
            Order.user_id == user.id,
            Order.status != 'anulowane',
            Order.created_at >= utcnow() - timedelta(seconds=RESERVATION_DURATION),
        ).order_by(Order.created_at.desc()).first()
        if existing_order:
            # Addytywnie: order_id/total_amount/items_count jak w pełnym sukcesie,
            # żeby trasa mobilna mogła zwrócić tę samą strukturę (bez KeyError/500).
            # 'total' zostaje dla zgodności wstecznej z webem.
            return True, {
                'order_id': existing_order.id,
                'order_number': existing_order.order_number,
                'total': float(existing_order.total_amount),
                'total_amount': float(existing_order.total_amount),
                'items_count': len([i for i in existing_order.items if not i.is_bonus]),
                'already_placed': True
            }
        return False, {'error': 'no_reservations', 'message': 'Brak produktów w koszyku'}

    # 3. Check product availability (with SELECT FOR UPDATE to prevent race conditions)
    available, error = check_product_availability(reservations, page.id, session_id)
    if not available:
        return False, error

    # 5. Validate order type (numer nadajemy po flushu, z ID rekordu)
    try:
        get_order_prefix('exclusive')
    except Exception as e:
        return False, {'error': 'order_number_failed', 'message': str(e)}

    # 6. Create order
    order = Order(
        order_number=order_number_placeholder(),
        order_type='exclusive',
        user_id=user.id,
        status='nowe',
        offer_page_id=page.id,
        offer_page_name=page.name,  # Preserve page name for history
        payment_stages=page.payment_stages,  # Dziedziczenie z OfferPage (3 lub 4)
        notes=order_note,
        total_amount=Decimal('0.00')
    )

    db.session.add(order)
    db.session.flush()  # Get order.id
    order_number = assign_order_number(order, 'exclusive')

    # 7. Create order items (offer orders do NOT affect global stock)
    total_amount = Decimal('0.00')

    # Build set mappings for this page
    from .models import OfferSection
    set_product_ids = set()  # Products that ARE the full set bundle
    product_set_info = {}    # product_id → {section_id, quantity_per_set}
    set_sections = OfferSection.query.filter_by(
        offer_page_id=page.id,
        section_type='set'
    ).all()
    for sec in set_sections:
        if sec.set_product_id:
            set_product_ids.add(sec.set_product_id)
        for set_item in sec.set_items:
            qps = set_item.quantity_per_set or 1
            for prod in set_item.get_products():
                product_set_info[prod.id] = {
                    'section_id': sec.id,
                    'quantity_per_set': qps,
                }

    # Pre-query existing ordered quantities for set products (before this order)
    prev_ordered_map = {}
    if product_set_info:
        from sqlalchemy import func as sql_func
        prev_counts = db.session.query(
            OrderItem.product_id,
            sql_func.sum(OrderItem.quantity)
        ).join(Order).filter(
            Order.offer_page_id == page.id,
            Order.status != 'anulowane',
            OrderItem.product_id.in_(product_set_info.keys()),
            OrderItem.is_bonus != True,
        ).group_by(OrderItem.product_id).all()
        prev_ordered_map = {pid: int(qty) for pid, qty in prev_counts}

    for reservation in reservations:
        product = reservation.product
        quantity = reservation.quantity
        price = product.sale_price
        item_total = price * quantity

        # Validate size selection
        if product.sizes and not reservation.selected_size:
            return False, {
                'error': 'size_required',
                'message': f'Wybierz rozmiar dla produktu: {product.name}',
                'product_name': product.name
            }

        # Calculate set_number for products that are part of a set
        item_set_number = None
        item_set_section_id = None
        if product.id in product_set_info:
            info = product_set_info[product.id]
            item_set_section_id = info['section_id']
            qps = info['quantity_per_set']
            prev = prev_ordered_map.get(product.id, 0)
            item_set_number = (prev // qps) + 1 if qps > 0 else 1
            # Update prev_ordered_map for subsequent items in the same order
            prev_ordered_map[product.id] = prev + quantity

        # Create order item
        order_item = OrderItem(
            order_id=order.id,
            product_id=product.id,
            quantity=quantity,
            price=price,
            total=item_total,
            picked=False,
            is_full_set=(product.id in set_product_ids),
            set_section_id=item_set_section_id,
            set_number=item_set_number,
            selected_size=reservation.selected_size,
        )

        db.session.add(order_item)

        # NOTE: Offer orders do NOT decrease global stock (product.quantity)
        # Stock is managed separately for offer orders

        # Update total
        total_amount += item_total

    # 7a. Process full set items (not in reservations — unlimited)
    for fs_item in full_set_items:
        fs_product_id = fs_item.get('product_id')
        fs_quantity = fs_item.get('quantity', 0)
        if not fs_product_id or fs_quantity <= 0:
            continue

        # Max 5 full sets per order
        if fs_quantity > 5:
            fs_quantity = 5

        # Verify this is actually a set_product for this page
        if fs_product_id not in set_product_ids:
            continue

        fs_product = db.session.get(Product, fs_product_id)
        if not fs_product:
            continue

        fs_price = fs_product.sale_price
        fs_total = fs_price * fs_quantity

        order_item = OrderItem(
            order_id=order.id,
            product_id=fs_product.id,
            quantity=fs_quantity,
            price=fs_price,
            total=fs_total,
            picked=False,
            is_full_set=True,
        )
        db.session.add(order_item)
        total_amount += fs_total

    # 7b. Evaluate bonuses for set sections
    # Flush so order.items relationship sees all newly added items
    db.session.flush()

    # Query PREVIOUS orders from this user on this page (excluding current order, excluding cancelled)
    from sqlalchemy import func as bonus_func
    prev_user_orders = db.session.query(Order.id).filter(
        Order.offer_page_id == page.id,
        Order.user_id == user.id,
        Order.status != 'anulowane',
        Order.id != order.id,
    ).subquery()

    # Previous individual item quantities per product (non-bonus, non-full-set)
    prev_item_counts = {}
    prev_individual_rows = db.session.query(
        OrderItem.product_id,
        bonus_func.sum(OrderItem.quantity)
    ).filter(
        OrderItem.order_id.in_(db.session.query(prev_user_orders.c.id)),
        OrderItem.is_bonus != True,
        OrderItem.is_full_set != True,
    ).group_by(OrderItem.product_id).all()
    for pid, qty in prev_individual_rows:
        prev_item_counts[pid] = int(qty)

    # Previous full set quantities per product (set_product_id)
    prev_full_set_counts = {}
    prev_fs_rows = db.session.query(
        OrderItem.product_id,
        bonus_func.sum(OrderItem.quantity)
    ).filter(
        OrderItem.order_id.in_(db.session.query(prev_user_orders.c.id)),
        OrderItem.is_full_set == True,
    ).group_by(OrderItem.product_id).all()
    for pid, qty in prev_fs_rows:
        prev_full_set_counts[pid] = int(qty)

    # Previous individual item totals (price) per section
    prev_section_totals = {}
    for pid, info in product_set_info.items():
        sec_id = info['section_id']
        if sec_id not in prev_section_totals:
            prev_section_totals[sec_id] = Decimal('0.00')
    prev_total_rows = db.session.query(
        OrderItem.product_id,
        bonus_func.sum(OrderItem.total)
    ).filter(
        OrderItem.order_id.in_(db.session.query(prev_user_orders.c.id)),
        OrderItem.is_bonus != True,
        OrderItem.is_full_set != True,
        OrderItem.product_id.in_(product_set_info.keys()),
    ).group_by(OrderItem.product_id).all()
    for pid, total in prev_total_rows:
        sec_id = product_set_info[pid]['section_id']
        prev_section_totals[sec_id] = prev_section_totals.get(sec_id, Decimal('0.00')) + total

    # Previous full set totals per section
    prev_fs_totals = {}
    for sec in set_sections:
        if sec.set_product_id:
            prev_fs_total_row = db.session.query(
                bonus_func.coalesce(bonus_func.sum(OrderItem.total), 0)
            ).filter(
                OrderItem.order_id.in_(db.session.query(prev_user_orders.c.id)),
                OrderItem.is_full_set == True,
                OrderItem.product_id == sec.set_product_id,
            ).scalar()
            prev_fs_totals[sec.id] = Decimal(str(prev_fs_total_row))

    # Previous bonuses already earned by THIS USER per bonus_id
    prev_user_bonus_counts = {}
    prev_bonus_rows = db.session.query(
        OrderItem.product_id,
        OrderItem.bonus_source_section_id,
        bonus_func.sum(OrderItem.quantity)
    ).filter(
        OrderItem.order_id.in_(db.session.query(prev_user_orders.c.id)),
        OrderItem.is_bonus == True,
    ).group_by(OrderItem.product_id, OrderItem.bonus_source_section_id).all()
    for pid, sec_id, qty in prev_bonus_rows:
        prev_user_bonus_counts[(pid, sec_id)] = int(qty)

    for sec in set_sections:
        active_bonuses = OfferSetBonus.query.filter_by(
            section_id=sec.id, is_active=True
        ).all()

        for bonus in active_bonuses:
            # Check global limit for this bonus (all users)
            global_claimed = 0
            if bonus.max_available is not None:
                from sqlalchemy import func as sql_func2
                global_claimed = db.session.query(
                    sql_func2.coalesce(sql_func2.sum(OrderItem.quantity), 0)
                ).join(Order).filter(
                    OrderItem.is_bonus == True,
                    OrderItem.bonus_source_section_id == sec.id,
                    OrderItem.product_id == bonus.bonus_product_id,
                    Order.offer_page_id == page.id,
                    Order.status != 'anulowane'
                ).with_for_update().scalar()
                if global_claimed >= bonus.max_available:
                    continue

            # Current order items for this section (non-bonus only)
            section_items = [item for item in order.items if
                            item.product_id in product_set_info and
                            product_set_info[item.product_id]['section_id'] == sec.id and
                            not item.is_bonus]

            # Current order full set items for this section
            section_full_set_items = [item for item in order.items if
                                      item.is_full_set and item.product_id == sec.set_product_id]
            curr_full_set_qty = sum(item.quantity for item in section_full_set_items)

            # Previous full set qty for this section
            prev_full_set_qty = prev_full_set_counts.get(sec.set_product_id, 0) if sec.set_product_id else 0
            total_full_set_qty = curr_full_set_qty + prev_full_set_qty

            # How many bonuses this user already earned for this bonus
            user_already_earned = prev_user_bonus_counts.get(
                (bonus.bonus_product_id, sec.id), 0
            ) // bonus.bonus_quantity  # Convert quantity back to earn count

            bonus_earned = 0

            if bonus.trigger_type == 'buy_products':
                required = bonus.required_products
                if not required:
                    continue
                bundle_counts = []
                for req in required:
                    # Current order qty
                    matching = [i for i in section_items if i.product_id == req.product_id]
                    qty_cumulative = sum(i.quantity for i in matching)
                    # Previous orders qty
                    qty_cumulative += prev_item_counts.get(req.product_id, 0)
                    # Full set contribution (current + previous)
                    if bonus.count_full_set and total_full_set_qty > 0:
                        qps = product_set_info.get(req.product_id, {}).get('quantity_per_set', 1)
                        qty_cumulative += total_full_set_qty * qps
                    bundle_counts.append(qty_cumulative // req.min_quantity)
                bonus_earned = min(bundle_counts) if bundle_counts else 0

            elif bonus.trigger_type == 'price_threshold':
                if bonus.threshold_value is None or float(bonus.threshold_value) <= 0:
                    continue
                # Current order total
                section_total = sum(float(item.total) for item in section_items)
                # Previous orders total
                section_total += float(prev_section_totals.get(sec.id, 0))
                # Full set totals
                if bonus.count_full_set:
                    section_total += sum(float(item.total) for item in section_full_set_items)
                    section_total += float(prev_fs_totals.get(sec.id, 0))
                if section_total >= float(bonus.threshold_value):
                    if bonus.repeatable:
                        bonus_earned = int(section_total // float(bonus.threshold_value))
                    else:
                        bonus_earned = 1

            elif bonus.trigger_type == 'quantity_threshold':
                if bonus.threshold_value is None or int(bonus.threshold_value) <= 0:
                    continue
                # Current order qty
                section_qty = sum(item.quantity for item in section_items)
                # Previous orders qty
                for pid, info in product_set_info.items():
                    if info['section_id'] == sec.id:
                        section_qty += prev_item_counts.get(pid, 0)
                # Full set contribution
                if bonus.count_full_set and total_full_set_qty > 0:
                    items_per_set = sum(
                        info['quantity_per_set'] for pid, info in product_set_info.items()
                        if info['section_id'] == sec.id
                    )
                    section_qty += total_full_set_qty * items_per_set
                if section_qty >= int(bonus.threshold_value):
                    if bonus.repeatable:
                        bonus_earned = section_qty // int(bonus.threshold_value)
                    else:
                        bonus_earned = 1

            # Subtract bonuses already earned by this user in previous orders
            bonus_earned = max(0, bonus_earned - user_already_earned)

            # Apply global limit
            if bonus.max_available is not None:
                bonus_earned = min(bonus_earned, bonus.max_available - global_claimed)

            if bonus_earned > 0:
                bonus_product = db.session.get(Product, bonus.bonus_product_id)
                if not bonus_product:
                    import logging
                    logging.getLogger(__name__).warning(
                        f"Bonus product id={bonus.bonus_product_id} not found for bonus id={bonus.id}, skipping"
                    )
                    continue

                bonus_item = OrderItem(
                    order_id=order.id,
                    product_id=bonus.bonus_product_id,
                    quantity=bonus.bonus_quantity * bonus_earned,
                    price=Decimal('0.00'),
                    total=Decimal('0.00'),
                    is_bonus=True,
                    bonus_source_section_id=sec.id,
                    picked=False,
                )
                db.session.add(bonus_item)

    # 8. Update order total
    order.total_amount = total_amount

    # 9. Delete all reservations
    for reservation in reservations:
        db.session.delete(reservation)

    # 10. Commit transaction
    try:
        db.session.commit()
    except OperationalError as e:
        db.session.rollback()
        if _is_deadlock(e):
            # Re-raise żeby wrapper place_offer_order zrobił retry
            raise
        logger.exception('Order commit failed (offer page)')
        return False, {'error': 'database_error', 'message': DATABASE_ERROR_MESSAGE}
    except Exception:
        db.session.rollback()
        logger.exception('Order commit failed (offer page)')
        return False, {'error': 'database_error', 'message': DATABASE_ERROR_MESSAGE}

    # 10b. Check and apply auto-increase if enabled
    try:
        check_and_apply_auto_increase(page.id)
    except Exception as e:
        # Don't fail the order if auto-increase fails
        from flask import current_app
        current_app.logger.error(f"Auto-increase check failed for page {page.id}: {str(e)}")

    # Calculate total items count (reservations + full set items)
    total_items_count = len(reservations) + len([fs for fs in full_set_items if fs.get('quantity', 0) > 0 and fs.get('product_id') in set_product_ids])

    # 11. Activity log
    # Hardening: post-commit — awaria logu aktywności nie może wywołać 500
    # (ani zaklinować klucza idempotency); wzorzec jak bloki 12/12b/12c/12d.
    try:
        log_activity(
            user=user,
            action='order_created',
            entity_type='order',
            entity_id=order.id,
            old_value=None,
            new_value={
                'order_number': order.order_number,
                'total': float(order.total_amount),
                'is_offer': True,
                'offer_page_id': page.id,
                'items_count': total_items_count
            }
        )
    except Exception:
        from flask import current_app
        current_app.logger.exception(
            f"Activity log failed for order {order.id} (order persisted)"
        )

    # 12. Send emails + push (async)
    # Hardening: zamówienie jest już scommitowane (sekcja 10). Awaria SMTP/push NIE może
    # wywołać 500 (a na ścieżce mobilnej z Idempotency-Key — zaklinować klucza). Loguj
    # z tracebackiem i kontynuuj — spójnie z sąsiednimi blokami post-commit (12b/12c/12d).
    try:
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        EmailManager.notify_order_confirmation(order)
        PushManager.notify_order_confirmation(order)
        EmailManager.notify_admin_new_order(order)
        PushManager.notify_admin_new_order(order)
    except Exception:
        from flask import current_app
        current_app.logger.exception(
            f"Order notifications failed for order {order.id} (order persisted)"
        )

    # 12b. Broadcast dostępności do kupujących (rezerwacje usunięte → produkty wolne)
    page_id = page.id
    try:
        from modules.offers.socket_events import broadcast_availability_update, _schedule_expiry_timer
        broadcast_availability_update(page_id)
        _schedule_expiry_timer(page_id)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f"Broadcast availability failed for page {page_id}: {e}")

    # 12c. Emit Socket.IO events to LIVE dashboard
    try:
        from modules.offers.socket_events import emit_new_order, emit_stats_update
        from utils.offer_closure import get_live_summary

        # Build order data for real-time display
        order_items_list = []
        for item in order.items:
            order_items_list.append({
                'product_name': item.product_name,
                'quantity': item.quantity,
                'price': float(item.price),
                'total': float(item.total),
                'is_full_set': item.is_full_set,
                'is_custom': item.is_custom,
                'is_bonus': item.is_bonus,
            })

        emit_new_order(page.id, {
            'id': order.id,
            'order_number': order.order_number,
            'customer_name': f'{user.first_name} {user.last_name}'.strip() or user.email,
            'customer_email': user.email,
            'total_amount': float(order.total_amount),
            'item_count': total_items_count,
            'items': order_items_list,
            'created_at': iso_utc(order.created_at),
            'payment_badge': order.payment_badge,
        })

        # Get full live summary (stats + sets + products) and emit
        live = get_live_summary(page.id, include_financials=True)

        emit_stats_update(page.id, {
            'total_orders': live['total_orders'],
            'unique_customers': live['unique_customers'],
            'total_revenue': live.get('total_revenue', 0),
            'avg_order_value': live.get('avg_order_value', 0),
            'total_items': live['total_items'],
            'active_reservations': live['active_reservations'],
            'sets': live['sets'],
            'products_aggregated': live['products_aggregated'],
            'order_timestamps': live.get('order_timestamps', []),
        })
    except Exception as e:
        # Don't fail the order if Socket.IO emit fails
        import logging
        logging.getLogger(__name__).error(f"Socket.IO emit failed for page {page.id}: {str(e)}")

    # 12d. Achievement hook: order placed
    try:
        from flask import request as flask_request
        from modules.achievements.services import AchievementService
        page_entered_at = None
        try:
            page_entered_at = flask_request.form.get('page_entered_at', type=float)
        except Exception:
            pass
        AchievementService().check_event(user, 'order_placed', {
            'items_count': total_items_count,
            'total_amount': float(order.total_amount),
            'is_offer': True,
            'offer_page_starts_at': page.starts_at,
            'page_entered_at': page_entered_at,
        })
    except Exception:
        pass

    # 13. Return success
    return True, {
        'order_id': order.id,
        'order_number': order.order_number,
        'total_amount': float(order.total_amount),
        'items_count': total_items_count,
        'items': build_ga_items(order.id),
    }


# ============================================
# Pre-order: Place Order (no reservations)
# ============================================

def preorder_page_product_ids(page, only_purchasable=True):
    """Zbiór product_id zamawialnych na stronie pre-order (walidacja przynależności).

    Parytet z templatem order_page_preorder.html: zamawialne są wyłącznie sekcje
    'product' (section.product_id) i 'variant_group' (produkty grupy wariantowej).
    Sekcje 'set' nie są renderowane na pre-order, a produkt bonusowy dodaje serwis
    (is_bonus) — nie wchodzi przez koszyk. Bez filtra is_active: aktywność to
    osobna walidacja (validate-cart raportuje ją precyzyjnie jako 'inactive').

    Args:
        page: OfferPage
        only_purchasable: True (domyślnie) — tylko sekcje w stanie 'active'.
            False — wszystkie sekcje strony, niezależnie od display_state
            (używane do odróżnienia "produktu spoza strony" od "wyprzedanego").
    """
    from .models import OfferSection

    allowed = set()
    query = OfferSection.query.filter(
        OfferSection.offer_page_id == page.id,
        OfferSection.section_type.in_(('product', 'variant_group')),
    )
    if only_purchasable:
        query = query.filter(OfferSection.display_state == 'active')

    for section in query.all():
        if section.section_type == 'product':
            if section.product_id:
                allowed.add(section.product_id)
        else:
            for product in section.get_variant_group_products():
                allowed.add(product.id)
    return allowed


def place_preorder_order(page, cart_items, order_note=None, user=None):
    """
    Place a pre-order from offer page (no reservations, no limits).

    Args:
        page (OfferPage): Offer page object (page_type='preorder')
        cart_items (list): [{'product_id': int, 'quantity': int}, ...]
        order_note (str, optional): Order note
        user (User, optional): Authenticated user; fallback to flask_login.current_user
            (potrzebne dla mobile API E4 — JWT, bez sesji Flask-Login)

    Returns:
        tuple: (success: bool, result: dict)
    """
    from modules.products.models import Product
    from .models import OfferSection, OfferSetBonus, OfferBonusRequiredProduct

    if user is None:
        from flask_login import current_user as _cu
        user = _cu._get_current_object()

    # 0. Koniec sprzedaży pilnowany w serwisie (status zmienia się leniwie)
    if not page.can_order:
        return False, dict(PAGE_NOT_ACTIVE)

    # 1. Validate cart items
    if not cart_items:
        return False, {'error': 'empty_cart', 'message': 'Koszyk jest pusty'}

    # Ilość: liczba całkowita >= 1 (śmieci/ułamki/ujemne odpadają jak quantity=0)
    cart_items = [
        {**item, 'quantity': parse_quantity(item.get('quantity'), default=None) or 0}
        for item in cart_items if isinstance(item, dict)
    ]

    # Filter valid items (przynależność: pre-order tylko na produkty z sekcji strony —
    # obcy product_id traktowany jak nieistniejący; wszystkie obce -> empty_cart)
    allowed_product_ids = preorder_page_product_ids(page)
    on_page_product_ids = preorder_page_product_ids(page, only_purchasable=False)

    # Produkty z sekcji przełączonych na "Sold-out"/"Ukryta" — klient mógł mieć je
    # w koszyku sprzed zmiany. Nie wycinamy ich po cichu, tylko mówimy wprost.
    blocked_ids = {
        item['product_id'] for item in cart_items
        if item.get('product_id') and item.get('quantity', 0) > 0
        and item['product_id'] in on_page_product_ids
        and item['product_id'] not in allowed_product_ids
    }
    if blocked_ids:
        blocked_names = [
            p.name for p in Product.query.filter(Product.id.in_(blocked_ids)).all()
        ]
        return False, {
            'error': 'items_unavailable',
            'message': 'Te produkty nie są już dostępne: ' + ', '.join(blocked_names),
            'product_ids': sorted(blocked_ids),
        }

    cart_items = [item for item in cart_items
                  if item.get('product_id') and item.get('quantity', 0) > 0
                  and item['product_id'] in allowed_product_ids]
    if not cart_items:
        return False, {'error': 'empty_cart', 'message': 'Koszyk jest pusty'}

    # 2. Validate order type (numer nadajemy po flushu, z ID rekordu)
    try:
        get_order_prefix('pre_order')
    except Exception as e:
        return False, {'error': 'order_number_failed', 'message': str(e)}

    # 3. Create order
    order = Order(
        order_number=order_number_placeholder(),
        order_type='pre_order',
        user_id=user.id,
        status='nowe',
        offer_page_id=page.id,
        offer_page_name=page.name,
        payment_stages=page.payment_stages,
        notes=order_note,
        total_amount=Decimal('0.00')
    )

    db.session.add(order)
    db.session.flush()
    order_number = assign_order_number(order, 'pre_order')

    # 4. Create order items
    total_amount = Decimal('0.00')
    total_items_count = 0

    for item_data in cart_items:
        product = db.session.get(Product, item_data['product_id'])
        if not product:
            continue

        # Validate size selection
        if product.sizes and not item_data.get('selected_size'):
            db.session.rollback()
            return False, {
                'error': 'size_required',
                'message': f'Wybierz rozmiar dla produktu: {product.name}',
                'product_name': product.name
            }

        quantity = int(item_data['quantity'])
        price = product.sale_price if product.sale_price else product.price
        item_total = Decimal(str(price)) * quantity

        order_item = OrderItem(
            order_id=order.id,
            product_id=product.id,
            quantity=quantity,
            price=Decimal(str(price)),
            total=item_total,
            selected_size=item_data.get('selected_size'),
        )
        db.session.add(order_item)

        total_amount += item_total
        total_items_count += quantity

    # 5. Evaluate bonuses from 'bonus' sections
    bonus_sections = OfferSection.query.filter_by(
        offer_page_id=page.id,
        section_type='bonus',
        display_state='active'
    ).all()

    for section in bonus_sections:
        bonus = OfferSetBonus.query.filter_by(section_id=section.id, is_active=True).first()
        if not bonus or not bonus.bonus_product_id:
            continue

        earned = 0

        if bonus.trigger_type == 'buy_products':
            # Check if customer bought all required products
            required = OfferBonusRequiredProduct.query.filter_by(bonus_id=bonus.id).all()
            if required:
                ratios = []
                for rp in required:
                    bought_qty = sum(
                        item['quantity'] for item in cart_items
                        if item['product_id'] == rp.product_id
                    )
                    if rp.min_quantity > 0:
                        ratios.append(bought_qty // rp.min_quantity)
                    else:
                        ratios.append(bought_qty)
                earned = min(ratios) if ratios else 0
                if not bonus.repeatable:
                    earned = min(earned, 1)

        elif bonus.trigger_type == 'price_threshold':
            if bonus.threshold_value and float(total_amount) >= float(bonus.threshold_value):
                if bonus.repeatable:
                    earned = int(float(total_amount) / float(bonus.threshold_value))
                else:
                    earned = 1

        elif bonus.trigger_type == 'quantity_threshold':
            if bonus.threshold_value and total_items_count >= int(bonus.threshold_value):
                if bonus.repeatable:
                    earned = total_items_count // int(bonus.threshold_value)
                else:
                    earned = 1

        # Apply max_available limit (exclude cancelled orders)
        if earned > 0 and bonus.max_available:
            from modules.orders.models import Order as OrderModel
            already_given = db.session.query(db.func.coalesce(db.func.sum(OrderItem.quantity), 0)).join(
                OrderModel, OrderItem.order_id == OrderModel.id
            ).filter(
                OrderItem.bonus_source_section_id == section.id,
                OrderItem.is_bonus == True,
                OrderModel.status != 'anulowane'
            ).scalar()
            earned = min(earned, bonus.max_available - int(already_given))

        if earned > 0:
            bonus_item = OrderItem(
                order_id=order.id,
                product_id=bonus.bonus_product_id,
                quantity=bonus.bonus_quantity * earned,
                price=Decimal('0.00'),
                total=Decimal('0.00'),
                is_bonus=True,
                bonus_source_section_id=section.id
            )
            db.session.add(bonus_item)

    # 6. Update total
    order.total_amount = total_amount
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.exception('Order commit failed (preorder)')
        return False, {'error': 'database_error', 'message': DATABASE_ERROR_MESSAGE}

    # 7. Post-order actions
    try:
        log_activity(
            user=user,
            action='order_placed',
            entity_type='order',
            entity_id=order.id,
            new_value=order.order_number,
        )
    except Exception:
        pass

    # Email & push notifications
    try:
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        EmailManager.notify_order_confirmation(order)
        PushManager.notify_order_confirmation(order)
        EmailManager.notify_admin_new_order(order)
        PushManager.notify_admin_new_order(order)
    except Exception:
        pass

    # SocketIO: emit to live dashboard
    try:
        from modules.offers.socket_events import emit_new_order, emit_stats_update
        from utils.offer_closure import get_live_summary

        order_items_list = []
        for item in order.items:
            order_items_list.append({
                'product_name': item.product_name,
                'quantity': item.quantity,
                'price': float(item.price),
                'total': float(item.total),
                'is_full_set': False,
                'is_custom': item.is_custom,
                'is_bonus': item.is_bonus,
            })

        emit_new_order(page.id, {
            'id': order.id,
            'order_number': order.order_number,
            'customer_name': f'{user.first_name} {user.last_name}'.strip() or user.email,
            'customer_email': user.email,
            'total_amount': float(order.total_amount),
            'item_count': total_items_count,
            'items': order_items_list,
            'created_at': iso_utc(order.created_at),
            'payment_badge': order.payment_badge,
        })

        live = get_live_summary(page.id, include_financials=True)
        emit_stats_update(page.id, {
            'total_orders': live['total_orders'],
            'unique_customers': live['unique_customers'],
            'total_revenue': live.get('total_revenue', 0),
            'avg_order_value': live.get('avg_order_value', 0),
            'total_items': live['total_items'],
            'active_reservations': live['active_reservations'],
            'sets': live['sets'],
            'products_aggregated': live['products_aggregated'],
            'order_timestamps': live.get('order_timestamps', []),
        })
    except Exception:
        pass

    # 8. Check achievements
    try:
        from modules.achievements.services import AchievementService
        AchievementService().check_event(user, 'order_placed', {
            'items_count': total_items_count,
            'total_amount': float(order.total_amount),
            'is_offer': True,
            'offer_page_starts_at': page.starts_at,
        })
    except Exception:
        pass

    # 9. Return success
    return True, {
        'order_id': order.id,
        'order_number': order.order_number,
        'total_amount': float(order.total_amount),
        'items_count': total_items_count,
        'items': build_ga_items(order.id),
    }
