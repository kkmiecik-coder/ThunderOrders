"""
Admin Statistics Routes
Endpointy API i widok strony statystyk admina.
Każda zakładka ładuje dane via AJAX (lazy loading).
"""

from flask import render_template, request, jsonify
from flask_login import login_required
from modules.admin import admin_bp
from utils.decorators import role_required
from extensions import db
from modules.auth.models import User
from modules.orders.models import Order, OrderItem, OrderShipment, ShippingRequest, ShippingRequestOrder, PaymentConfirmation
from modules.orders.review_models import DeliveryReview
from modules.orders.wms_utils import COURIER_NAMES
from modules.products.models import Product, ProxyOrder, ProxyOrderItem, PolandOrder, PolandOrderItem
from modules.offers.models import OfferPage
from sqlalchemy import func, desc, asc, case
from datetime import timedelta
from decimal import Decimal
from utils.timeutil import bucket_by_pl_day, pl_day_bounds_utc, pl_today, to_pl


# ========================================
# Pomocnicze funkcje
# ========================================

def _parse_range(range_param):
    """Zwraca (start_date, end_date) na podstawie parametru zakresu."""
    today = pl_today()
    end_date = today

    if range_param == '7d':
        start_date = today - timedelta(days=6)
    elif range_param == '14d':
        start_date = today - timedelta(days=13)
    elif range_param == '30d':
        start_date = today - timedelta(days=29)
    elif range_param == '3m':
        start_date = today - timedelta(days=89)
    elif range_param == '12m':
        start_date = today - timedelta(days=364)
    elif range_param == 'ytd':
        start_date = today.replace(month=1, day=1)
    else:
        start_date = today - timedelta(days=6)

    return start_date, end_date


def _format_currency(value):
    """Formatuje wartość jako PLN z separatorem tysięcy."""
    if value is None:
        value = 0
    val = float(value)
    if val >= 1000:
        return f"{val:,.2f} PLN".replace(",", " ")
    return f"{val:.2f} PLN"


def _pl_days_filter(column, start_date, end_date):
    """Warunki SQL: chwila w polskich dobach od `start_date` do `end_date` włącznie."""
    range_start, _ = pl_day_bounds_utc(start_date)
    _, range_end = pl_day_bounds_utc(end_date)
    return column >= range_start, column < range_end


def _generate_date_labels(start_date, end_date):
    """Generuje listę dat (labels) i dat do filtrowania."""
    dates = []
    current = start_date
    while current <= end_date:
        dates.append(current)
        current += timedelta(days=1)
    return dates


# ========================================
# Widok główny
# ========================================

@admin_bp.route('/statistics')
@login_required
@role_required('admin', 'mod')
def statistics():
    """Strona statystyk - renderuje shell z zakładkami."""
    return render_template(
        'admin/statistics/index.html',
        title='Statystyki'
    )


# ========================================
# API: Przychody
# ========================================

