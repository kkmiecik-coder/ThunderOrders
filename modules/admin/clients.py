"""
Admin Clients Module
Zarządzanie klientami w panelu administratora
"""

from flask import render_template, request, redirect, url_for, flash, jsonify, current_app
from markupsafe import escape
from flask_login import login_required, current_user
from sqlalchemy import or_, func
from modules.admin import admin_bp
from modules.auth.models import User, Settings, UserGroup
from modules.orders.models import (
    ShippingRequest, Order, OrderComment, OrderRefund, OrderShipment,
    OrderItem
)
from modules.admin.models import AdminTaskAssignment, AdminTaskComment, ActivityLog, AdminTask
from modules.client.models import (
    CollectionItem, PublicCollectionConfig, CollectionUploadSession
)
from modules.feedback.models import FeedbackSurvey, FeedbackResponse
from modules.offers.models import OfferPage, OfferReservation
from modules.tracking.models import QRCampaign
from modules.achievements.models import Achievement, UserAchievement
from modules.achievements.services import AchievementService
from modules.notifications.models import Notification, PushSubscription, NotificationPreference
from modules.imports.models import CsvImport
from modules.client.payment_upload_sessions import PaymentUploadSession
from modules.products.models import CartItem, ProductInteraction
from extensions import db
from utils.decorators import role_required
from utils.email_sender import send_account_deactivated_email
from utils.timeutil import to_pl


@admin_bp.route('/clients')
@login_required
@role_required('admin', 'mod')
def clients_list():
    """
    Lista wszystkich klientów
    GET /admin/clients
    """
    # Parametry paginacji i sortowania. Liczba pozycji na stronie idzie przez
    # wspólny helper (utils/pagination.py) — zapamiętywana na czas sesji logowania.
    from utils.pagination import resolve_per_page, paginate_with_choice

    page = request.args.get('page', 1, type=int)
    per_page = resolve_per_page('clients', default=50)
    sort_by = request.args.get('sort', 'created_at')
    sort_dir = request.args.get('dir', 'desc')

    # Parametry filtrowania
    search = request.args.get('search', '').strip()
    status_filter = request.args.get('status', '')  # 'active', 'inactive', ''
    role_filter = request.args.get('role', '')  # 'client', 'mod', 'admin', ''

    # Bazowe zapytanie - tylko klienci (role = 'client')
    # Ale admin może też widzieć moderatorów
    query = User.query

    # Filtrowanie po roli
    if role_filter == 'all' or role_filter == '':
        # 'all' lub pusty string = nie filtruj (wszyscy użytkownicy)
        pass
    elif role_filter in ['admin', 'mod', 'client']:
        # Konkretna rola
        query = query.filter(User.role == role_filter)
    else:
        # Domyślnie pokazuj tylko klientów (gdy role_filter nie jest ustawiony w ogóle)
        query = query.filter(User.role == 'client')

    # Filtrowanie po statusie
    if status_filter == 'active':
        query = query.filter(User.is_active == True)
    elif status_filter == 'inactive':
        query = query.filter(User.is_active == False)

    # Wyszukiwanie
    if search:
        search_term = f'%{search}%'
        query = query.filter(
            or_(
                User.first_name.ilike(search_term),
                User.last_name.ilike(search_term),
                User.email.ilike(search_term),
                User.phone.ilike(search_term)
            )
        )

    # Sortowanie
    sort_columns = {
        'name': User.last_name,
        'email': User.email,
        'created_at': User.created_at,
        'last_login': User.last_login,
    }

    sort_column = sort_columns.get(sort_by, User.created_at)
    if sort_dir == 'asc':
        query = query.order_by(sort_column.asc())
    else:
        query = query.order_by(sort_column.desc())

    # Paginacja
    pagination = paginate_with_choice(query, page, per_page)
    clients = pagination.items

    # Statystyki - wszystkich użytkowników (nie tylko klientów)
    total_clients = User.query.count()
    active_clients = User.query.filter(User.is_active == True).count()
    inactive_clients = User.query.filter(User.is_active == False).count()

    user_groups = UserGroup.query.order_by(UserGroup.name).all()

    return render_template(
        'admin/clients/list.html',
        title='Użytkownicy',
        clients=clients,
        pagination=pagination,
        per_page=per_page,
        search=search,
        status_filter=status_filter,
        role_filter=role_filter,
        sort_by=sort_by,
        sort_dir=sort_dir,
        total_clients=total_clients,
        active_clients=active_clients,
        inactive_clients=inactive_clients,
        user_groups=user_groups
    )