@admin_bp.route('/statistics/api/revenue')
@login_required
@role_required('admin', 'mod')
def statistics_revenue():
    """Dane dla zakładki Przychody."""
    range_param = request.args.get('range', '30d')
    start_date, end_date = _parse_range(range_param)
    today = pl_today()
    # Doby polskie jako zakresy UTC (w bazie leży UTC)
    today_start, today_end = pl_day_bounds_utc(today)
    week_start, _ = pl_day_bounds_utc(today - timedelta(days=6))
    month_start, _ = pl_day_bounds_utc(today.replace(day=1))

    # KPI: Przychód dziś
    revenue_today = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(
        Order.created_at >= today_start,
        Order.created_at < today_end,
        Order.status != 'anulowane'
    ).scalar() or Decimal('0')

    # KPI: Przychód ten tydzień
    revenue_week = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(
        Order.created_at >= week_start,
        Order.status != 'anulowane'
    ).scalar() or Decimal('0')

    # KPI: Przychód ten miesiąc
    revenue_month = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(
        Order.created_at >= month_start,
        Order.status != 'anulowane'
    ).scalar() or Decimal('0')

    # Wykres liniowy: przychody w czasie
    dates = _generate_date_labels(start_date, end_date)
    chart_labels = []
    chart_values = []

    # Kwoty z zakresu za jednym razem, dni liczone po polsku w Pythonie
    revenue_by_day = bucket_by_pl_day(db.session.query(
        Order.created_at, Order.total_amount
    ).filter(
        *_pl_days_filter(Order.created_at, start_date, end_date),
        Order.status != 'anulowane'
    ).all())

    for d in dates:
        chart_labels.append(d.strftime('%d.%m'))
        chart_values.append(float(sum(revenue_by_day.get(d, []))))

    # Tabela: Top 10 dni z najwyższym przychodem (cała historia - kubełki po polsku w Pythonie)
    all_days = bucket_by_pl_day(db.session.query(
        Order.created_at, Order.total_amount
    ).filter(
        Order.status != 'anulowane'
    ).all())
    top_days = sorted(all_days.items(), key=lambda day: sum(day[1]), reverse=True)[:10]

    top_days_rows = []
    for day, amounts in top_days:
        top_days_rows.append([
            str(day),
            _format_currency(sum(amounts)),
            len(amounts)
        ])

    # Metryki dodatkowe
    total_orders_non_cancelled = Order.query.filter(Order.status != 'anulowane').count()
    total_revenue = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(Order.status != 'anulowane').scalar() or Decimal('0')

    avg_order_value = float(total_revenue) / total_orders_non_cancelled if total_orders_non_cancelled > 0 else 0

    # Średnia marża z produktów które mają margin
    avg_margin = db.session.query(
        func.avg(Product.margin)
    ).filter(Product.margin.isnot(None)).scalar() or 0

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Przychód dziś', 'value': _format_currency(revenue_today), 'raw': float(revenue_today)},
            {'label': 'Przychód ten tydzień', 'value': _format_currency(revenue_week), 'raw': float(revenue_week)},
            {'label': 'Przychód ten miesiąc', 'value': _format_currency(revenue_month), 'raw': float(revenue_month)},
        ],
        'charts': {
            'main': {'labels': chart_labels, 'values': chart_values}
        },
        'tables': [{
            'title': 'Top 10 dni z najwyższym przychodem',
            'headers': ['Data', 'Przychód', 'Zamówień'],
            'rows': top_days_rows
        }],
        'metrics': {
            'avg_order_value': _format_currency(avg_order_value),
            'avg_margin': f"{float(avg_margin):.1f}%"
        }
    })


# ========================================
# API: Zamówienia
# ========================================

@admin_bp.route('/statistics/api/orders')
@login_required
@role_required('admin', 'mod')
def statistics_orders():
    """Dane dla zakładki Zamówienia."""
    range_param = request.args.get('range', '30d')
    start_date, end_date = _parse_range(range_param)

    # KPI
    total_orders = Order.query.count()
    in_progress = Order.query.filter(
        Order.status.in_(['nowe', 'oczekujace', 'w_realizacji', 'spakowane'])
    ).count()
    cancelled = Order.query.filter(Order.status == 'anulowane').count()

    # Wykres słupkowy: zamówienia per dzień
    dates = _generate_date_labels(start_date, end_date)
    orders_by_day = bucket_by_pl_day(db.session.query(
        Order.created_at, Order.id
    ).filter(
        *_pl_days_filter(Order.created_at, start_date, end_date)
    ).all())

    bar_labels = [d.strftime('%d.%m') for d in dates]
    bar_values = [len(orders_by_day.get(d, [])) for d in dates]

    # Wykres kołowy: podział po typach
    type_counts = db.session.query(
        Order.order_type,
        func.count(Order.id)
    ).group_by(Order.order_type).all()

    type_labels_map = {
        'on_hand': 'On-Hand',
        'pre_order': 'Pre-Order',
        'exclusive': 'Exclusive'
    }
    pie_type_labels = [type_labels_map.get(t[0], t[0] or 'Brak') for t in type_counts]
    pie_type_values = [t[1] for t in type_counts]

    # Wykres kołowy: podział po statusach
    status_counts = db.session.query(
        Order.status,
        func.count(Order.id)
    ).group_by(Order.status).all()

    pie_status_labels = [s[0] or 'Brak' for s in status_counts]
    pie_status_values = [s[1] for s in status_counts]

    # Metryki
    total_non_cancelled = Order.query.filter(Order.status != 'anulowane').count()
    total_revenue = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(Order.status != 'anulowane').scalar() or Decimal('0')
    avg_order = float(total_revenue) / total_non_cancelled if total_non_cancelled > 0 else 0

    # % w pełni opłaconych
    from modules.orders.platnosci import brakujace_wplaty
    wplaty, brakuje = brakujace_wplaty()
    fully_paid = db.session.query(func.count(Order.id)).outerjoin(
        wplaty, wplaty.c.order_id == Order.id
    ).filter(
        Order.status != 'anulowane',
        brakuje == 0
    ).scalar() or 0
    pct_fully_paid = (fully_paid / total_non_cancelled * 100) if total_non_cancelled > 0 else 0

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Łącznie zamówień', 'value': str(total_orders), 'raw': total_orders},
            {'label': 'W realizacji', 'value': str(in_progress), 'raw': in_progress},
            {'label': 'Anulowane', 'value': str(cancelled), 'raw': cancelled},
        ],
        'charts': {
            'bar': {'labels': bar_labels, 'values': bar_values},
            'pie_types': {'labels': pie_type_labels, 'values': pie_type_values},
            'pie_statuses': {'labels': pie_status_labels, 'values': pie_status_values},
        },
        'metrics': {
            'avg_order_value': _format_currency(avg_order),
            'pct_fully_paid': f"{pct_fully_paid:.1f}%"
        }
    })


# ========================================
# API: Produkty
# ========================================

@admin_bp.route('/statistics/api/products')
@login_required
@role_required('admin', 'mod')
def statistics_products():
    """Dane dla zakładki Produkty."""
    # KPI
    active_products = Product.query.filter_by(is_active=True).count()

    total_sold = db.session.query(
        func.coalesce(func.sum(OrderItem.quantity), 0)
    ).join(Order, Order.id == OrderItem.order_id).filter(
        Order.status != 'anulowane'
    ).scalar() or 0

    total_product_revenue = db.session.query(
        func.coalesce(func.sum(OrderItem.total), 0)
    ).join(Order, Order.id == OrderItem.order_id).filter(
        Order.status != 'anulowane'
    ).scalar() or Decimal('0')

    # Tabela: Top 20 bestselerów
    bestsellers = db.session.query(
        Product.name,
        Product.sku,
        func.sum(OrderItem.quantity).label('total_sold'),
        func.sum(OrderItem.total).label('total_revenue')
    ).join(
        OrderItem, OrderItem.product_id == Product.id
    ).join(
        Order, Order.id == OrderItem.order_id
    ).filter(
        Order.status != 'anulowane'
    ).group_by(
        Product.id, Product.name, Product.sku
    ).order_by(desc('total_sold')).limit(20).all()

    bestsellers_rows = []
    for b in bestsellers:
        bestsellers_rows.append([
            b.name,
            b.sku or '-',
            int(b.total_sold),
            _format_currency(b.total_revenue)
        ])

    # Tabela: Najgorzej sprzedające się (aktywne, ale 0 lub mało sprzedaży)
    # Subquery: produkty z ich sprzedażą
    sold_subq = db.session.query(
        OrderItem.product_id,
        func.sum(OrderItem.quantity).label('qty')
    ).join(Order, Order.id == OrderItem.order_id).filter(
        Order.status != 'anulowane',
        OrderItem.product_id.isnot(None)
    ).group_by(OrderItem.product_id).subquery()

    worst_sellers = db.session.query(
        Product.name,
        Product.sku,
        func.coalesce(sold_subq.c.qty, 0).label('total_sold')
    ).outerjoin(
        sold_subq, sold_subq.c.product_id == Product.id
    ).filter(
        Product.is_active == True
    ).order_by(asc('total_sold')).limit(20).all()

    worst_rows = []
    for w in worst_sellers:
        worst_rows.append([
            w.name,
            w.sku or '-',
            int(w.total_sold)
        ])

    # Wykres słupkowy: Top 10 produktów per przychód
    top_revenue = db.session.query(
        Product.name,
        func.sum(OrderItem.total).label('revenue')
    ).join(
        OrderItem, OrderItem.product_id == Product.id
    ).join(
        Order, Order.id == OrderItem.order_id
    ).filter(
        Order.status != 'anulowane'
    ).group_by(
        Product.id, Product.name
    ).order_by(desc('revenue')).limit(10).all()

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Aktywne produkty', 'value': str(active_products), 'raw': active_products},
            {'label': 'Łączna sprzedaż (szt.)', 'value': str(int(total_sold)), 'raw': int(total_sold)},
            {'label': 'Łączny przychód', 'value': _format_currency(total_product_revenue), 'raw': float(total_product_revenue)},
        ],
        'charts': {
            'bar_revenue': {
                'labels': [r.name[:30] for r in top_revenue],
                'values': [float(r.revenue) for r in top_revenue]
            }
        },
        'tables': [
            {
                'title': 'Top 20 bestselerów',
                'headers': ['Nazwa', 'SKU', 'Sprzedanych szt.', 'Przychód'],
                'rows': bestsellers_rows
            },
            {
                'title': 'Najgorzej sprzedające się produkty',
                'headers': ['Nazwa', 'SKU', 'Sprzedanych szt.'],
                'rows': worst_rows
            }
        ]
    })