@admin_bp.route('/clients/<int:id>')
@login_required
@role_required('admin', 'mod')
def client_detail(id):
    """
    Szczegóły klienta
    GET /admin/clients/<id>
    """
    from modules.orders.models import Order
    from decimal import Decimal

    client = User.query.get_or_404(id)

    # Pobierz admina który dezaktywował (jeśli dotyczy)
    deactivated_by_user = None
    if client.deactivated_by:
        deactivated_by_user = db.session.get(User, client.deactivated_by)

    # Pobierz statystyki zamówień klienta
    client_orders = Order.query.filter_by(user_id=client.id).all()

    # Oblicz statystyki
    orders_count = len(client_orders)
    total_value = sum(
        Decimal(str(order.total_amount)) if order.total_amount else Decimal('0.00')
        for order in client_orders
    )
    avg_value = total_value / orders_count if orders_count > 0 else Decimal('0.00')

    # Do zapłaty — łączne brakujące opłaty klienta (wszystkie etapy E1+E2+E3+E4).
    # Reużywamy logiki dashboardu klienta, aby kwota była identyczna z tym, co klient
    # widzi u siebie jako „Do zapłaty".
    from modules.client.dashboard_service import get_client_dashboard_stats
    to_pay_total = get_client_dashboard_stats(client)['payment']['to_pay']

    # Ostatnie zamówienie
    last_order = Order.query.filter_by(user_id=client.id).order_by(Order.created_at.desc()).first()

    # Ostatnie 10 zamówień do wyświetlenia
    recent_orders = Order.query.filter_by(user_id=client.id).order_by(Order.created_at.desc()).limit(10).all()

    # Parametry paginacji dla historii zamówień
    page = request.args.get('page', 1, type=int)
    per_page = 10
    orders_pagination = Order.query.filter_by(user_id=client.id).order_by(
        Order.created_at.desc()
    ).paginate(page=page, per_page=per_page, error_out=False)

    # Additional stats
    from modules.auth.models import ShippingAddress
    from modules.client.models import CollectionItem
    from modules.notifications.models import PushSubscription

    addresses_count = ShippingAddress.query.filter_by(user_id=client.id, is_active=True).count()
    collection_count = CollectionItem.query.filter_by(user_id=client.id).count()
    achievements_count = UserAchievement.query.filter_by(user_id=client.id).count()
    push_count = PushSubscription.query.filter_by(user_id=client.id, is_active=True).count()

    # Specjalne odznaki klienta (manual)
    user_special_badges = (UserAchievement.query
        .filter_by(user_id=client.id)
        .join(Achievement)
        .filter(Achievement.trigger_type == 'manual')
        .order_by(UserAchievement.unlocked_at.desc())
        .all())

    # Lista dostępnych do przyznania (manual + active + nie posiadanych przez klienta)
    owned_ids = [ua.achievement_id for ua in user_special_badges]
    available_query = Achievement.query.filter(
        Achievement.trigger_type == 'manual',
        Achievement.is_active == True,  # noqa: E712
    )
    if owned_ids:
        available_query = available_query.filter(~Achievement.id.in_(owned_ids))
    available_special_badges = available_query.order_by(Achievement.name).all()

    return render_template(
        'admin/clients/detail.html',
        title=f'Klient: {client.full_name}',
        client=client,
        deactivated_by_user=deactivated_by_user,
        orders_count=orders_count,
        total_value=total_value,
        avg_value=avg_value,
        to_pay_total=to_pay_total,
        last_order=last_order,
        recent_orders=recent_orders,
        orders_pagination=orders_pagination,
        addresses_count=addresses_count,
        collection_count=collection_count,
        achievements_count=achievements_count,
        push_count=push_count,
        user_special_badges=user_special_badges,
        available_special_badges=available_special_badges,
    )