# ========================================
# API: Klienci
# ========================================

@admin_bp.route('/statistics/api/clients')
@login_required
@role_required('admin', 'mod')
def statistics_clients():
    """Dane dla zakładki Klienci."""
    range_param = request.args.get('range', '30d')
    start_date, end_date = _parse_range(range_param)
    today = pl_today()
    month_start, _ = pl_day_bounds_utc(today.replace(day=1))

    # KPI
    total_clients = User.query.filter_by(role='client').count()
    active_clients = User.query.filter_by(role='client', is_active=True).count()
    new_this_month = User.query.filter(
        User.role == 'client',
        User.created_at >= month_start
    ).count()

    # Wykres liniowy: rejestracje w czasie
    dates = _generate_date_labels(start_date, end_date)
    regs_by_day = bucket_by_pl_day(db.session.query(
        User.created_at, User.id
    ).filter(
        User.role == 'client',
        *_pl_days_filter(User.created_at, start_date, end_date)
    ).all())

    chart_labels = [d.strftime('%d.%m') for d in dates]
    chart_values = [len(regs_by_day.get(d, [])) for d in dates]

    # Tabela: Top 10 klientów per wydana kwota
    top_clients = db.session.query(
        User.first_name,
        User.last_name,
        User.email,
        func.count(Order.id).label('orders_count'),
        func.sum(Order.total_amount).label('total_spent')
    ).join(
        Order, Order.user_id == User.id
    ).filter(
        User.role == 'client',
        Order.status != 'anulowane'
    ).group_by(
        User.id, User.first_name, User.last_name, User.email
    ).order_by(desc('total_spent')).limit(10).all()

    top_clients_rows = []
    for c in top_clients:
        top_clients_rows.append([
            f"{c.first_name} {c.last_name}",
            c.email,
            c.orders_count,
            _format_currency(c.total_spent)
        ])

    # Metryki
    # Średnia wartość klienta (łączny przychód / klientów z zamówieniami)
    clients_with_orders = db.session.query(
        func.count(func.distinct(Order.user_id))
    ).filter(
        Order.status != 'anulowane',
        Order.user_id.isnot(None)
    ).scalar() or 0

    total_rev = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(Order.status != 'anulowane', Order.user_id.isnot(None)).scalar() or Decimal('0')

    avg_client_value = float(total_rev) / clients_with_orders if clients_with_orders > 0 else 0

    # % klientów z >1 zamówieniem
    repeat_clients = db.session.query(
        func.count()
    ).select_from(
        db.session.query(
            Order.user_id
        ).filter(
            Order.status != 'anulowane',
            Order.user_id.isnot(None)
        ).group_by(Order.user_id).having(func.count(Order.id) > 1).subquery()
    ).scalar() or 0

    pct_repeat = (repeat_clients / clients_with_orders * 100) if clients_with_orders > 0 else 0

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Łącznie klientów', 'value': str(total_clients), 'raw': total_clients},
            {'label': 'Aktywnych', 'value': str(active_clients), 'raw': active_clients},
            {'label': 'Nowych (ten miesiąc)', 'value': str(new_this_month), 'raw': new_this_month},
        ],
        'charts': {
            'main': {'labels': chart_labels, 'values': chart_values}
        },
        'tables': [{
            'title': 'Top 10 klientów per wydana kwota',
            'headers': ['Imię i nazwisko', 'Email', 'Zamówień', 'Wydano'],
            'rows': top_clients_rows
        }],
        'metrics': {
            'avg_client_value': _format_currency(avg_client_value),
            'pct_repeat': f"{pct_repeat:.1f}%"
        }
    })


# ========================================
# API: Offers
# ========================================

@admin_bp.route('/statistics/api/offers')
@login_required
@role_required('admin', 'mod')
def statistics_exclusive():
    """Dane dla zakładki Strony sprzedaży."""
    # KPI
    total_pages = OfferPage.query.count()
    active_pages = OfferPage.query.filter_by(status='active').count()

    total_offer_revenue = db.session.query(
        func.coalesce(func.sum(Order.total_amount), 0)
    ).filter(
        Order.offer_page_id.isnot(None),
        Order.status != 'anulowane'
    ).scalar() or Decimal('0')

    # Tabela: porównanie stron
    pages = OfferPage.query.all()
    pages_rows = []
    chart_labels = []
    chart_values = []

    for page in pages:
        page_orders = Order.query.filter(
            Order.offer_page_id == page.id,
            Order.status != 'anulowane'
        )
        orders_count = page_orders.count()
        page_revenue = db.session.query(
            func.coalesce(func.sum(Order.total_amount), 0)
        ).filter(
            Order.offer_page_id == page.id,
            Order.status != 'anulowane'
        ).scalar() or Decimal('0')

        avg_value = float(page_revenue) / orders_count if orders_count > 0 else 0

        status_map = {
            'draft': 'Szkic',
            'scheduled': 'Zaplanowana',
            'active': 'Aktywna',
            'paused': 'Wstrzymana',
            'ended': 'Zakończona'
        }

        pages_rows.append([
            page.name,
            status_map.get(page.status, page.status),
            orders_count,
            _format_currency(page_revenue),
            _format_currency(avg_value)
        ])

        if float(page_revenue) > 0:
            chart_labels.append(page.name[:25])
            chart_values.append(float(page_revenue))

    # Sortuj tabelę po przychodzie (malejąco)
    pages_rows.sort(key=lambda x: float(x[3].replace(' PLN', '').replace(' ', '').replace(',', '.')), reverse=True)

    # Sortuj wykres i ogranicz do top 10
    combined = sorted(zip(chart_labels, chart_values), key=lambda x: x[1], reverse=True)[:10]
    if combined:
        chart_labels, chart_values = zip(*combined)
        chart_labels = list(chart_labels)
        chart_values = list(chart_values)
    else:
        chart_labels = []
        chart_values = []

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Łącznie stron', 'value': str(total_pages), 'raw': total_pages},
            {'label': 'Aktywnych', 'value': str(active_pages), 'raw': active_pages},
            {'label': 'Łączny przychód ze stron sprzedaży', 'value': _format_currency(total_offer_revenue), 'raw': float(total_offer_revenue)},
        ],
        'charts': {
            'bar_revenue': {'labels': chart_labels, 'values': chart_values}
        },
        'tables': [{
            'title': 'Porównanie stron sprzedaży',
            'headers': ['Nazwa', 'Status', 'Zamówień', 'Przychód', 'Śr. wartość'],
            'rows': pages_rows
        }]
    })


# ========================================
# Dostawy i opinie (task 869efhwph)
# ========================================