@admin_bp.route('/clients/<int:id>/stat-detail/<stat_type>')
@login_required
@role_required('admin', 'mod')
def client_stat_detail(id, stat_type):
    """Returns HTML fragment with stat details for modal."""
    client = User.query.get_or_404(id)

    if stat_type == 'orders':
        from modules.orders.models import Order
        # Group by status
        status_counts = {}
        for o in Order.query.filter_by(user_id=id).all():
            name = o.status_display_name
            status_counts[name] = status_counts.get(name, 0) + 1
        html = '<div class="stat-detail-list">'
        html += '<h4>Zamówienia wg statusu:</h4>'
        for status, count in status_counts.items():
            html += f'<div class="stat-detail-row"><span>{escape(status)}</span><span class="stat-detail-count">{count}</span></div>'
        if not status_counts:
            html += '<p class="text-muted">Brak zamówień</p>'
        html += '</div>'
        return html

    elif stat_type == 'total_value':
        from modules.orders.models import Order
        from decimal import Decimal
        orders = Order.query.filter_by(user_id=id).all()
        # Breakdown by order type
        type_totals = {}
        for o in orders:
            type_name = o.type_rel.name if o.type_rel else (o.order_type or 'Inne')
            if type_name not in type_totals:
                type_totals[type_name] = {'count': 0, 'total': Decimal('0')}
            type_totals[type_name]['count'] += 1
            type_totals[type_name]['total'] += Decimal(str(o.total_amount or 0))
        html = '<div class="stat-detail-list">'
        html += '<h4>Wartość wg typu zamówienia:</h4>'
        for type_name, data in type_totals.items():
            html += f'<div class="stat-detail-row"><span>{escape(type_name)} ({data["count"]})</span><span class="stat-detail-count">{data["total"]:.2f} zł</span></div>'
        if not type_totals:
            html += '<p class="text-muted">Brak zamówień</p>'
        html += '</div>'
        return html

    elif stat_type == 'last_order':
        from modules.orders.models import Order
        order = Order.query.filter_by(user_id=id).order_by(Order.created_at.desc()).first()
        if order:
            html = '<div class="stat-detail-list">'
            html += f'<div class="stat-detail-row"><span>Numer:</span><span>{escape(order.order_number)}</span></div>'
            html += f'<div class="stat-detail-row"><span>Status:</span><span>{escape(order.status_display_name)}</span></div>'
            html += f'<div class="stat-detail-row"><span>Kwota:</span><span>{order.total_amount:.2f} zł</span></div>'
            html += f'<div class="stat-detail-row"><span>Data:</span><span>{to_pl(order.created_at).strftime("%d.%m.%Y %H:%M")}</span></div>'
            detail_url = url_for("orders.admin_detail", order_id=order.id)
            html += f'<a href="{detail_url}" class="btn btn-primary btn-sm" style="margin-top:12px;display:block;text-align:center;">Przejdź do zamówienia</a>'
            html += '</div>'
        else:
            html = '<p class="text-muted">Brak zamówień</p>'
        return html

    elif stat_type == 'logins':
        html = '<div class="stat-detail-list">'
        html += f'<div class="stat-detail-row"><span>Liczba logowań:</span><span>{client.login_count or 0}</span></div>'
        html += f'<div class="stat-detail-row"><span>Seria logowań:</span><span>{client.login_streak or 0} dni</span></div>'
        html += f'<div class="stat-detail-row"><span>Ostatnie logowanie:</span><span>{to_pl(client.last_login).strftime("%d.%m.%Y %H:%M") if client.last_login else "Nigdy"}</span></div>'
        html += f'<div class="stat-detail-row"><span>Rejestracja:</span><span>{to_pl(client.created_at).strftime("%d.%m.%Y %H:%M") if client.created_at else "-"}</span></div>'
        html += '</div>'
        return html

    elif stat_type == 'collection':
        items = CollectionItem.query.filter_by(user_id=id).order_by(CollectionItem.created_at.desc()).limit(20).all()
        html = '<div class="stat-detail-list">'
        if items:
            for item in items:
                name = item.name or (item.product.name if item.product else 'Bez nazwy')
                date = to_pl(item.created_at).strftime('%d.%m.%Y') if item.created_at else ''
                html += f'<div class="stat-detail-row"><span>{escape(name)}</span><span class="text-muted">{date}</span></div>'
        else:
            html += '<p class="text-muted">Pusta kolekcja</p>'
        html += '</div>'
        return html

    elif stat_type == 'achievements':
        from modules.achievements.models import Achievement
        user_achievements = db.session.query(UserAchievement, Achievement).join(
            Achievement, UserAchievement.achievement_id == Achievement.id
        ).filter(UserAchievement.user_id == id).order_by(UserAchievement.unlocked_at.desc()).all()
        html = '<div class="stat-detail-list">'
        if user_achievements:
            for ua, ach in user_achievements:
                date = to_pl(ua.unlocked_at).strftime('%d.%m.%Y') if ua.unlocked_at else ''
                html += f'<div class="stat-detail-row"><span>{escape(ach.name)}</span><span class="text-muted">{date}</span></div>'
        else:
            html += '<p class="text-muted">Brak osiągnięć</p>'
        html += '</div>'
        return html

    elif stat_type == 'addresses':
        from modules.auth.models import ShippingAddress
        addresses = ShippingAddress.query.filter_by(user_id=id, is_active=True).all()
        html = '<div class="stat-detail-list">'
        if addresses:
            for addr in addresses:
                label = addr.name or 'Adres'
                if addr.address_type == 'pickup_point':
                    city = addr.pickup_city or ''
                    courier = addr.pickup_courier or ''
                    html += f'<div class="stat-detail-row"><span>{escape(label)} ({escape(courier)})</span><span class="text-muted">{escape(city)}</span></div>'
                else:
                    city = addr.shipping_city or ''
                    html += f'<div class="stat-detail-row"><span>{escape(label)}</span><span class="text-muted">{escape(city)}</span></div>'
        else:
            html += '<p class="text-muted">Brak adresów</p>'
        html += '</div>'
        return html

    elif stat_type == 'push':
        subs = PushSubscription.query.filter_by(user_id=id, is_active=True).all()
        html = '<div class="stat-detail-list">'
        if subs:
            for sub in subs:
                device = sub.device_name or 'Nieznane urządzenie'
                date = to_pl(sub.created_at).strftime('%d.%m.%Y') if sub.created_at else ''
                html += f'<div class="stat-detail-row"><span>{escape(device[:50])}</span><span class="text-muted">{date}</span></div>'
        else:
            html += '<p class="text-muted">Brak subskrypcji push</p>'
        html += '</div>'
        return html

    return '<p class="text-muted">Nieznany typ statystyki</p>', 404