def _bez_paczek_zbiorczych():
    """Warunek SQL „to nie jest paczka zbiorcza" dla zapytań po ShippingRequest.

    Jednostką zakładki Wysyłka jest ZLECENIE KLIENTA — raportuje, ile wysyłek
    zamówili klienci. Paczka zbiorcza jest bytem magazynowym: powstaje OBOK zleceń
    źródłowych, które nadal są tym, co klient widzi w panelu. Dlatego z licznika
    wypada ONA, a nie źródła — inaczej scalenie dwóch zleceń zamieniałoby dwie
    zamówione wysyłki na jedną i zaniżało KPI wstecz.
    (Kafelki alertowe dashboardu liczą odwrotnie i słusznie: tam jednostką jest
    paczka do obsłużenia przez admina — patrz `get_shipping_alert_counts`
    w modules/admin/routes.py.)

    Wydzielone z `statistics_shipping()`, bo ten sam filtr musi obowiązywać
    metryki dostaw obok: `propaguj_na_zrodla` kopiuje `delivered_source` z paczki
    na wszystkie jej źródła, więc bez tego jedna fizyczna przesyłka trzech osób
    dawała cztery trafienia — trzy zlecenia i paczkę. Procent to przeżywał
    (licznik i mianownik puchły proporcjonalnie), ale liczby bezwzględne
    w podpowiedzi „X z Y dostarczonych zleceń" były zawyżone i nie zgadzały się
    z `total_requests` na sąsiednim kafelku.
    """
    zbiorcze_ids = db.session.query(ShippingRequest.consolidated_into_id).filter(
        ShippingRequest.consolidated_into_id.isnot(None)).scalar_subquery()
    return ~ShippingRequest.id.in_(zbiorcze_ids)


def statystyki_dostaw():
    """Metryki potwierdzeń dostawy i opinii (task 869efhwph).

    Udział potwierdzeń klienta wobec domknięć automatu jest tu miarą najważniejszą:
    mówi, czy mechanizm angażowania klienta w ogóle działa, czy tylko automat po cichu
    zamyka wszystko za niego.

    Jednostką jest ZLECENIE KLIENTA — dokładnie ta sama co w `total_requests`
    i `pending_requests` obok, i ta sama, którą podpowiedź pod kafelkiem nazywa
    „dostarczonych zleceń" (patrz buildDeliveryWidget w statistics.js). Dlatego
    z liczników wypada sama paczka zbiorcza, a jej zlecenia źródłowe zostają —
    uzasadnienie w komentarzu przy `nie_paczka_zbiorcza` w statistics_shipping().
    """
    rozklad = {i: 0 for i in range(1, 6)}
    for ocena, ile in (
        db.session.query(DeliveryReview.rating, func.count(DeliveryReview.id))
        .group_by(DeliveryReview.rating).all()
    ):
        rozklad[int(ocena)] = int(ile)

    liczba_opinii = sum(rozklad.values())
    srednia = None
    if liczba_opinii:
        srednia = sum(ocena * ile for ocena, ile in rozklad.items()) / liczba_opinii

    nie_paczka_zbiorcza = _bez_paczek_zbiorczych()
    przez_klienta = ShippingRequest.query.filter(
        ShippingRequest.delivered_source == 'klient', nie_paczka_zbiorcza).count()
    automatem = ShippingRequest.query.filter(
        ShippingRequest.delivered_source == 'auto', nie_paczka_zbiorcza).count()
    razem = przez_klienta + automatem

    return {
        'srednia_ocena': srednia,
        'liczba_opinii': liczba_opinii,
        'rozklad': rozklad,
        'potwierdzone_przez_klienta': przez_klienta,
        'domkniete_automatem': automatem,
        'udzial_potwierdzen': round(przez_klienta / razem * 100, 1) if razem else 0.0,
    }


# ========================================
# API: Wysyłka
# ========================================

@admin_bp.route('/statistics/api/shipping')
@login_required
@role_required('admin', 'mod')
def statistics_shipping():
    """Dane dla zakładki Wysyłka.

    Ta sama zakładka niesie też metryki potwierdzeń dostawy (`statystyki_dostaw()`,
    task 869efhwph) — strona statystyk nie renderuje kafelków po stronie serwera
    (wszystkie zakładki, w tym ta, ładują dane przez AJAX, patrz statistics.js),
    więc `delivery_stats` nie trafia do render_template, tylko do tego samego JSON-a
    co reszta zakładki Wysyłka. Miejsce jak najbardziej trafne: to zlecenia wysyłki
    (ShippingRequest.delivered_source) są tu jednostką liczoną.
    """
    # Jednostką liczników zleceń w TEJ zakładce (KPI „Łącznie"/„Oczekujących",
    # tabela na dole, metryki dostaw) jest ZLECENIE KLIENTA — uzasadnienie
    # i definicja filtra w `_bez_paczek_zbiorczych()`. Oba wykresy kołowe liczą
    # w innych jednostkach (zamówienie i przesyłka OrderShipment), więc ten filtr
    # ich nie dotyczy — patrz komentarze przy nich.
    nie_paczka_zbiorcza = _bez_paczek_zbiorczych()

    total_requests = ShippingRequest.query.filter(nie_paczka_zbiorcza).count()
    # "Oczekujących" = wszystko PRZED wysyłką, czyli oba statusy przedpłatne
    # (czeka na wycenę i czeka na opłacenie). 'wycenione' nie istnieje w
    # shipping_request_statuses — to był literówkowy slug, który nigdy nic
    # nie liczył. Właściwa para jest już użyta w UNPAID_SR_STATUSES
    # (modules/orders/wms_utils.py).
    pending_requests = ShippingRequest.query.filter(
        ShippingRequest.status.in_(['czeka_na_wycene', 'czeka_na_oplacenie']),
        nie_paczka_zbiorcza,
    ).count()
    # Suma kosztów idzie z ZAMÓWIEŃ, nie z `ShippingRequest.total_shipping_cost`.
    # Ta kolumna zapisuje się wyłącznie na aktualnie edytowanym zleceniu, a konsolidacja
    # ani jej nie przenosi na paczkę, ani nie zeruje na źródłach: zlecenia wycenione
    # PRZED scaleniem trzymają swoje kwoty, a paczka ma NULL. Każdy filtr po
    # `consolidated_into_id` gubił wtedy albo kwoty źródeł, albo (bez filtra) liczył je
    # drugi raz po ponownej wycenie paczki. Zamówienie ma dokładnie jeden wiersz junction
    # niezależnie od tego, czy i kiedy nastąpiła konsolidacja — suma po zamówieniach jest
    # więc na moment scalenia odporna.
    total_shipping_cost = db.session.query(
        func.coalesce(func.sum(Order.shipping_cost), 0)
    ).filter(
        Order.id.in_(db.session.query(ShippingRequestOrder.order_id).scalar_subquery())
    ).scalar() or Decimal('0')

    # Wykres kołowy: metody dostawy (z zamówień)
    delivery_counts = db.session.query(
        Order.delivery_method,
        func.count(Order.id)
    ).filter(
        Order.delivery_method.isnot(None),
        Order.status != 'anulowane'
    ).group_by(Order.delivery_method).all()

    delivery_labels_map = {
        'kurier': 'Kurier',
        'paczkomat': 'Paczkomat',
        'odbior_osobisty': 'Odbiór osobisty',
        'poczta': 'Poczta'
    }
    pie_delivery_labels = [delivery_labels_map.get(d[0], d[0]) for d in delivery_counts]
    pie_delivery_values = [d[1] for d in delivery_counts]

    # Wykres kołowy: kurierzy (z OrderShipment)
    courier_counts = db.session.query(
        OrderShipment.courier,
        func.count(OrderShipment.id)
    ).group_by(OrderShipment.courier).all()

    # Kanoniczna mapa (wms_utils.COURIER_NAMES) zamiast kolejnej kopii literału:
    # lokalna nie miała klucza 'pocztex', więc etykieta na wykresie „Kurierzy"
    # pokazywała surowy slug obok czytelnych nazw pozostałych kurierów.
    pie_courier_labels = [COURIER_NAMES.get(c[0], c[0]) for c in courier_counts]
    pie_courier_values = [c[1] for c in courier_counts]

    # Tabela: ostatnie zlecenia wysyłki — ta sama jednostka co KPI licznikowe wyżej
    # (ZLECENIE KLIENTA, patrz `_bez_paczek_zbiorczych()`), a NIE co wykresy kołowe:
    # tamte liczą zamówienia (`Order.delivery_method`) i przesyłki
    # (`OrderShipment.courier`), więc filtr paczek zbiorczych nie ma się do czego
    # w nich odnieść. Bez tego filtra tabela mieszała paczkę zbiorczą z jej
    # zleceniami źródłowymi, czyli liczyła tę samą fizyczną wysyłkę więcej niż raz.
    recent_requests = ShippingRequest.query.filter(nie_paczka_zbiorcza).order_by(
        desc(ShippingRequest.created_at)
    ).limit(15).all()

    recent_rows = []
    for r in recent_requests:
        recent_rows.append([
            r.request_number,
            r.status_display_name,
            # display_shipping_cost — kolumna `total_shipping_cost` jest pusta na paczkach
            # zbiorczych, więc tabela pokazywała „-" przy zleceniach realnie wycenionych
            # (i rozjeżdżała się z KPI wyżej, które liczy z zamówień).
            _format_currency(r.display_shipping_cost) if r.display_shipping_cost else '-',
            r.orders_count,
            to_pl(r.created_at).strftime('%d.%m.%Y') if r.created_at else '-'
        ])

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Łącznie zleceń wysyłki', 'value': str(total_requests), 'raw': total_requests},
            {'label': 'Oczekujących', 'value': str(pending_requests), 'raw': pending_requests},
            {'label': 'Łączny koszt wysyłki', 'value': _format_currency(total_shipping_cost), 'raw': float(total_shipping_cost)},
        ],
        'charts': {
            'pie_delivery': {'labels': pie_delivery_labels, 'values': pie_delivery_values},
            'pie_couriers': {'labels': pie_courier_labels, 'values': pie_courier_values},
        },
        'delivery': statystyki_dostaw(),
        'tables': [{
            'title': 'Ostatnie zlecenia wysyłki',
            'headers': ['Nr zlecenia', 'Status', 'Koszt', 'Zamówień', 'Data'],
            'rows': recent_rows
        }]
    })