@admin_bp.route('/clients/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def client_edit(id):
    """
    Edycja danych klienta (tylko admin)
    POST /admin/clients/<id>/edit
    """
    client = User.query.get_or_404(id)

    # Pobierz dane z formularza
    first_name = request.form.get('first_name', '').strip()
    last_name = request.form.get('last_name', '').strip()
    email = request.form.get('email', '').strip()
    phone = request.form.get('phone', '').strip()
    role = request.form.get('role', 'client')

    # Walidacja
    if not first_name or not last_name or not email:
        flash('Imię, nazwisko i email są wymagane.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    # Sprawdź czy email nie jest zajęty przez innego użytkownika
    existing_user = User.query.filter(User.email == email, User.id != id).first()
    if existing_user:
        flash('Ten adres email jest już używany przez innego użytkownika.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    # Aktualizuj dane
    client.first_name = first_name
    client.last_name = last_name
    client.email = email
    client.phone = phone if phone else None

    # Tylko admin może zmieniać rolę
    if current_user.is_admin() and role in ['admin', 'mod', 'client']:
        client.role = role

    try:
        db.session.commit()
        flash('Dane klienta zostały zaktualizowane.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Wystąpił błąd podczas zapisywania: {str(e)}', 'error')

    return redirect(url_for('admin.client_detail', id=id))


@admin_bp.route('/clients/<int:id>/deactivate', methods=['POST'])
@login_required
@role_required('admin')
def client_deactivate(id):
    """
    Dezaktywacja konta klienta (tylko admin)
    POST /admin/clients/<id>/deactivate
    """
    client = User.query.get_or_404(id)

    # Nie można dezaktywować samego siebie
    if client.id == current_user.id:
        return jsonify({'success': False, 'error': 'Nie możesz dezaktywować własnego konta.'}), 400

    # Nie można dezaktywować admina (chyba że jesteś super-adminem)
    if client.is_admin() and not current_user.is_admin():
        return jsonify({'success': False, 'error': 'Nie masz uprawnień do dezaktywacji tego konta.'}), 403

    reason = request.form.get('reason', '').strip()
    if not reason:
        return jsonify({'success': False, 'error': 'Podanie powodu dezaktywacji jest wymagane.'}), 400

    try:
        client.deactivate(reason, current_user.id)
        db.session.commit()

        # Wyślij email do klienta o dezaktywacji
        if client.email:
            send_account_deactivated_email(client.email, client.first_name or client.full_name, reason)

        return jsonify({
            'success': True,
            'message': f'Konto użytkownika {client.full_name} zostało dezaktywowane.'
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/clients/<int:id>/reactivate', methods=['POST'])
@login_required
@role_required('admin')
def client_reactivate(id):
    """
    Reaktywacja konta klienta (tylko admin)
    POST /admin/clients/<id>/reactivate
    """
    client = User.query.get_or_404(id)

    try:
        client.reactivate()
        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Konto użytkownika {client.full_name} zostało reaktywowane.'
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/clients/<int:id>/anonymize', methods=['POST'])
@login_required
@role_required('admin')
def client_anonymize(id):
    """
    Anonimizacja danych klienta (RODO art. 17).
    POST /admin/clients/<id>/anonymize
    """
    client = User.query.get_or_404(id)

    if client.is_admin():
        return jsonify({'success': False, 'error': 'Nie można anonimizować konta administratora.'}), 400

    if client.is_anonymized:
        return jsonify({'success': False, 'error': 'To konto zostało już zanonimizowane.'}), 400

    try:
        client.anonymize()
        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Dane klienta #{id} zostały zanonimizowane (RODO art. 17).'
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/clients/<int:id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def client_delete(id):
    """
    Usunięcie konta klienta (tylko admin)
    POST /admin/clients/<id>/delete
    """
    client = User.query.get_or_404(id)

    # Nie można usunąć samego siebie
    if client.id == current_user.id:
        return jsonify({'success': False, 'error': 'Nie możesz usunąć własnego konta.'}), 400

    # Nie można usunąć admina
    if client.is_admin():
        return jsonify({'success': False, 'error': 'Nie można usunąć konta administratora.'}), 403

    # Zamówienia muszą zostać (rachunkowość) i muszą mieć właściciela.
    ile_zamowien = Order.query.filter_by(user_id=client.id).count()
    if ile_zamowien:
        return jsonify({
            'success': False,
            'error': f'To konto ma zamówienia (liczba: {ile_zamowien}), a te muszą zostać '
                     f'w systemie — dlatego nie da się go skasować. Możesz je dezaktywować.',
        }), 409

    try:
        client_name = client.full_name
        uid = client.id

        # --- Nullify nullable FK references to preserve history ---
        ShippingRequest.query.filter_by(user_id=uid).update({'user_id': None})
        Order.query.filter_by(packed_by=uid).update({'packed_by': None})
        OrderComment.query.filter_by(user_id=uid).update({'user_id': None})
        OrderItem.query.filter_by(picked_by=uid).update({'picked_by': None})
        OrderShipment.query.filter_by(created_by=uid).update({'created_by': None})
        ActivityLog.query.filter_by(user_id=uid).update({'user_id': None})
        FeedbackResponse.query.filter_by(user_id=uid).update({'user_id': None})
        OfferReservation.query.filter_by(user_id=uid).update({'user_id': None})
        OfferPage.query.filter_by(closed_by_id=uid).update({'closed_by_id': None})
        User.query.filter_by(deactivated_by=uid).update({'deactivated_by': None})
        Settings.query.filter_by(updated_by=uid).update({'updated_by': None})

        # --- Reassign NOT NULL FK references (admin-created entities) ---
        AdminTask.query.filter_by(created_by=uid).update({'created_by': current_user.id})
        OrderRefund.query.filter_by(created_by=uid).update({'created_by': current_user.id})
        FeedbackSurvey.query.filter_by(created_by=uid).update({'created_by': current_user.id})
        OfferPage.query.filter_by(created_by=uid).update({'created_by': current_user.id})
        QRCampaign.query.filter_by(created_by=uid).update({'created_by': current_user.id})

        # --- Delete client-owned data ---
        UserAchievement.query.filter_by(user_id=uid).delete()
        Notification.query.filter_by(user_id=uid).delete()
        PushSubscription.query.filter_by(user_id=uid).delete()
        NotificationPreference.query.filter_by(user_id=uid).delete()
        CsvImport.query.filter_by(user_id=uid).delete()
        AdminTaskAssignment.query.filter_by(user_id=uid).delete()
        AdminTaskComment.query.filter_by(user_id=uid).delete()
        CollectionUploadSession.query.filter_by(user_id=uid).delete()
        PublicCollectionConfig.query.filter_by(user_id=uid).delete()
        CollectionItem.query.filter_by(user_id=uid).delete()
        PaymentUploadSession.query.filter_by(user_id=uid).delete()
        CartItem.query.filter_by(user_id=uid).delete()
        ProductInteraction.query.filter_by(user_id=uid).delete()

        db.session.delete(client)
        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Konto użytkownika {client_name} zostało usunięte.'
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/clients/<int:id>/grant-achievement', methods=['POST'])
@login_required
@role_required('admin')
def grant_achievement(id):
    """
    Przyznaje specjalną (manual) odznakę klientowi.
    POST /admin/clients/<id>/grant-achievement
    """
    user = User.query.get_or_404(id)
    if user.role != 'client':
        flash('Specjalne odznaki można przyznawać tylko klientom.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    achievement_id = request.form.get('achievement_id', type=int)
    if not achievement_id:
        flash('Brak ID odznaki.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    achievement = Achievement.query.filter_by(
        id=achievement_id, trigger_type='manual', is_active=True
    ).first()
    if not achievement:
        flash('Nie znaleziono aktywnej odznaki.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    service = AchievementService()
    try:
        ua = service.grant_manual(user, achievement, granted_by=current_user)
    except Exception:
        current_app.logger.exception(
            f'grant_achievement failed user_id={id} achievement_id={achievement_id}'
        )
        flash('Wystąpił błąd podczas przyznawania odznaki. Sprawdź logi.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    if ua:
        flash(f'Przyznano odznakę „{achievement.name}".', 'success')
    else:
        flash('Klient już posiada tę odznakę.', 'warning')
    return redirect(url_for('admin.client_detail', id=id))


@admin_bp.route('/clients/<int:id>/revoke-achievement/<int:ach_id>', methods=['POST'])
@login_required
@role_required('admin')
def revoke_achievement(id, ach_id):
    """
    Odbiera specjalną (manual) odznakę klientowi.
    POST /admin/clients/<id>/revoke-achievement/<ach_id>
    """
    user = User.query.get_or_404(id)
    if user.role != 'client':
        flash('Specjalne odznaki można przyznawać tylko klientom.', 'error')
        return redirect(url_for('admin.client_detail', id=id))

    achievement = Achievement.query.filter_by(
        id=ach_id, trigger_type='manual'
    ).first_or_404()

    service = AchievementService()
    if service.revoke_manual(user, achievement, revoked_by=current_user):
        flash(f'Odebrano „{achievement.name}".', 'success')
    else:
        flash('Klient nie posiadał tej odznaki.', 'warning')
    return redirect(url_for('admin.client_detail', id=id))