# ========================================
# API: Proxy/Korea
# ========================================

@admin_bp.route('/statistics/api/proxy')
@login_required
@role_required('admin', 'mod')
def statistics_proxy():
    """Dane dla zakładki Proxy/Korea."""
    # KPI
    total_proxy = ProxyOrder.query.count()
    delivered_proxy = ProxyOrder.query.filter_by(status='dostarczone_do_proxy').count()
    total_proxy_cost = db.session.query(
        func.coalesce(func.sum(ProxyOrder.total_amount_pln), 0)
    ).scalar() or Decimal('0')

    # Wykres kołowy: statusy proxy orders
    proxy_statuses = db.session.query(
        ProxyOrder.status,
        func.count(ProxyOrder.id)
    ).group_by(ProxyOrder.status).all()

    proxy_status_map = {
        'zamowiono': 'Zamówiono',
        'dostarczone_do_proxy': 'Dostarczone do proxy',
        'anulowane': 'Anulowane'
    }
    pie_proxy_labels = [proxy_status_map.get(s[0], s[0]) for s in proxy_statuses]
    pie_proxy_values = [s[1] for s in proxy_statuses]

    # Wykres kołowy: statusy poland orders
    poland_statuses = db.session.query(
        PolandOrder.status,
        func.count(PolandOrder.id)
    ).group_by(PolandOrder.status).all()

    poland_status_map = {
        'zamowione': 'Zamówione',
        'urzad_celny': 'Urząd celny',
        'dostarczone_gom': 'Dostarczone (GOM)',
        'anulowane': 'Anulowane'
    }
    pie_poland_labels = [poland_status_map.get(s[0], s[0]) for s in poland_statuses]
    pie_poland_values = [s[1] for s in poland_statuses]

    # Metryki
    avg_shipping_kr = db.session.query(
        func.avg(ProxyOrder.shipping_cost_total)
    ).filter(
        ProxyOrder.shipping_cost_total > 0
    ).scalar() or 0

    avg_customs = db.session.query(
        func.avg(PolandOrder.customs_cost)
    ).filter(
        PolandOrder.customs_cost > 0
    ).scalar() or 0

    return jsonify({
        'success': True,
        'kpis': [
            {'label': 'Łącznie proxy zamówień', 'value': str(total_proxy), 'raw': total_proxy},
            {'label': 'Dostarczone do proxy', 'value': str(delivered_proxy), 'raw': delivered_proxy},
            {'label': 'Łączny koszt', 'value': _format_currency(total_proxy_cost), 'raw': float(total_proxy_cost)},
        ],
        'charts': {
            'pie_proxy': {'labels': pie_proxy_labels, 'values': pie_proxy_values},
            'pie_poland': {'labels': pie_poland_labels, 'values': pie_poland_values},
        },
        'metrics': {
            'avg_shipping_kr': _format_currency(avg_shipping_kr),
            'avg_customs': _format_currency(avg_customs)
        }
    })
