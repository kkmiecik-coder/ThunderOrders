"""
Admin Offers Pages Routes
Zarządzanie stronami ofert (Page Builder)
"""

from flask import render_template, redirect, url_for, flash, request, jsonify, abort, Response, current_app
from jinja2.utils import htmlsafe_json_dumps
from flask_login import login_required, current_user
from markupsafe import Markup
from modules.admin import admin_bp
from utils.decorators import admin_required, mod_required
from extensions import db
from modules.offers.models import OfferPage, OfferSection, OfferSectionImage, OfferSetItem, OfferSetBonus, OfferBonusRequiredProduct
from modules.products.models import Product, ProductType, VariantGroup
from datetime import datetime
import json
from utils.timeutil import iso_utc, parse_pl_input, pl_input_to_utc, to_pl, utcnow


# Kolejność statusów w zakładce „Bieżące" (od góry).
_OFFER_STATUS_ORDER = {'active': 0, 'paused': 1, 'scheduled': 2, 'draft': 3, 'ended': 4}

# Liczba stron sprzedaży na jedną stronę paginacji (parytet ze zleceniami wysyłki w WMS).
OFFERS_PER_PAGE = 20

# Miasta w podpowiedzi przy godzinach (ustawienia): popularne strefy na górze listy
# wyboru — reszta stref IANA alfabetycznie pod nimi.
POPULAR_TIMEZONES = (
    'Asia/Seoul', 'Asia/Tokyo', 'Asia/Shanghai', 'Europe/London', 'Europe/Berlin',
    'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'Australia/Sydney',
)
DISPLAY_TIMEZONE_LABEL_MAX = 40
DISPLAY_TIMEZONES_MAX = 10

# Kolumny, po których wolno sortować listę: nazwa z URL -> wyrażenie SQL.
# Klucze muszą się zgadzać z data-column w nagłówkach tabeli (_list_items.html).
def _offer_sort_expressions():
    """Mapa 'nazwa kolumny z URL' -> wyrażenie SQL do ORDER BY."""
    return {
        'name': OfferPage.name,
        'ptype': OfferPage.page_type,
        # „Typ wysyłki" to widok na payment_stages (4 = Proxy, reszta = Polska).
        'shipping': OfferPage.payment_stages,
        'status': _offer_status_order_expr(),
        'created': OfferPage.created_at,
        'starts': OfferPage.starts_at,
        'ends': OfferPage.ends_at,
        'deadline': OfferPage.payment_deadline,
    }


def _offer_status_order_expr():
    """Priorytet statusu jako wyrażenie SQL (nieznane statusy na koniec)."""
    from sqlalchemy import case
    return case(_OFFER_STATUS_ORDER, value=OfferPage.status, else_=99)


def offers_status_refresh_candidates(now):
    """
    Strony, którym `check_and_update_status()` MOŻE zmienić status w chwili `now`.

    Lustro warunków z OfferPage.check_and_update_status() — pozwala odświeżyć
    statusy bez ładowania całej tabeli, gdy lista jest paginowana.
    """
    from sqlalchemy import and_, or_

    return OfferPage.query.filter(
        or_(
            # scheduled -> active
            and_(
                OfferPage.status == 'scheduled',
                OfferPage.starts_at.isnot(None),
                OfferPage.starts_at <= now,
            ),
            # active -> ended
            and_(
                OfferPage.status == 'active',
                OfferPage.ends_at.isnot(None),
                OfferPage.ends_at <= now,
            ),
            # ended -> active (admin przesunął datę końca na później)
            and_(
                OfferPage.status == 'ended',
                or_(OfferPage.ends_at.is_(None), OfferPage.ends_at > now),
                or_(OfferPage.starts_at.is_(None), OfferPage.starts_at <= now),
            ),
        )
    )


def build_offers_query(closed, search='', sort='', direction='desc'):
    """
    Buduje zapytanie o strony sprzedaży dla jednej zakładki.

    closed    — True: zakładka „Zamknięte" (is_fully_closed), False: „Bieżące"
    search    — filtr po nazwie (LIKE, bez rozróżniania wielkości liter)
    sort      — klucz z _offer_sort_expressions(); puste = sortowanie domyślne
    direction — 'asc' | 'desc' (dotyczy tylko sortowania po kolumnie)

    Sortowanie domyślne (bez `sort`) odwzorowuje dotychczasową kolejność:
    1) priorytet statusu, 2) strony bez starts_at na końcu, 3) starts_at malejąco.
    """
    from sqlalchemy import or_

    # is_fully_closed ma default=True/False, ale kolumna dopuszcza NULL
    # (starsze wiersze) — NULL traktujemy jak „niezamknięta".
    query = OfferPage.query.filter(
        OfferPage.is_fully_closed.is_(True) if closed
        else or_(OfferPage.is_fully_closed.is_(False), OfferPage.is_fully_closed.is_(None))
    )

    if search:
        query = query.filter(OfferPage.name.ilike(f'%{search}%'))

    expressions = _offer_sort_expressions()
    if sort in expressions:
        column = expressions[sort]
        query = query.order_by(column.asc() if direction == 'asc' else column.desc())
    else:
        query = query.order_by(
            _offer_status_order_expr().asc(),
            OfferPage.starts_at.is_(None).asc(),   # NULL-e na koniec grupy
            OfferPage.starts_at.desc(),
        )

    # Stabilny rozstrzygacz remisów — bez niego ta sama strona mogłaby się
    # pojawić na dwóch stronach paginacji (albo zniknąć z obu).
    return query.order_by(OfferPage.id.desc())


def offers_selection_rows(query):
    """
    Metadane WSZYSTKICH stron pasujących do filtra (nie tylko widocznej strony).

    Zasila „Zaznacz wszystkie" i reguły dostępności akcji masowych po stronie
    przeglądarki — bez tego zaznaczenie obejmowałoby tylko bieżące 20 wierszy.
    """
    rows = query.with_entities(
        OfferPage.id, OfferPage.status, OfferPage.is_fully_closed
    ).all()
    return [
        {'id': row_id, 'status': status, 'fullyClosed': bool(fully_closed)}
        for row_id, status, fully_closed in rows
    ]


# ============================================
# Lista stron Offers
# ============================================

@admin_bp.route('/offers')
@login_required
@admin_required
def offers_list():
    """Lista stron sprzedaży — filtrowanie, sortowanie i paginacja po stronie serwera."""
    from sqlalchemy import func
    from utils.pagination import resolve_per_page, paginate_with_choice

    # Automatyczna aktualizacja statusów (scheduled->active, active->ended, ended->active)
    # PRZED zapytaniami listy — status decyduje o zakładce i kolejności.
    for page in offers_status_refresh_candidates(utcnow()).all():
        page.check_and_update_status()

    search_query = (request.args.get('search') or '').strip()
    sort_column = request.args.get('sort') or ''
    sort_dir = 'asc' if request.args.get('dir') == 'asc' else 'desc'
    if sort_column not in _offer_sort_expressions():
        sort_column = ''

    current_query = build_offers_query(False, search_query, sort_column, sort_dir)
    closed_query = build_offers_query(True, search_query, sort_column, sort_dir)

    # Jeden wybór „ile na stronie" dla obu zakładek — dwa niezależne byłyby
    # myląco różne przy tej samej liście.
    per_page = resolve_per_page('offers', default=OFFERS_PER_PAGE)

    current_pagination = paginate_with_choice(
        current_query, request.args.get('page_current', 1, type=int), per_page)
    closed_pagination = paginate_with_choice(
        closed_query, request.args.get('page_closed', 1, type=int), per_page)

    # Statystyki (pigułki w nagłówku) — po WSZYSTKICH stronach, niezależnie od filtra.
    status_counts = dict(
        db.session.query(OfferPage.status, func.count(OfferPage.id))
        .group_by(OfferPage.status).all()
    )
    total_count = sum(status_counts.values())

    return render_template(
        'admin/offers/list.html',
        title='Strony sprzedaży',
        total_count=total_count,
        status_counts=status_counts,
        current_pages=current_pagination.items,
        closed_pages=closed_pagination.items,
        current_pagination=current_pagination,
        closed_pagination=closed_pagination,
        current_selection=offers_selection_rows(current_query),
        closed_selection=offers_selection_rows(closed_query),
        search_query=search_query,
        sort_column=sort_column,
        sort_dir=sort_dir,
        per_page=per_page,
    )


@admin_bp.route('/offers/settings')
@login_required
@admin_required
def offers_settings():
    """Ustawienia stron sprzedaży"""
    from modules.orders.models import OrderStatus
    from modules.auth.models import Settings

    statuses = OrderStatus.query.filter_by(is_active=True).all()

    def get_setting_value(key, default):
        setting = Settings.query.filter_by(key=key).first()
        return setting.value if setting else default

    # Prefill z tego samego źródła, z którego czyta silnik domykania — inaczej panel
    # pokazuje jedno, a zamknięcie oferty robi drugie (regresja b7b10ea).
    from utils.closure_settings import get_closure_statuses
    offers_closure_settings = get_closure_statuses()

    auto_increase_settings = {
        'enabled': get_setting_value('auto_increase_enabled', 'false') == 'true',
        'product_threshold': int(get_setting_value('auto_increase_product_threshold', '100')),
        'set_threshold': int(get_setting_value('auto_increase_set_threshold', '50')),
        'amount': int(get_setting_value('auto_increase_amount', '1'))
    }

    # Payment reminder settings
    from modules.offers.reminder_models import PaymentReminderConfig

    reminder_rules_before = PaymentReminderConfig.query.filter_by(
        reminder_type='before_deadline', enabled=True
    ).order_by(PaymentReminderConfig.hours.desc()).all()

    reminder_rules_after = PaymentReminderConfig.query.filter_by(
        reminder_type='after_order_placed', enabled=True
    ).order_by(PaymentReminderConfig.hours.asc()).all()

    reminder_last_check = get_setting_value('payment_reminder_last_check', None)
    reminder_last_count = get_setting_value('payment_reminder_last_count', '0')

    # Strefy w podpowiedzi przy godzinach: popularne na górze, potem cała baza IANA
    from zoneinfo import available_timezones
    from utils.timeutil import get_display_timezones
    other_timezones = sorted(available_timezones() - set(POPULAR_TIMEZONES))

    return render_template(
        'admin/offers/settings.html',
        title='Ustawienia stron sprzedaży',
        statuses=statuses,
        offers_closure_settings=offers_closure_settings,
        auto_increase_settings=auto_increase_settings,
        reminder_rules_before=reminder_rules_before,
        reminder_rules_after=reminder_rules_after,
        reminder_last_check=reminder_last_check,
        reminder_last_count=reminder_last_count,
        display_timezones=get_display_timezones(),
        popular_timezones=POPULAR_TIMEZONES,
        other_timezones=other_timezones,
        display_timezones_max=DISPLAY_TIMEZONES_MAX,
        display_timezone_label_max=DISPLAY_TIMEZONE_LABEL_MAX,
    )


# ============================================
# Tworzenie nowej strony (modal submit)
# ============================================

@admin_bp.route('/offers/create', methods=['POST'])
@login_required
@admin_required
def offers_create():
    """Tworzy nową stronę offers (z modalu)"""
    name = request.form.get('name', '').strip()
    page_type = request.form.get('page_type', 'exclusive')
    starts_at_str = request.form.get('starts_at', '').strip()
    ends_at_str = request.form.get('ends_at', '').strip()

    # Walidacja
    if page_type not in ('exclusive', 'preorder'):
        flash('Nieprawidłowy typ strony.', 'error')
        return redirect(url_for('admin.offers_list'))

    if not name:
        flash('Nazwa strony jest wymagana.', 'error')
        return redirect(url_for('admin.offers_list'))

    # Parse dates
    starts_at = None
    ends_at = None

    if starts_at_str:
        try:
            starts_at = parse_pl_input(starts_at_str)
        except ValueError:
            flash('Nieprawidłowy format daty rozpoczęcia.', 'error')
            return redirect(url_for('admin.offers_list'))

    if ends_at_str:
        try:
            ends_at = parse_pl_input(ends_at_str)
        except ValueError:
            flash('Nieprawidłowy format daty zakończenia.', 'error')
            return redirect(url_for('admin.offers_list'))

    # Walidacja dat
    if starts_at and ends_at and starts_at >= ends_at:
        flash('Data zakończenia musi być późniejsza niż data rozpoczęcia.', 'error')
        return redirect(url_for('admin.offers_list'))

    # Tworzenie strony
    page = OfferPage(
        name=name,
        page_type=page_type,
        token=OfferPage.generate_token(),
        status='draft',
        starts_at=starts_at,
        ends_at=ends_at,
        created_by=current_user.id
    )

    db.session.add(page)
    db.session.commit()

    flash(f'Strona "{name}" została utworzona.', 'success')
    return redirect(url_for('admin.offers_edit', page_id=page.id))


# ============================================
# Edycja strony (Page Builder)
# ============================================

@admin_bp.route('/offers/<int:page_id>/edit')
@login_required
@admin_required
def offers_edit(page_id):
    """Page Builder - edycja strony offers"""
    page = OfferPage.query.get_or_404(page_id)
    sections = page.get_sections_ordered()

    # Pobierz produkty odpowiedniego typu
    type_slug = 'exclusive' if page.page_type == 'exclusive' else 'pre-order'
    offers_type = ProductType.query.filter_by(slug=type_slug).first()
    if offers_type:
        products = Product.query.filter_by(
            is_active=True,
            product_type_id=offers_type.id
        ).order_by(Product.name).all()
    else:
        products = []

    # Pobierz grupy wariantowe które mają produkty typu Offers
    variant_groups = []
    if offers_type:
        # Znajdź grupy wariantowe z produktami Offers
        from sqlalchemy import exists, and_
        from modules.products.models import variant_products

        variant_groups = VariantGroup.query.filter(
            VariantGroup.products.any(
                and_(
                    Product.is_active == True,
                    Product.product_type_id == offers_type.id
                )
            )
        ).order_by(VariantGroup.name).all()

    allowed_users = page.allowed_users
    allowed_groups = page.allowed_groups

    return render_template(
        'admin/offers/edit.html',
        title=f'Edycja: {page.name}',
        page=page,
        sections=sections,
        products=products,
        variant_groups=variant_groups,
        allowed_users=allowed_users,
        allowed_groups=allowed_groups
    )


# ============================================
# API - Zapisywanie strony (auto-save + manual)
# ============================================

@admin_bp.route('/offers/<int:page_id>/save', methods=['POST'])
@login_required
@admin_required
def offers_save(page_id):
    """
    Zapisuje stronę offers (AJAX)
    Obsługuje zarówno auto-save jak i ręczny zapis.

    Dodatkowo: jeśli payload zawiera notify_email_on_end_date_change
    lub notify_push_on_end_date_change i ends_at faktycznie się zmieniła,
    po commit'cie odpala dispatcher powiadomień w background thread.
    """
    page = OfferPage.query.get_or_404(page_id)
    data = request.get_json()

    if not data:
        return jsonify({'success': False, 'error': 'Brak danych'}), 400

    # Flagi powiadomień (opcjonalne — domyślnie False)
    notify_email = bool(data.get('notify_email_on_end_date_change', False))
    notify_push = bool(data.get('notify_push_on_end_date_change', False))

    # Zapamiętaj starą wartość zanim ją nadpiszemy
    old_ends_at = page.ends_at

    try:
        # Aktualizacja podstawowych danych strony
        if 'name' in data:
            page.name = data['name'].strip()

        if 'description' in data:
            page.description = data['description'].strip() if data['description'] else None

        if 'footer_content' in data:
            page.footer_content = data['footer_content'].strip() if data['footer_content'] else None

        if 'starts_at' in data:
            if data['starts_at']:
                new_starts_at = parse_pl_input(data['starts_at'])
                page.starts_at = new_starts_at

                if page.status == 'active' and new_starts_at > utcnow():
                    page.status = 'scheduled'
            else:
                page.starts_at = None

        if 'ends_at' in data:
            if data['ends_at']:
                page.ends_at = parse_pl_input(data['ends_at'])
            else:
                page.ends_at = None

        if 'payment_stages' in data:
            payment_stages = int(data['payment_stages'])
            if payment_stages in (3, 4):
                page.payment_stages = payment_stages

        if 'notify_clients_on_publish' in data:
            page.notify_clients_on_publish = bool(data['notify_clients_on_publish'])

        if 'preview_enabled' in data:
            page.preview_enabled = bool(data['preview_enabled'])

        if 'pob_only' in data:
            # „Same POB-y” mają sens tylko na exclusive (preordery nie mają albumu/incl).
            page.pob_only = bool(data['pob_only']) and page.page_type == 'exclusive'

        if 'is_private' in data:
            page.is_private = bool(data['is_private'])

        if 'group_ids' in data:
            from modules.auth.models import UserGroup
            try:
                ids = [int(x) for x in data['group_ids']]
            except (TypeError, ValueError):
                return jsonify({'success': False, 'error': 'Nieprawidlowe group_ids'}), 400
            page.allowed_groups = UserGroup.query.filter(UserGroup.id.in_(ids)).all() if ids else []

        if 'user_ids' in data:
            from modules.auth.models import User
            try:
                ids = [int(x) for x in data['user_ids']]
            except (TypeError, ValueError):
                return jsonify({'success': False, 'error': 'Nieprawidlowe user_ids'}), 400
            page.allowed_users = User.query.filter(User.id.in_(ids)).all() if ids else []

        # Aktualizacja sekcji
        limit_changes = []
        if 'sections' in data:
            limit_changes = _update_sections(page, data['sections'])

        page.updated_at = utcnow()

        db.session.commit()

        # Po commit: live update stanów sekcji u klientów z otwartą stroną pre-order
        # (Aktywna / Sold-out / Ukryta). Best-effort — awaria socketa nie może
        # wywrócić zapisu strony.
        if page.page_type == 'preorder' and 'sections' in data:
            try:
                from modules.offers.socket_events import broadcast_section_states
                broadcast_section_states(page.id)
            except Exception:
                current_app.logger.exception(
                    f"broadcast_section_states failed for page={page.id}"
                )

        # Po commit: powiadomienia dla sekcji ze zwiększonymi limitami (jak dotąd)
        if limit_changes:
            _send_notifications_for_limit_changes(page.id, limit_changes)

        # Po commit: powiadomienia o zmianie daty zakończenia
        ends_at_changed = (old_ends_at != page.ends_at)
        notifications_sent = {'email': 0, 'push': 0}

        if ends_at_changed and (notify_email or notify_push):
            # Resolver synchronicznie — żeby zwrócić liczby do frontendu
            recipients = _resolve_end_date_change_recipients(page)

            email_user_ids = [u.id for u in recipients['email_users']] if notify_email else []
            push_user_ids = recipients['push_user_ids'] if notify_push else []

            notifications_sent['email'] = len(email_user_ids)
            notifications_sent['push'] = len(push_user_ids)

            # Faktyczna wysyłka w tle. base_url przechwycony tutaj (w request
            # kontekście), bo w background threadzie url_for(_external=True)
            # nie ma SERVER_NAME i inaczej rzuca wyjątkiem.
            _dispatch_end_date_change_notifications(
                app=current_app._get_current_object(),
                base_url=request.url_root,
                page_id=page.id,
                old_ends_at=old_ends_at,
                new_ends_at=page.ends_at,
                email_user_ids=email_user_ids,
                push_user_ids=push_user_ids,
            )
            current_app.logger.info(
                f"End date change dispatched for page={page.id} "
                f"({old_ends_at} → {page.ends_at}, "
                f"email={len(email_user_ids)}, push={len(push_user_ids)})"
            )

        return jsonify({
            'success': True,
            'message': 'Zapisano',
            'updated_at': to_pl(page.updated_at).strftime('%H:%M:%S') if page.updated_at else None,
            'notifications_sent': notifications_sent,
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# Stany wyswietlania sekcji na stronie sprzedazy (kolumna OfferSection.display_state).
# 'sold_out' ma sens tylko dla sekcji z produktami — nagłówek/paragraf/zdjęcie moga byc
# wylacznie widoczne albo ukryte.
SECTION_DISPLAY_STATES = ('active', 'sold_out', 'hidden')
SECTION_SOLD_OUT_TYPES = ('product', 'set', 'variant_group', 'bonus')


def _validate_section_data(section_data):
    """
    Waliduje dane sekcji przed zapisem

    Args:
        section_data: Dane sekcji z frontendu

    Returns:
        tuple: (valid: bool, error: str or None)
    """
    section_type = section_data.get('type')

    # Walidacja stanu wyswietlania sekcji (Aktywna / Sold-out / Ukryta)
    display_state = section_data.get('display_state')
    if display_state is not None:
        if display_state not in SECTION_DISPLAY_STATES:
            return False, 'Nieprawidlowy stan sekcji'
        if display_state == 'sold_out' and section_type not in SECTION_SOLD_OUT_TYPES:
            return False, 'Stan "Sold-out" jest dostepny tylko dla sekcji z produktami'

    # Walidacja sekcji "set"
    if section_type == 'set':
        set_product_id = section_data.get('set_product_id')

        # Sprawdź czy sekcja ma grupy wariantowe w set_items
        has_variant_groups = False
        for item in section_data.get('set_items', []):
            if item.get('variant_group_id'):
                has_variant_groups = True
                break

        # set_product_id wymagany TYLKO gdy sekcja ma grupy wariantowe
        if has_variant_groups:
            if not set_product_id:
                return False, 'Musisz wybrać produkt-komplet dla sekcji Set z grupami wariantowymi'

        # Jeśli set_product_id podany, zwaliduj produkt
        if set_product_id:
            product = db.session.get(Product, set_product_id)
            if not product:
                return False, 'Wybrany produkt nie istnieje'

            # Sprawdź typ produktu
            if product.product_type and product.product_type.slug != 'exclusive':
                return False, 'Produkt-komplet musi być typu Exclusive'

    # Walidacja bonusow w secie
    if section_type == 'set' and 'bonuses' in section_data:
        for bonus_data in section_data['bonuses']:
            bonus_product_id = bonus_data.get('bonus_product_id')
            trigger_type = bonus_data.get('trigger_type')

            if not bonus_product_id:
                return False, 'Bonus musi mieć wybrany produkt gratisowy'

            if trigger_type == 'buy_products':
                required = bonus_data.get('required_products', [])
                if not required or not any(rp.get('product_id') for rp in required):
                    return False, 'Bonus typu "Kup produkty" musi mieć co najmniej 1 wymagany produkt'

            elif trigger_type in ('price_threshold', 'quantity_threshold'):
                threshold = bonus_data.get('threshold_value')
                if not threshold or float(threshold) <= 0:
                    return False, 'Bonus progowy musi mieć wartość progu większą od 0'

    # Walidacja standalone bonus section
    if section_type == 'bonus':
        bonus_product_id = section_data.get('bonus_product_id')
        trigger_type = section_data.get('bonus_trigger_type', 'buy_products')

        if not bonus_product_id:
            return False, 'Sekcja Bonus musi mieć wybrany produkt gratisowy'

        if trigger_type == 'buy_products':
            required = section_data.get('bonus_required_products', [])
            if not required or not any(rp.get('product_id') for rp in required):
                return False, 'Bonus typu "Kup produkty" musi mieć co najmniej 1 wymagany produkt'

        elif trigger_type in ('price_threshold', 'quantity_threshold'):
            threshold = section_data.get('bonus_threshold_value')
            if not threshold or float(threshold) <= 0:
                return False, 'Bonus progowy musi mieć wartość progu większą od 0'

    # Walidacja sekcji "image" - ścieżki muszą wskazywać wyłącznie na uploads/offers/
    if section_type == 'image':
        images = section_data.get('images', [])
        if not isinstance(images, list):
            return False, 'Sekcja zdjęciowa musi mieć listę zdjęć'
        for path in images:
            if not isinstance(path, str) or not path.startswith('uploads/offers/') or '..' in path:
                return False, 'Nieprawidłowa ścieżka zdjęcia w sekcji zdjęciowej'
            if len(path) > 500:
                return False, 'Ścieżka zdjęcia w sekcji zdjęciowej jest za długa'

    return True, None


def _validate_set_products_unique(page, sections_data):
    """
    Pilnuje, zeby jeden produkt-komplet nalezal do dokladnie jednej sekcji setu.

    W danych nie ma nic, co wiazaloby produkt-komplet z albumem: produkty roznych
    albumow maja te sama serie, kategorie, producenta i typ, a grupa wariantowa nie
    trzyma odniesienia do swojego OT8. Jedyna pewna regula jest strukturalna —
    ten sam produkt-komplet na dwoch stronach to zawsze pomylka (zwykle niedokonczona
    edycja po zduplikowaniu strony). Kosztuje to tyle, ze lista „Do zamowienia"
    agreguje po produkcie PONAD stronami, wiec taka pomylka konczy sie zlym
    zamowieniem u dostawcy.

    Args:
        page: OfferPage, ktora wlasnie jest zapisywana
        sections_data: lista danych sekcji z frontendu

    Raises:
        ValueError: gdy produkt-komplet jest uzyty dwa razy
    """
    # Sekcje setu z wybranym produktem-kompletem: [(id sekcji lub None, id produktu)]
    wybrane = []
    for section_data in sections_data:
        if section_data.get('type') != 'set':
            continue
        set_product_id = section_data.get('set_product_id')
        if set_product_id:
            wybrane.append((section_data.get('id'), int(set_product_id)))

    if not wybrane:
        return

    def _nazwa_produktu(product_id):
        produkt = db.session.get(Product, product_id)
        return produkt.name if produkt else f'#{product_id}'

    # 1. Kolizja w obrebie zapisywanej strony — sekcje moga jeszcze nie istniec
    #    w bazie, wiec porownujemy same przychodzace dane.
    widziane = set()
    for _, set_product_id in wybrane:
        if set_product_id in widziane:
            raise ValueError(
                f'Produkt-komplet „{_nazwa_produktu(set_product_id)}" jest wybrany '
                'w dwóch setach na tej stronie. Każdy komplet może należeć tylko '
                'do jednego setu.'
            )
        widziane.add(set_product_id)

    # 2. Kolizja z inna strona. Sekcje tej samej strony pomijamy: albo wlasnie je
    #    zapisujemy, albo zostana skasowane na koncu _update_sections().
    kolizja = db.session.query(OfferSection, OfferPage).join(
        OfferPage, OfferPage.id == OfferSection.offer_page_id
    ).filter(
        OfferSection.set_product_id.in_([pid for _, pid in wybrane]),
        OfferSection.offer_page_id != page.id,
    ).first()

    if kolizja:
        sekcja, strona_kolidujaca = kolizja
        raise ValueError(
            f'Produkt-komplet „{_nazwa_produktu(sekcja.set_product_id)}" jest już '
            f'użyty na stronie „{strona_kolidujaca.name}". Każdy komplet może '
            'należeć tylko do jednej strony.'
        )


def _update_sections(page, sections_data):
    """
    Aktualizuje sekcje strony

    Args:
        page: OfferPage object
        sections_data: Lista danych sekcji z frontendu

    Returns:
        list: Lista krotek (section, old_max, new_max, section_type) dla sekcji z zmienionymi limitami
    """
    # Unikalnosc produktu-kompletu sprawdzamy raz dla calego zapisu, a nie per
    # sekcja — kolizja moze byc miedzy dwiema sekcjami tego samego zadania.
    _validate_set_products_unique(page, sections_data)

    # Pobierz istniejące sekcje
    existing_sections = {s.id: s for s in page.sections.all()}
    existing_ids = set(existing_sections.keys())
    incoming_ids = set()

    # Śledzenie zmian limitów do powiadomień
    limit_changes = []

    for idx, section_data in enumerate(sections_data):
        # WALIDACJA - sprawdź dane sekcji przed zapisem
        valid, error = _validate_section_data(section_data)
        if not valid:
            raise ValueError(error)

        section_id = section_data.get('id')

        if section_id and section_id in existing_sections:
            # Aktualizacja istniejącej sekcji
            section = existing_sections[section_id]
            incoming_ids.add(section_id)

            # Zapamiętaj stare wartości przed zmianą
            old_max_quantity = section.max_quantity
            old_set_max_sets = section.set_max_sets
        else:
            # Nowa sekcja
            section = OfferSection(offer_page_id=page.id)
            db.session.add(section)
            old_max_quantity = None
            old_set_max_sets = None

        # Pobierz nowe wartości
        new_max_quantity = section_data.get('max_quantity')
        new_set_max_sets = section_data.get('set_max_sets')
        section_type = section_data.get('type', 'paragraph')

        # Aktualizacja danych sekcji
        section.section_type = section_type
        section.sort_order = idx
        section.content = section_data.get('content')
        section.product_id = section_data.get('product_id')
        section.min_quantity = section_data.get('min_quantity')
        section.max_quantity = new_max_quantity
        section.set_name = section_data.get('set_name')
        section.set_image = section_data.get('set_image')
        section.set_max_sets = new_set_max_sets
        # set_max_per_product: 0 oznacza brak limitu, wartość > 0 to limit sztuk na produkt
        max_per_product = section_data.get('set_max_per_product', 0)
        section.set_max_per_product = max_per_product if max_per_product and max_per_product > 0 else None
        section.variant_group_id = section_data.get('variant_group_id')
        section.set_product_id = section_data.get('set_product_id')  # NOWE: Produkt-komplet dla setu

        # Stan wyswietlania: funkcja dotyczy wylacznie stron pre-order.
        # Na exclusive sekcje zawsze pozostaja aktywne (tam dostepnoscia steruja limity).
        if page.page_type == 'preorder':
            section.display_state = section_data.get('display_state') or 'active'
        else:
            section.display_state = 'active'

        # Obsługa elementów setu
        if section.section_type == 'set' and 'set_items' in section_data:
            _update_set_items(section, section_data['set_items'])

        # Obsługa gratisów (bonusów) w secie
        if section.section_type == 'set' and 'bonuses' in section_data:
            _update_set_bonuses(section, section_data['bonuses'])

        # Obsługa standalone bonusu (sekcja typu 'bonus')
        if section.section_type == 'bonus':
            _update_standalone_bonus(section, section_data)

        # Obsługa zdjęć sekcji zdjęciowej
        if section.section_type == 'image':
            # images przeszło już _validate_section_data, ale trzymamy się listy
            # nawet gdyby ktoś wywołał tę funkcję z pominięciem walidacji
            _update_section_images(section, section_data.get('images') or [])

        # Zapisz zmiany limitów do późniejszego sprawdzenia powiadomień
        if section_type in ['product', 'variant_group']:
            if old_max_quantity is not None and new_max_quantity is not None:
                if new_max_quantity > old_max_quantity:
                    limit_changes.append((section, old_max_quantity, new_max_quantity, section_type))
        elif section_type == 'set':
            if old_set_max_sets is not None and new_set_max_sets is not None:
                if new_set_max_sets > old_set_max_sets:
                    limit_changes.append((section, old_set_max_sets, new_set_max_sets, section_type))

    # Usuń sekcje które nie są w incoming_ids
    sections_to_delete = existing_ids - incoming_ids
    for section_id in sections_to_delete:
        db.session.delete(existing_sections[section_id])

    # Zwróć informacje o zmianach limitów
    return limit_changes


def _update_set_items(section, items_data):
    """
    Aktualizuje elementy setu

    Args:
        section: OfferSection object (type='set')
        items_data: Lista danych elementów setu (mogą być produkty lub grupy wariantowe)
    """
    # Usuń istniejące elementy
    OfferSetItem.query.filter_by(section_id=section.id).delete()

    # Dodaj nowe
    for idx, item_data in enumerate(items_data):
        product_id = item_data.get('product_id')
        variant_group_id = item_data.get('variant_group_id')

        # Element musi mieć albo product_id albo variant_group_id
        if product_id or variant_group_id:
            item = OfferSetItem(
                section_id=section.id,
                product_id=product_id if product_id else None,
                variant_group_id=variant_group_id if variant_group_id else None,
                quantity_per_set=item_data.get('quantity_per_set', 1),
                sort_order=idx
            )
            db.session.add(item)


def _update_set_bonuses(section, bonuses_data):
    """
    Aktualizuje gratisy (bonusy) sekcji setu (delete-all + re-create).
    Strategia: delete all + re-create (jak _update_set_items).

    Args:
        section: OfferSection object (type='set')
        bonuses_data: Lista danych bonusow z frontendu
    """
    # Usun istniejace bonusy (ORM cascade usunie tez required_products)
    existing_bonuses = OfferSetBonus.query.filter_by(section_id=section.id).all()
    for bonus in existing_bonuses:
        db.session.delete(bonus)

    for idx, bonus_data in enumerate(bonuses_data):
        bonus_product_id = bonus_data.get('bonus_product_id')
        trigger_type = bonus_data.get('trigger_type')

        if not bonus_product_id or not trigger_type:
            continue

        threshold_value = bonus_data.get('threshold_value')
        if threshold_value is not None:
            try:
                threshold_value = float(threshold_value)
            except (ValueError, TypeError):
                threshold_value = None

        max_available = bonus_data.get('max_available')
        if max_available is not None:
            try:
                max_available = int(max_available)
                if max_available <= 0:
                    max_available = None
            except (ValueError, TypeError):
                max_available = None

        bonus = OfferSetBonus(
            section_id=section.id,
            trigger_type=trigger_type,
            threshold_value=threshold_value,
            bonus_product_id=int(bonus_product_id),
            bonus_quantity=max(1, int(bonus_data.get('bonus_quantity', 1))),
            max_available=max_available,
            when_exhausted=bonus_data.get('when_exhausted', 'hide'),
            count_full_set=bool(bonus_data.get('count_full_set', False)),
            repeatable=bool(bonus_data.get('repeatable', False)),
            is_active=bool(bonus_data.get('is_active', True)),
            sort_order=idx,
        )
        db.session.add(bonus)
        db.session.flush()  # Get bonus.id for required products

        # Dodaj wymagane produkty (tylko dla buy_products)
        if trigger_type == 'buy_products':
            for rp_data in bonus_data.get('required_products', []):
                rp_product_id = rp_data.get('product_id')
                if rp_product_id:
                    rp = OfferBonusRequiredProduct(
                        bonus_id=bonus.id,
                        product_id=int(rp_product_id),
                        min_quantity=max(1, int(rp_data.get('min_quantity', 1))),
                    )
                    db.session.add(rp)


def _update_standalone_bonus(section, section_data):
    """
    Aktualizuje standalone bonus (sekcja typu 'bonus').
    Jeden OfferSetBonus record na sekcję.

    Args:
        section: OfferSection object (type='bonus')
        section_data: Dane sekcji z frontendu
    """
    # Usuń istniejące bonusy i utwórz na nowo
    existing_bonuses = OfferSetBonus.query.filter_by(section_id=section.id).all()
    for bonus in existing_bonuses:
        db.session.delete(bonus)

    bonus_product_id = section_data.get('bonus_product_id')
    trigger_type = section_data.get('bonus_trigger_type', 'buy_products')

    if not bonus_product_id or not trigger_type:
        return

    threshold_value = section_data.get('bonus_threshold_value')
    if threshold_value is not None:
        try:
            threshold_value = float(threshold_value)
        except (ValueError, TypeError):
            threshold_value = None

    max_available = section_data.get('bonus_max_available')
    if max_available is not None:
        try:
            max_available = int(max_available)
            if max_available <= 0:
                max_available = None
        except (ValueError, TypeError):
            max_available = None

    bonus = OfferSetBonus(
        section_id=section.id,
        trigger_type=trigger_type,
        threshold_value=threshold_value,
        bonus_product_id=int(bonus_product_id),
        bonus_quantity=max(1, int(section_data.get('bonus_quantity', 1))),
        max_available=max_available,
        when_exhausted=section_data.get('bonus_when_exhausted', 'hide'),
        count_full_set=False,
        repeatable=bool(section_data.get('bonus_repeatable', False)),
        is_active=bool(section_data.get('bonus_is_active', True)),
        sort_order=0,
    )
    db.session.add(bonus)
    db.session.flush()

    # Dodaj wymagane produkty (tylko dla buy_products)
    if trigger_type == 'buy_products':
        for rp_data in section_data.get('bonus_required_products', []):
            rp_product_id = rp_data.get('product_id')
            if rp_product_id:
                rp = OfferBonusRequiredProduct(
                    bonus_id=bonus.id,
                    product_id=int(rp_product_id),
                    min_quantity=max(1, int(rp_data.get('min_quantity', 1))),
                )
                db.session.add(rp)


def _update_section_images(section, paths):
    """
    Aktualizuje zdjęcia sekcji zdjęciowej.

    Pełna wymiana listy zamiast diffowania — rekord niesie wyłącznie ścieżkę
    i kolejność, więc nie ma tu nic, co warto byłoby zachować między zapisami.

    Args:
        section: OfferSection object (type='image')
        paths (list[str]): ścieżki względne wobec static/, w docelowej kolejności
    """
    # Sekcja może być świeżo dodana i nie mieć jeszcze id
    if section.id is None:
        db.session.flush()

    # Kasujemy przez ORM, a nie bulk-delete: relacja `images` ma delete-orphan,
    # więc bulk z synchronize_session=False zostawiłby w sesji nieaktualne obiekty
    for img in section.get_images_ordered():
        db.session.delete(img)
    db.session.flush()

    for idx, path in enumerate(paths):
        db.session.add(OfferSectionImage(section_id=section.id, path=path, sort_order=idx))


def _send_notifications_for_limit_changes(page_id, limit_changes):
    """
    Wysyła powiadomienia o dostępności dla sekcji z zwiększonymi limitami.

    Args:
        page_id (int): ID strony offers
        limit_changes (list): Lista krotek (section, old_max, new_max, section_type)
    """
    try:
        from utils.offer_notifications import (
            check_and_send_notifications_for_section,
            check_and_send_notifications_for_product_section
        )

        for section, old_max, new_max, section_type in limit_changes:
            try:
                if section_type == 'set':
                    # Dla sekcji typu 'set' używamy funkcji sprawdzającej całą sekcję
                    sent = check_and_send_notifications_for_section(
                        page_id=page_id,
                        section_id=section.id,
                        old_max=old_max,
                        new_max=new_max
                    )
                else:
                    # Dla sekcji typu 'product' lub 'variant_group'
                    sent = check_and_send_notifications_for_product_section(
                        page_id=page_id,
                        section=section,
                        old_max_quantity=old_max
                    )

                if sent > 0:
                    print(f"[NOTIFICATIONS] Sent {sent} back-in-stock notifications for section {section.id}")
            except Exception as e:
                print(f"[NOTIFICATIONS] Failed to send notifications for section {section.id}: {e}")
    except Exception as e:
        print(f"[NOTIFICATIONS] Failed to import notification module: {e}")


# ============================================
# Edycja masowa stron (bulk)
# ============================================

def bulk_eligibility_error(pages, action):
    """
    Waliduje, czy akcja masowa może zostać wykonana na WSZYSTKICH podanych stronach
    (polityka „zablokuj całą akcję"). Zwraca komunikat błędu (str) albo None gdy OK.

    pages: iterowalne obiektów z atrybutami .status oraz .is_fully_closed
    action: 'publish' | 'end' | 'set-dates' | 'delete'
    """
    pages = list(pages)

    if action in ('publish', 'set-dates'):
        if any(getattr(p, 'is_fully_closed', False) for p in pages):
            return 'Nie można wykonać akcji na stronie całkowicie zamkniętej.'
        return None

    if action == 'end':
        if not all(p.status in ('active', 'paused') for p in pages):
            return 'Zamknąć można tylko strony o statusie aktywnym lub wstrzymanym.'
        return None

    if action == 'delete':
        if any(p.status == 'active' for p in pages):
            return 'Nie można usunąć aktywnej strony. Najpierw ją zamknij.'
        return None

    return 'Nieznana akcja masowa.'


def _plural_strony(n):
    """Zwraca poprawną formę rzeczownika 'strona' w bierniku dla liczby n."""
    if n == 1:
        return 'stronę'
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return 'strony'
    return 'stron'


@admin_bp.route('/offers/bulk/status', methods=['POST'])
@login_required
@admin_required
def offers_bulk_status():
    """Masowa zmiana statusu stron: action='publish'|'end'."""
    data = request.get_json() or {}
    page_ids = data.get('page_ids') or []
    action = data.get('action')

    if action not in ('publish', 'end'):
        return jsonify({'success': False, 'error': 'Nieprawidłowa akcja.'}), 400
    if not page_ids:
        return jsonify({'success': False, 'error': 'Nie wybrano żadnych stron.'}), 400

    try:
        page_ids = [int(pid) for pid in page_ids]
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowe identyfikatory stron.'}), 400

    pages = OfferPage.query.filter(OfferPage.id.in_(page_ids)).all()
    if not pages:
        return jsonify({'success': False, 'error': 'Nie znaleziono stron.'}), 404

    err = bulk_eligibility_error(pages, action)
    if err:
        return jsonify({'success': False, 'error': err}), 400

    for page in pages:
        if action == 'publish':
            page.publish()
            if page.notify_clients_on_publish:
                page._send_publish_notifications()
        else:  # end
            page.end()

    db.session.commit()

    # Broadcast zmian statusu (best-effort)
    try:
        from modules.offers.socket_events import broadcast_page_status
        for page in pages:
            broadcast_page_status(
                page.id,
                page.status,
                ends_at=iso_utc(page.ends_at)
            )
    except Exception:
        pass

    verb = 'aktywowano' if action == 'publish' else 'zakończono'
    return jsonify({
        'success': True,
        'message': f'Pomyślnie {verb} {len(pages)} {_plural_strony(len(pages))}.',
        'count': len(pages)
    })


@admin_bp.route('/offers/bulk/set-dates', methods=['POST'])
@login_required
@admin_required
def offers_bulk_set_dates():
    """Masowe ustawienie daty rozpoczęcia lub zakończenia."""
    data = request.get_json() or {}
    page_ids = data.get('page_ids') or []
    field = data.get('field')
    value = data.get('value')

    if field not in ('starts_at', 'ends_at'):
        return jsonify({'success': False, 'error': 'Nieprawidłowe pole daty.'}), 400
    if not page_ids:
        return jsonify({'success': False, 'error': 'Nie wybrano żadnych stron.'}), 400
    if not value:
        return jsonify({'success': False, 'error': 'Data jest wymagana.'}), 400

    try:
        page_ids = [int(pid) for pid in page_ids]
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowe identyfikatory stron.'}), 400

    try:
        # fromisoformat: przyjmuje też sekundy; wartość z offsetem odrzuca pl_input_to_utc
        parsed = pl_input_to_utc(datetime.fromisoformat(value))
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowy format daty.'}), 400

    pages = OfferPage.query.filter(OfferPage.id.in_(page_ids)).all()
    if not pages:
        return jsonify({'success': False, 'error': 'Nie znaleziono stron.'}), 404

    err = bulk_eligibility_error(pages, 'set-dates')
    if err:
        return jsonify({'success': False, 'error': err}), 400

    for page in pages:
        setattr(page, field, parsed)

    db.session.commit()

    label = 'rozpoczęcia' if field == 'starts_at' else 'zakończenia'
    return jsonify({
        'success': True,
        'message': f'Ustawiono datę {label} dla zaznaczonych stron ({len(pages)}).',
        'count': len(pages)
    })


@admin_bp.route('/offers/bulk/delete', methods=['POST'])
@login_required
@admin_required
def offers_bulk_delete():
    """Masowe usuwanie stron (odrzuca aktywne)."""
    import os
    from flask import current_app
    from utils.activity_logger import log_activity

    data = request.get_json() or {}
    page_ids = data.get('page_ids') or []
    if not page_ids:
        return jsonify({'success': False, 'error': 'Nie wybrano żadnych stron.'}), 400

    try:
        page_ids = [int(pid) for pid in page_ids]
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowe identyfikatory stron.'}), 400

    pages = OfferPage.query.filter(OfferPage.id.in_(page_ids)).all()
    if not pages:
        return jsonify({'success': False, 'error': 'Nie znaleziono stron.'}), 404

    err = bulk_eligibility_error(pages, 'delete')
    if err:
        return jsonify({'success': False, 'error': err}), 400

    # 1. Usuń strony (pliki + delete) — zbierz dane do logu, BEZ commitu w pętli
    log_entries = []
    for page in pages:
        name = page.name
        page_id_for_log = page.id
        orders_count = page.orders.count()

        # Usuń pliki graficzne setów
        for section in page.sections:
            if section.set_image:
                file_path = os.path.join(current_app.static_folder, section.set_image)
                if os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except OSError:
                        pass

        db.session.delete(page)
        log_entries.append({'id': page_id_for_log, 'name': name, 'orders_count': orders_count})

    # 2. Atomowy commit wszystkich usunięć
    db.session.commit()

    # 3. Log aktywności PO commicie (log_activity sam commituje — jak w offers_delete)
    for entry in log_entries:
        log_activity(
            user=current_user,
            action='offer_deleted',
            entity_type='offer',
            entity_id=entry['id'],
            old_value={'name': entry['name'], 'orders_count': entry['orders_count']},
            new_value=None
        )

    deleted = len(log_entries)
    return jsonify({
        'success': True,
        'message': f'Usunięto {deleted} {_plural_strony(deleted)}.',
        'count': deleted
    })


@admin_bp.route('/offers/bulk/report', methods=['POST'])
@login_required
@admin_required
def offers_bulk_report():
    """Generuje zbiorczy raport Excel dla zaznaczonych ofert."""
    from utils.excel_export import generate_offers_bulk_report

    data = request.get_json(silent=True) or {}
    page_ids = data.get('page_ids') or []
    if not page_ids:
        return jsonify({'success': False, 'error': 'Nie wybrano żadnych stron.'}), 400

    try:
        page_ids = [int(pid) for pid in page_ids]
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowe identyfikatory stron.'}), 400

    pages = OfferPage.query.filter(OfferPage.id.in_(page_ids)).all()
    if not pages:
        return jsonify({'success': False, 'error': 'Nie znaleziono wybranych stron.'}), 404

    # zachowaj kolejność zaznaczenia z frontu
    order = {pid: i for i, pid in enumerate(page_ids)}
    pages.sort(key=lambda p: order.get(p.id, 0))

    try:
        excel_buffer = generate_offers_bulk_report(pages)
        filename = f'raport_zbiorczy_ofert_{to_pl(utcnow()).strftime("%Y%m%d_%H%M")}.xlsx'
        return Response(
            excel_buffer.getvalue(),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            }
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': f'Błąd generowania raportu: {str(e)}'}), 500


# ============================================
# Zmiana statusu strony
# ============================================

@admin_bp.route('/offers/<int:page_id>/status', methods=['POST'])
@login_required
@admin_required
def offers_change_status(page_id):
    """Zmienia status strony offers"""
    page = OfferPage.query.get_or_404(page_id)
    data = request.get_json()
    action = data.get('action')

    if action == 'publish':
        # Publikuj natychmiast
        page.publish()
        message = 'Strona została opublikowana.'

        # Wyślij powiadomienie do klientów jeśli toggle włączony
        if page.notify_clients_on_publish:
            page._send_publish_notifications()
            message += ' Wysłano powiadomienie do klientów.'

    elif action == 'schedule':
        # Zaplanuj na datę startu
        if not page.starts_at:
            return jsonify({'success': False, 'error': 'Brak daty rozpoczęcia'}), 400
        page.schedule()
        message = f'Sprzedaż zaplanowana na {to_pl(page.starts_at).strftime("%d.%m.%Y %H:%M")}.'

    elif action == 'pause':
        # Wstrzymaj sprzedaż
        page.pause()
        message = 'Sprzedaż została wstrzymana.'

    elif action == 'resume':
        # Wznów sprzedaż
        page.resume()
        message = 'Sprzedaż została wznowiona.'

    elif action == 'end':
        # Zakończ sprzedaż
        page.end()
        message = 'Sprzedaż została zakończona.'

    elif action == 'draft':
        # Cofnij do draftu
        page.status = 'draft'
        message = 'Strona została cofnięta do wersji roboczej.'

    else:
        return jsonify({'success': False, 'error': 'Nieznana akcja'}), 400

    db.session.commit()

    # Broadcast zmiany statusu do kupujących przez SocketIO
    try:
        from modules.offers.socket_events import broadcast_page_status
        broadcast_page_status(
            page.id,
            page.status,
            ends_at=iso_utc(page.ends_at)
        )
    except Exception:
        pass

    return jsonify({
        'success': True,
        'message': message,
        'status': page.status
    })


# ============================================
# Usuwanie strony
# ============================================

@admin_bp.route('/offers/<int:page_id>/orders-count')
@login_required
@admin_required
def offers_orders_count(page_id):
    """Zwraca liczbę zamówień powiązanych ze stroną (AJAX)"""
    page = OfferPage.query.get_or_404(page_id)
    return jsonify({
        'success': True,
        'orders_count': page.orders.count()
    })


@admin_bp.route('/offers/<int:page_id>/delete', methods=['POST'])
@login_required
@admin_required
def offers_delete(page_id):
    """Usuwa stronę offers wraz z powiązanymi elementami"""
    import os
    from flask import current_app
    from utils.activity_logger import log_activity

    page = OfferPage.query.get_or_404(page_id)
    name = page.name
    page_id_for_log = page.id

    # 1. Zlicz zamówienia powiązane (przed usunięciem)
    orders_count = page.orders.count()

    # 2. Usuń pliki graficzne setów
    for section in page.sections:
        if section.set_image:
            # set_image może być ścieżką względną np. "uploads/offers/xxx.jpg"
            file_path = os.path.join(current_app.static_folder, section.set_image)
            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except OSError:
                    pass  # Ignoruj błędy usuwania plików

    # 3. Usuń stronę (CASCADE zajmie się sekcjami, rezerwacjami, powiadomieniami)
    db.session.delete(page)
    db.session.commit()

    # 4. Zaloguj aktywność
    log_activity(
        user=current_user,
        action='offer_deleted',
        entity_type='offer',
        entity_id=page_id_for_log,
        old_value={'name': name, 'orders_count': orders_count},
        new_value=None
    )

    # Sprawdź czy to AJAX request
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': True,
            'redirect': url_for('admin.offers_list'),
            'orders_affected': orders_count,
            'message': f'Strona "{name}" została usunięta.'
        })

    # Dla non-AJAX - użyj flash
    flash(f'Strona "{name}" została usunięta.', 'success')
    return redirect(url_for('admin.offers_list'))


# ============================================
# API - Pobieranie produktów (dla selecta)
# ============================================

@admin_bp.route('/offers/api/products')
@login_required
@admin_required
def offers_api_products():
    """Zwraca listę produktów do selecta (AJAX), filtrowane po page_type"""
    query = request.args.get('q', '').strip()
    page_type = request.args.get('page_type', 'exclusive')

    # Filtruj po odpowiednim typie produktu
    type_slug = 'exclusive' if page_type == 'exclusive' else 'pre-order'
    offers_type = ProductType.query.filter_by(slug=type_slug).first()
    if not offers_type:
        return jsonify([])

    products_query = Product.query.filter_by(
        is_active=True,
        product_type_id=offers_type.id
    )

    if query:
        products_query = products_query.filter(
            db.or_(
                Product.name.ilike(f'%{query}%'),
                Product.sku.ilike(f'%{query}%')
            )
        )

    products = products_query.order_by(Product.name).limit(50).all()

    return jsonify([{
        'id': p.id,
        'name': p.name,
        'sku': p.sku,
        'price': float(p.sale_price) if p.sale_price else 0,
        'image': url_for('static', filename=p.primary_image.path_compressed) if p.primary_image else None
    } for p in products])


# ============================================
# API - Pobieranie grup wariantowych
# ============================================

@admin_bp.route('/offers/api/variant-groups')
@login_required
@admin_required
def offers_api_variant_groups():
    """Zwraca listę grup wariantowych z produktami odpowiedniego typu (AJAX)"""
    from sqlalchemy import and_

    page_type = request.args.get('page_type', 'exclusive')
    type_slug = 'exclusive' if page_type == 'exclusive' else 'pre-order'
    offers_type = ProductType.query.filter_by(slug=type_slug).first()
    if not offers_type:
        return jsonify([])

    # Znajdź grupy wariantowe z produktami Offers
    variant_groups = VariantGroup.query.filter(
        VariantGroup.products.any(
            and_(
                Product.is_active == True,
                Product.product_type_id == offers_type.id
            )
        )
    ).order_by(VariantGroup.name).all()

    result = []
    for vg in variant_groups:
        # Pobierz produkty Offers z tej grupy
        offers_products = [p for p in vg.products
                             if p.is_active and p.product_type_id == offers_type.id]

        result.append({
            'id': vg.id,
            'name': vg.name,
            'product_count': len(offers_products),
            'products': [{
                'id': p.id,
                'name': p.name,
                'sku': p.sku,
                'price': float(p.sale_price) if p.sale_price else 0,
                'image': url_for('static', filename=p.primary_image.path_compressed) if p.primary_image else None
            } for p in offers_products]
        })

    return jsonify(result)


# ============================================
# API - Pobieranie pojedynczej grupy wariantowej
# ============================================

@admin_bp.route('/offers/api/variant-group/<int:group_id>')
@login_required
@admin_required
def offers_api_variant_group(group_id):
    """Zwraca pojedynczą grupę wariantową z produktami odpowiedniego typu (AJAX)"""
    from sqlalchemy import and_

    page_type = request.args.get('page_type', 'exclusive')
    type_slug = 'exclusive' if page_type == 'exclusive' else 'pre-order'
    offers_type = ProductType.query.filter_by(slug=type_slug).first()
    if not offers_type:
        return jsonify({'error': 'Typ Offers nie istnieje'}), 404

    variant_group = db.session.get(VariantGroup, group_id)
    if not variant_group:
        return jsonify({'error': 'Grupa wariantowa nie istnieje'}), 404

    # Pobierz produkty Offers z tej grupy
    offers_products = [p for p in variant_group.products
                         if p.is_active and p.product_type_id == offers_type.id]

    return jsonify({
        'id': variant_group.id,
        'name': variant_group.name,
        'product_count': len(offers_products),
        'products': [{
            'id': p.id,
            'name': p.name,
            'sku': p.sku,
            'price': float(p.sale_price) if p.sale_price else 0,
            'image': url_for('static', filename=p.primary_image.path_compressed) if p.primary_image else None
        } for p in offers_products]
    })


# ============================================
# API - Upload obrazka seta
# ============================================

@admin_bp.route('/offers/api/upload-image', methods=['POST'])
@login_required
@admin_required
def offers_upload_image():
    """Upload obrazka dla seta lub innego elementu"""
    import os
    import uuid
    from flask import current_app

    if 'image' not in request.files:
        return jsonify({'success': False, 'error': 'Brak pliku'}), 400

    file = request.files['image']
    if file.filename == '':
        return jsonify({'success': False, 'error': 'Nie wybrano pliku'}), 400

    allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''

    if file_ext not in allowed_extensions:
        return jsonify({'success': False, 'error': 'Niedozwolony typ pliku'}), 400

    unique_name = f"{uuid.uuid4().hex}.{file_ext}"
    relative_path = f'uploads/offers/{unique_name}'

    # ABSOLUTNA ścieżka do zapisu — uniezależnia od CWD gunicorna
    upload_folder = os.path.join(current_app.static_folder, 'uploads', 'offers')
    file_path = os.path.join(upload_folder, unique_name)

    try:
        os.makedirs(upload_folder, exist_ok=True)
        file.save(file_path)

        # WERYFIKACJA — czy plik faktycznie wylądował na dysku
        if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
            current_app.logger.error(
                f"[OFFER UPLOAD] file.save() nie zapisało pliku: {file_path} "
                f"(user={current_user.id}, original={file.filename})"
            )
            return jsonify({
                'success': False,
                'error': 'Plik nie zapisał się na dysku — spróbuj ponownie'
            }), 500

        # Kompresja (best-effort — jeśli pęknie, zostawiamy oryginał)
        try:
            from utils.image_processor import compress_image
            compress_image(file_path, max_size=1600, quality=85)
        except Exception as compress_err:
            current_app.logger.warning(
                f"[OFFER UPLOAD] compress_image fail dla {relative_path}: {compress_err}"
            )

        # Druga weryfikacja — po kompresji plik nadal jest na miejscu
        if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
            current_app.logger.error(
                f"[OFFER UPLOAD] plik zniknął/zerowy po kompresji: {file_path}"
            )
            return jsonify({
                'success': False,
                'error': 'Plik został uszkodzony podczas kompresji'
            }), 500

        current_app.logger.info(
            f"[OFFER UPLOAD] OK {relative_path} "
            f"({os.path.getsize(file_path)} bytes, user={current_user.id})"
        )

        return jsonify({
            'success': True,
            'path': relative_path,
            'url': url_for('static', filename=relative_path)
        })

    except Exception as e:
        # Sprzątanie po częściowo zapisanym pliku
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except OSError:
                pass
        current_app.logger.exception(
            f"[OFFER UPLOAD] wyjątek dla user={current_user.id}: {e}"
        )
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Duplikowanie strony
# ============================================

@admin_bp.route('/offers/<int:page_id>/duplicate', methods=['POST'])
@login_required
@admin_required
def offers_duplicate(page_id):
    """Duplikuje stronę offers"""
    import os
    import uuid
    import shutil

    original = OfferPage.query.get_or_404(page_id)

    def _copy_offer_upload(src_relative):
        """Kopiuje plik z `uploads/offers/` do nowej, unikalnej nazwy (konwencja jak upload:
        uuid.hex.ext). Dzięki temu kopia ma WŁASNY plik — usunięcie go lub całej
        kopii nie rusza pliku strony pierwotnej. Zwraca nową ścieżkę względną,
        lub None gdy plik źródłowy nie istnieje / kopiowanie się nie powiodło."""
        if not src_relative:
            return None
        src_path = os.path.join(current_app.static_folder, src_relative)
        if not os.path.exists(src_path):
            current_app.logger.warning(
                f"[OFFER DUPLICATE] brak pliku do skopiowania przy duplikacji: {src_relative} (page {page_id})"
            )
            return None
        ext = src_relative.rsplit('.', 1)[1].lower() if '.' in src_relative else 'png'
        new_name = f"{uuid.uuid4().hex}.{ext}"
        dst_relative = f'uploads/offers/{new_name}'
        dst_path = os.path.join(current_app.static_folder, 'uploads', 'offers', new_name)
        try:
            os.makedirs(os.path.dirname(dst_path), exist_ok=True)
            shutil.copy2(src_path, dst_path)
        except OSError as e:
            current_app.logger.error(
                f"[OFFER DUPLICATE] nie udało się skopiować pliku {src_relative}: {e}"
            )
            return None
        return dst_relative

    # Nowa strona
    new_page = OfferPage(
        name=f'{original.name} (kopia)',
        description=original.description,
        token=OfferPage.generate_token(),
        status='draft',
        page_type=original.page_type,
        is_private=original.is_private,
        pob_only=original.pob_only,
        preview_enabled=original.preview_enabled,
        footer_content=original.footer_content,
        payment_stages=original.payment_stages,
        created_by=current_user.id
    )
    # Kopia ma tych samych odbiorców co oryginał
    new_page.allowed_groups = list(original.allowed_groups)
    new_page.allowed_users = list(original.allowed_users)
    db.session.add(new_page)
    db.session.flush()  # Aby uzyskać ID

    # Kopiuj sekcje
    for section in original.get_sections_ordered():
        new_section = OfferSection(
            offer_page_id=new_page.id,
            section_type=section.section_type,
            sort_order=section.sort_order,
            content=section.content,
            product_id=section.product_id,
            min_quantity=section.min_quantity,
            max_quantity=section.max_quantity,
            set_name=section.set_name,
            set_image=_copy_offer_upload(section.set_image),
            set_max_sets=section.set_max_sets,
            set_max_per_product=section.set_max_per_product,
            # Produkt-komplet celowo NIE jest kopiowany: kazdy moze nalezec tylko
            # do jednej strony (_validate_set_products_unique). Kopia z przepisanym
            # OT8 nie przeszlaby zapisu, a gdy ktos podmieni same produkty setu
            # i zapomni o tym polu, blad idzie dalej — tak powstal przypadek
            # „Whos fans" wskazujacego na OT8 z „Jump up".
            set_product_id=None,
            variant_group_id=section.variant_group_id
        )
        db.session.add(new_section)
        db.session.flush()

        # Kopiuj elementy setu
        if section.section_type == 'set':
            for item in section.get_set_items_ordered():
                new_item = OfferSetItem(
                    section_id=new_section.id,
                    product_id=item.product_id,
                    variant_group_id=item.variant_group_id,
                    quantity_per_set=item.quantity_per_set,
                    sort_order=item.sort_order
                )
                db.session.add(new_item)

            # Kopiuj bonusy (gratisy)
            for bonus in section.bonuses.order_by(OfferSetBonus.sort_order).all():
                new_bonus = OfferSetBonus(
                    section_id=new_section.id,
                    trigger_type=bonus.trigger_type,
                    threshold_value=bonus.threshold_value,
                    bonus_product_id=bonus.bonus_product_id,
                    bonus_quantity=bonus.bonus_quantity,
                    max_available=bonus.max_available,
                    when_exhausted=bonus.when_exhausted,
                    count_full_set=bonus.count_full_set,
                    repeatable=bonus.repeatable,
                    is_active=bonus.is_active,
                    sort_order=bonus.sort_order,
                )
                db.session.add(new_bonus)
                db.session.flush()

                # Kopiuj wymagane produkty
                for rp in bonus.required_products:
                    new_rp = OfferBonusRequiredProduct(
                        bonus_id=new_bonus.id,
                        product_id=rp.product_id,
                        min_quantity=rp.min_quantity,
                    )
                    db.session.add(new_rp)

        # Kopiuj zdjęcia sekcji zdjęciowej — każda kopia dostaje WŁASNE pliki,
        # żeby usunięcie zdjęcia w kopii nie psuło strony pierwotnej
        if section.section_type == 'image':
            for img in section.get_images_ordered():
                nowa_sciezka = _copy_offer_upload(img.path)
                if nowa_sciezka is None:
                    continue
                db.session.add(OfferSectionImage(
                    section_id=new_section.id,
                    path=nowa_sciezka,
                    sort_order=img.sort_order
                ))

    db.session.commit()

    flash(f'Strona została zduplikowana jako "{new_page.name}".', 'success')
    return redirect(url_for('admin.offers_edit', page_id=new_page.id))


# ============================================
# Termin płatności na otwartej stronie sprzedaży
# ============================================

def _powiadom_o_terminie_strony(page_id, nowy_termin):
    """Woła wspólną reakcję na zmianę terminu PO commicie; błąd nie psuje zapisu."""
    try:
        from utils.payment_deadlines import po_zmianie_terminu
        from modules.orders.models import Order
        ids = [oid for (oid,) in db.session.query(Order.id).filter(
            Order.offer_page_id == page_id, Order.status != 'anulowane').all()]
        return po_zmianie_terminu('product', ids, nowy_termin)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Nie udało się powiadomić o terminie płatności strony %s', page_id)
        return 0


@admin_bp.route('/offers/<int:page_id>/payment-deadline', methods=['POST'])
@login_required
@admin_required
def offers_set_payment_deadline(page_id):
    """Ustawia/czyści termin płatności otwartej strony (poza autozapisem, żeby nie słać maili za każdym wyborem daty)."""
    page = OfferPage.query.get_or_404(page_id)
    # Exclusive: klientki płacą dopiero po zamknięciu, a termin podaje okno zamknięcia
    # (i maile zamknięcia) — tu go nie ustawiamy.
    if page.page_type != 'preorder':
        return jsonify({'success': False,
                        'error': 'Termin płatności dla strony exclusive ustawiasz przy zamykaniu strony.'}), 400
    data = request.get_json(silent=True) or {}
    try:
        nowy = parse_pl_input(data.get('payment_deadline'))
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Nieprawidłowy format daty terminu płatności.'}), 400

    if nowy is not None and nowy <= utcnow():
        return jsonify({'success': False, 'error': 'Termin płatności musi być w przyszłości.'}), 400

    if nowy == page.payment_deadline:
        return jsonify({'success': True, 'mails': 0})

    page.payment_deadline = nowy
    db.session.commit()

    maile = 0
    if nowy is not None:
        maile = _powiadom_o_terminie_strony(page.id, nowy) or 0
    return jsonify({'success': True, 'mails': maile})


# ============================================
# Całkowite zamknięcie strony Offers
# ============================================

@admin_bp.route('/offers/<int:page_id>/close-complete', methods=['POST'])
@login_required
@admin_required
def offers_close_complete(page_id):
    """
    Całkowicie zamyka stronę Offers.

    Wykonuje:
    1. Algorytm alokacji setów (pierwsi zamawiający dostają produkty)
    2. Ustawia flagę is_fully_closed
    3. Opcjonalnie wysyła emaile do klientów

    Tylko Admin może wykonać tę operację.
    """
    from utils.offer_closure import close_offer_page

    page = OfferPage.query.get_or_404(page_id)

    # Sprawdź warunki
    if page.status != 'ended':
        return jsonify({
            'success': False,
            'error': 'Strona musi mieć status "Zakończona" (ended) aby ją całkowicie zamknąć.'
        }), 400

    if page.is_fully_closed:
        return jsonify({
            'success': False,
            'error': 'Ta strona została już całkowicie zamknięta.'
        }), 400

    # Pobierz dane z request
    data = request.get_json() or {}
    payment_deadline_str = data.get('payment_deadline')

    # Walidacja deadline (wymagany)
    if not payment_deadline_str:
        return jsonify({
            'success': False,
            'error': 'Termin płatności jest wymagany.'
        }), 400

    try:
        payment_deadline = pl_input_to_utc(datetime.fromisoformat(payment_deadline_str))
    except (ValueError, TypeError):
        return jsonify({
            'success': False,
            'error': 'Nieprawidłowy format daty terminu płatności.'
        }), 400

    if payment_deadline <= utcnow():
        return jsonify({
            'success': False,
            'error': 'Termin płatności musi być w przyszłości.'
        }), 400

    # Zapisz deadline na OfferPage
    page.payment_deadline = payment_deadline

    # Pre-order: uproszczone zamknięcie (bez kompletowania setów, bez maili)
    if page.page_type == 'preorder':
        from utils.activity_logger import log_activity
        page.is_fully_closed = True
        page.closed_at = utcnow()
        page.closed_by_id = current_user.id
        db.session.commit()

        log_activity(
            user=current_user,
            action='offer_closed',
            entity_type='offer',
            entity_id=page.id,
            new_value=page.name,
        )

        return jsonify({
            'success': True,
            'message': 'Strona pre-order została zamknięta.',
            'redirect': url_for('admin.offers_list')
        })

    # Exclusive: full closure with set allocation
    # Pobierz opcję wysyłki emaili
    send_emails = data.get('send_emails', True)

    try:
        result = close_offer_page(
            page_id=page_id,
            user_id=current_user.id,
            send_emails=send_emails
        )

        return jsonify({
            'success': True,
            'message': 'Strona została całkowicie zamknięta.',
            'allocation': result.get('allocation'),
            'redirect': url_for('admin.offers_summary', page_id=page_id)
        })

    except ValueError as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'success': False,
            'error': f'Wystąpił błąd: {str(e)}'
        }), 500


# ============================================
# Podsumowanie zamkniętej strony Offers
# ============================================

@admin_bp.route('/offers/<int:page_id>/live')
@login_required
@mod_required
def offers_live(page_id):
    """
    LIVE Dashboard — statystyki w czasie rzeczywistym dla aktywnych stron Offers.
    Dostępny gdy strona NIE jest is_fully_closed.
    """
    from utils.offer_closure import get_live_summary

    page = OfferPage.query.get_or_404(page_id)

    # Tylko dla niezamkniętych stron
    if page.is_fully_closed:
        flash('Ta strona jest już zamknięta. Użyj podsumowania.', 'info')
        return redirect(url_for('admin.offers_summary', page_id=page_id))

    include_financials = current_user.role == 'admin'
    summary = get_live_summary(page_id, include_financials=include_financials)

    # Serializacja zamówień do JSON
    orders_json_list = []
    for o in summary.get('orders', []):
        orders_json_list.append({
            'order_id': o['order_id'],
            'order_number': o['order_number'],
            'customer_name': o['customer_name'] or '-',
            'customer_email': o['customer_email'] or '',
            'customer_phone': o.get('customer_phone') or '',
            'created_at': to_pl(o['created_at']).strftime('%d.%m.%Y %H:%M') if o['created_at'] else '',
            'total_amount': o['total_amount'],
            'item_count': sum(item['quantity'] for item in o['order_items']),
            'items': o['order_items'],
            'payment_badge': o.get('payment_badge'),
        })

    return render_template(
        'admin/offers/live_dashboard.html',
        title=f'LIVE: {page.name}',
        page=page,
        summary=summary,
        include_financials=include_financials,
        orders_json=htmlsafe_json_dumps(orders_json_list, dumps=json.dumps, default=str),
    )


@admin_bp.route('/offers/<int:page_id>/summary')
@login_required
@mod_required
def offers_summary(page_id):
    """
    Wyświetla podsumowanie sprzedaży dla zamkniętej strony Offers.

    Admin widzi pełne dane finansowe, Mod widzi wersję bez finansów.
    """
    from utils.offer_closure import get_page_summary

    page = OfferPage.query.get_or_404(page_id)

    # Sprawdź czy strona jest zamknięta
    if not page.is_fully_closed:
        flash('Ta strona nie została jeszcze całkowicie zamknięta.', 'warning')
        return redirect(url_for('admin.offers_list'))

    # Pobierz podsumowanie (Admin z finansami, Mod bez)
    include_financials = current_user.role == 'admin'
    summary = get_page_summary(page_id, include_financials=include_financials)

    # Serializacja zamówień do JSON dla JS (search, pagination)
    import json
    orders_json_list = []
    for o in summary.get('orders', []):
        orders_json_list.append({
            'order_id': o['order_id'],
            'order_number': o['order_number'],
            'customer_name': o['customer_name'] or '-',
            'customer_email': o['customer_email'] or '',
            'customer_phone': o.get('customer_phone') or '',
            'created_at': to_pl(o['created_at']).strftime('%d.%m.%Y %H:%M') if o['created_at'] else '',
            'total_amount': o['total_amount'],
            'item_count': sum(item['quantity'] for item in o['order_items']),
            'items': o['order_items'],
            'created_by_admin_id': o.get('created_by_admin_id'),
            'payment_badge': o.get('payment_badge'),
            'status': o.get('status'),
            'is_paid': o.get('is_paid'),
        })

    return render_template(
        'admin/offers/summary.html',
        title=f'Podsumowanie: {page.name}',
        page=page,
        summary=summary,
        include_financials=include_financials,
        orders_json=htmlsafe_json_dumps(orders_json_list, dumps=json.dumps, default=str),
        sets_json=json.dumps(summary.get('sets', []), default=str),
    )


# ============================================
# Masowe anulowanie zamówień z podsumowania
# ============================================

@admin_bp.route('/offers/<int:page_id>/orders/cancel', methods=['POST'])
@login_required
@admin_required
def offers_cancel_orders(page_id):
    """
    Masowe anulowanie wybranych zamówień z zamkniętej strony Offer.

    Nieopłacone → 'anulowane', opłacone → 'do_zwrotu'. Tylko admin — masowa
    zmiana statusów i pieniądze do oddania to nie jest operacja dla moda.
    """
    from utils.offer_closure import cancel_offer_orders

    page = OfferPage.query.get_or_404(page_id)

    if not page.is_fully_closed:
        return jsonify({
            'success': False,
            'message': 'Ta strona nie została jeszcze całkowicie zamknięta.'
        }), 400

    data = request.get_json(silent=True) or {}
    order_ids = data.get('order_ids') or []
    reason = (data.get('reason') or '').strip()
    notify = bool(data.get('notify', True))

    if not isinstance(order_ids, list) or not order_ids:
        return jsonify({'success': False, 'message': 'Nie wskazano żadnych zamówień.'}), 400

    try:
        order_ids = [int(oid) for oid in order_ids]
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': 'Nieprawidłowe ID zamówień.'}), 400

    if not reason:
        return jsonify({'success': False, 'message': 'Powód anulowania jest wymagany.'}), 400
    if len(reason) > 500:
        return jsonify({
            'success': False,
            'message': 'Powód może mieć maksymalnie 500 znaków.'
        }), 400

    try:
        result = cancel_offer_orders(
            page_id=page.id,
            order_ids=order_ids,
            reason=reason,
            admin_user_id=current_user.id,
            notify=notify,
        )
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(exc)}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            f'Masowe anulowanie zamówień nie powiodło się (page_id={page.id})'
        )
        return jsonify({
            'success': False,
            'message': 'Nie udało się anulować zamówień. Spróbuj ponownie.'
        }), 500

    zmienione = result['cancelled'] + result['to_refund']
    czesci = [f'Anulowano {zmienione} zamówień']
    if result['to_refund']:
        czesci.append(f'{result["to_refund"]} oznaczono do zwrotu')
    if result['skipped']:
        czesci.append(f'{result["skipped"]} pominięto')

    return jsonify({
        'success': True,
        'cancelled': result['cancelled'],
        'to_refund': result['to_refund'],
        'skipped': result['skipped'],
        'notified': result['notified'],
        'message': ', '.join(czesci) + '.',
    })


# ============================================
# Przeliczanie gratisów wstecz
# ============================================

@admin_bp.route('/offers/<int:page_id>/pob-only', methods=['POST'])
@login_required
@admin_required
def offers_set_pob_only(page_id):
    """Przełącznik „Sprzedaż samych POB-ów” z podsumowania strony.

    Zamknięte strony nie mają przycisku „Edytuj”, a oznaczenie trzeba czasem
    ustawić już po sprzedaży (paczki jeszcze nie wyszły). Zmienia tylko tę flagę.
    """
    page = OfferPage.query.get_or_404(page_id)
    if page.page_type != 'exclusive':
        return jsonify({'success': False,
                        'error': '„Same POB-y” dotyczą tylko stron exclusive.'}), 400

    data = request.get_json(silent=True) or {}
    page.pob_only = bool(data.get('pob_only'))
    db.session.commit()
    return jsonify({
        'success': True,
        'pob_only': page.pob_only,
        'message': ('Oznaczono jako sprzedaż samych POB-ów' if page.pob_only
                    else 'Wyłączono „same POB-y”'),
    })


@admin_bp.route('/offers/<int:page_id>/bonuses/recalc', methods=['GET', 'POST'])
@login_required
@admin_required
def offers_recalc_bonuses(page_id):
    """
    Gratisy dodane do strony po złożeniu części zamówień.

    GET — podgląd: komu i ile gratisów brakuje (nic nie zapisuje).
    POST — dopisuje brakujące gratisy do zamówień.
    """
    from modules.offers.bonus_recalc import plan_bonus_recalc, apply_bonus_recalc
    from utils.activity_logger import log_activity

    page = OfferPage.query.get_or_404(page_id)
    if page.page_type != 'exclusive':
        return jsonify({'success': False,
                        'message': 'Przeliczanie gratisów działa tylko na stronach exclusive.'}), 400

    if request.method == 'GET':
        return jsonify({'success': True, 'rows': plan_bonus_recalc(page)})

    try:
        rows = apply_bonus_recalc(page)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(f'Przeliczanie gratisów nie powiodło się (page_id={page.id})')
        return jsonify({'success': False,
                        'message': 'Nie udało się dopisać gratisów. Spróbuj ponownie.'}), 500

    added = [r for r in rows if not r['skipped']]
    skipped = [r for r in rows if r['skipped']]
    for r in added:
        try:
            log_activity(
                user=current_user,
                action='order_gratis_added',
                entity_type='order',
                entity_id=r['order_id'],
                new_value={'product_id': r['product_id'], 'product_name': r['product_name'],
                           'quantity': r['quantity'], 'source': 'przeliczenie gratisów',
                           'offer_page_id': page.id},
            )
        except Exception:
            pass

    message = f'Dopisano gratisy do {len(added)} zamówień.' if added else 'Wszystkie gratisy były już na miejscu.'
    if skipped:
        message += f' Pominięto {len(skipped)} (zamówienia już spakowane lub wysłane).'
    return jsonify({'success': True, 'added': len(added), 'skipped': len(skipped),
                    'rows': rows, 'message': message})


# ============================================
# Aktualizacja ustawień Offers Closure
# ============================================

@admin_bp.route('/offers/settings', methods=['POST'])
@login_required
@admin_required
def update_offers_closure_settings():
    """Update offers closure settings"""
    from modules.auth.models import Settings
    from utils.activity_logger import log_activity
    from utils.closure_settings import CLOSURE_STATUS_KEYS, validate_closure_statuses
    import json

    # Get form data
    fully_fulfilled = request.form.get('offers_closure_status_fully_fulfilled')
    partially_fulfilled = request.form.get('offers_closure_status_partially_fulfilled')
    not_fulfilled = request.form.get('offers_closure_status_not_fulfilled')

    # Validate
    wybrane = {
        'fully_fulfilled': fully_fulfilled,
        'partially_fulfilled': partially_fulfilled,
        'not_fulfilled': not_fulfilled,
    }

    # Walidacja slugów: orders.status to klucz obcy do słownika statusów. Slug spoza
    # słownika zapisałby się bez szemrania i wywalił dopiero przy domykaniu oferty —
    # w transakcji, której rollback cofa alokację setów i wyzerowane ceny.
    bledy = validate_closure_statuses(wybrane)
    if bledy:
        flash(bledy[0], 'error')
        return redirect(url_for('admin.offers_settings'))

    # Helper function to set setting value
    def set_setting_value(key, value):
        setting = Settings.query.filter_by(key=key).first()
        if setting:
            setting.value = value
        else:
            setting = Settings(key=key, value=value, type='string')
            db.session.add(setting)

    # Update settings (nazwy kluczy: utils/closure_settings.py — jedno źródło prawdy
    # dla zapisu, odczytu i prefillu formularza)
    for kategoria, slug in wybrane.items():
        set_setting_value(CLOSURE_STATUS_KEYS[kategoria], slug)
    db.session.commit()

    # Log activity
    log_activity(
        user=current_user,
        action='offers_closure_settings_updated',
        entity_type='offers_settings',
        entity_id=None,
        new_value=json.dumps({
            'fully_fulfilled': fully_fulfilled,
            'partially_fulfilled': partially_fulfilled,
            'not_fulfilled': not_fulfilled
        })
    )

    flash('Ustawienia automatycznego przenoszenia zostały zaktualizowane.', 'success')
    return redirect(url_for('admin.offers_settings'))


# ============================================
# Aktualizacja globalnych ustawień Auto-zwiększania max
# ============================================

@admin_bp.route('/offers/settings/auto-increase', methods=['POST'])
@login_required
@admin_required
def update_global_auto_increase_settings():
    """Update global auto-increase settings (stored in settings table)"""
    from utils.activity_logger import log_activity
    from modules.auth.models import Settings
    import json

    # Get form data
    auto_increase_enabled = request.form.get('auto_increase_enabled') == 'true'
    auto_increase_product_threshold = request.form.get('auto_increase_product_threshold', type=int)
    auto_increase_set_threshold = request.form.get('auto_increase_set_threshold', type=int)
    auto_increase_amount = request.form.get('auto_increase_amount', type=int)

    # Validate
    if auto_increase_product_threshold is None or auto_increase_product_threshold < 0 or auto_increase_product_threshold > 100:
        return jsonify({'success': False, 'error': 'Próg wyprzedania produktu musi być między 0 a 100'}), 400

    if auto_increase_set_threshold is None or auto_increase_set_threshold < 0 or auto_increase_set_threshold > 100:
        return jsonify({'success': False, 'error': 'Próg wyprzedanych produktów w secie musi być między 0 a 100'}), 400

    if auto_increase_amount is None or auto_increase_amount < 1:
        return jsonify({'success': False, 'error': 'Zwiększenie max musi być co najmniej 1'}), 400

    # Helper function to update or create setting
    def update_setting(key, value):
        setting = Settings.query.filter_by(key=key).first()
        if setting:
            setting.value = str(value)
        else:
            setting = Settings(key=key, value=str(value), type='string')
            db.session.add(setting)

    # Store old values for activity log
    def get_setting_value(key, default):
        setting = Settings.query.filter_by(key=key).first()
        return setting.value if setting else default

    old_values = {
        'enabled': get_setting_value('auto_increase_enabled', 'false') == 'true',
        'product_threshold': int(get_setting_value('auto_increase_product_threshold', '100')),
        'set_threshold': int(get_setting_value('auto_increase_set_threshold', '50')),
        'amount': int(get_setting_value('auto_increase_amount', '1'))
    }

    # Update settings in database
    update_setting('auto_increase_enabled', 'true' if auto_increase_enabled else 'false')
    update_setting('auto_increase_product_threshold', str(auto_increase_product_threshold))
    update_setting('auto_increase_set_threshold', str(auto_increase_set_threshold))
    update_setting('auto_increase_amount', str(auto_increase_amount))

    db.session.commit()

    # Log activity
    log_activity(
        user=current_user,
        action='global_auto_increase_settings_updated',
        entity_type='Settings',
        entity_id=None,
        old_value=json.dumps(old_values),
        new_value=json.dumps({
            'enabled': auto_increase_enabled,
            'product_threshold': auto_increase_product_threshold,
            'set_threshold': auto_increase_set_threshold,
            'amount': auto_increase_amount
        })
    )

    return jsonify({
        'success': True,
        'message': 'Ustawienia auto-zwiększania zostały zapisane.'
    })


# ============================================
# Payment Reminder Rules CRUD
# ============================================

@admin_bp.route('/offers/settings/payment-reminders/add', methods=['POST'])
@login_required
@admin_required
def add_payment_reminder_rule():
    """Dodaje nową regułę przypomnienia o płatności."""
    from modules.offers.reminder_models import PaymentReminderConfig
    from utils.activity_logger import log_activity
    import json

    data = request.get_json() or {}
    reminder_type = data.get('reminder_type')
    hours = data.get('hours')

    if reminder_type not in ('before_deadline', 'after_order_placed'):
        return jsonify({'success': False, 'error': 'Nieprawidłowy typ przypomnienia.'}), 400

    if not hours or not isinstance(hours, int) or hours < 1:
        return jsonify({'success': False, 'error': 'Liczba godzin musi być liczbą całkowitą >= 1.'}), 400

    existing = PaymentReminderConfig.query.filter_by(
        reminder_type=reminder_type, hours=hours, enabled=True
    ).first()
    if existing:
        return jsonify({'success': False, 'error': 'Taka reguła już istnieje.'}), 400

    rule = PaymentReminderConfig(
        reminder_type=reminder_type,
        hours=hours,
        payment_stage='product',
        enabled=True
    )
    db.session.add(rule)
    db.session.commit()

    log_activity(
        user=current_user,
        action='payment_reminder_rule_added',
        entity_type='payment_reminder_config',
        entity_id=rule.id,
        new_value=json.dumps({'type': reminder_type, 'hours': hours})
    )

    return jsonify({
        'success': True,
        'rule': {'id': rule.id, 'reminder_type': rule.reminder_type, 'hours': rule.hours}
    })


@admin_bp.route('/offers/settings/payment-reminders/delete', methods=['POST'])
@login_required
@admin_required
def delete_payment_reminder_rule():
    """Usuwa regułę przypomnienia o płatności."""
    from modules.offers.reminder_models import PaymentReminderConfig
    from utils.activity_logger import log_activity
    import json

    data = request.get_json() or {}
    rule_id = data.get('rule_id')

    if not rule_id:
        return jsonify({'success': False, 'error': 'Brak ID reguły.'}), 400

    rule = db.session.get(PaymentReminderConfig, rule_id)
    if not rule:
        return jsonify({'success': False, 'error': 'Reguła nie istnieje.'}), 404

    log_activity(
        user=current_user,
        action='payment_reminder_rule_deleted',
        entity_type='payment_reminder_config',
        entity_id=rule.id,
        old_value=json.dumps({'type': rule.reminder_type, 'hours': rule.hours})
    )

    db.session.delete(rule)
    db.session.commit()

    return jsonify({'success': True})


# ============================================
# Strefy czasowe w podpowiedzi przy godzinach
# ============================================

def _save_display_timezones(strefy, stare):
    """Zapisuje listę miast i loguje zmianę (stara/nowa lista w logu aktywności)."""
    from modules.auth.models import Settings
    from utils.activity_logger import log_activity
    from utils.timeutil import DISPLAY_TIMEZONES_KEY

    Settings.set_value(
        DISPLAY_TIMEZONES_KEY, json.dumps(strefy, ensure_ascii=False),
        updated_by=current_user.id, type='json',
        description='Miasta w podpowiedzi przy wyświetlanych godzinach',
    )
    log_activity(
        user=current_user,
        action='display_timezones_updated',
        entity_type='Settings',
        entity_id=None,
        old_value=json.dumps(stare, ensure_ascii=False),
        new_value=json.dumps(strefy, ensure_ascii=False),
    )


@admin_bp.route('/offers/settings/timezones', methods=['POST'])
@login_required
@admin_required
def add_display_timezone():
    """Dodaje miasto do podpowiedzi przy godzinach: `{"label": "Londyn", "tz": "Europe/London"}`."""
    from zoneinfo import available_timezones
    from utils.timeutil import get_display_timezones

    data = request.get_json(silent=True) or {}
    label = data.get('label')
    tz = data.get('tz')

    if not isinstance(label, str) or not label.strip():
        return jsonify({'success': False, 'error': 'Podaj nazwę miasta.'}), 400
    label = label.strip()
    if len(label) > DISPLAY_TIMEZONE_LABEL_MAX:
        return jsonify({'success': False,
                        'error': f'Nazwa miasta może mieć najwyżej {DISPLAY_TIMEZONE_LABEL_MAX} znaków.'}), 400
    if not isinstance(tz, str) or tz not in available_timezones():
        return jsonify({'success': False, 'error': 'Nieznana strefa czasowa.'}), 400

    stare = get_display_timezones()
    if any(s['tz'] == tz for s in stare):
        return jsonify({'success': False, 'error': 'Ta strefa jest już na liście.'}), 400
    if len(stare) >= DISPLAY_TIMEZONES_MAX:
        return jsonify({'success': False,
                        'error': f'Można dodać najwyżej {DISPLAY_TIMEZONES_MAX} miast.'}), 400

    wpis = {'label': label, 'tz': tz}
    _save_display_timezones(stare + [wpis], stare)
    return jsonify({'success': True, 'timezone': wpis})


@admin_bp.route('/offers/settings/timezones/delete', methods=['POST'])
@login_required
@admin_required
def delete_display_timezone():
    """Usuwa miasto z podpowiedzi (po strefie). Pusta lista wyłącza podpowiedź."""
    from utils.timeutil import get_display_timezones

    data = request.get_json(silent=True) or {}
    tz = data.get('tz')

    stare = get_display_timezones()
    nowe = [s for s in stare if s['tz'] != tz]
    if len(nowe) == len(stare):
        return jsonify({'success': False, 'error': 'Tej strefy nie ma na liście.'}), 404

    _save_display_timezones(nowe, stare)
    return jsonify({'success': True})


# ============================================
# Export Excel zamkniętej strony Offers
# ============================================

@admin_bp.route('/offers/<int:page_id>/live/export-excel')
@login_required
@admin_required
def offers_live_export_excel(page_id):
    """
    Generuje i pobiera plik Excel z danymi LIVE dla aktywnej strony Offers.
    Tylko Admin może pobrać Excel.
    """
    from utils.excel_export import generate_offer_live_excel
    from utils.offer_closure import get_live_summary

    page = OfferPage.query.get_or_404(page_id)

    try:
        summary = get_live_summary(page_id, include_financials=True)
        excel_buffer = generate_offer_live_excel(page, summary)

        safe_name = "".join(c for c in page.name if c.isalnum() or c in (' ', '-', '_')).strip()
        safe_name = safe_name.replace(' ', '_')[:50]
        filename = f'offers_LIVE_{safe_name}_{to_pl(utcnow()).strftime("%Y%m%d_%H%M")}.xlsx'

        return Response(
            excel_buffer.getvalue(),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            }
        )

    except Exception as e:
        import traceback
        traceback.print_exc()
        flash(f'Błąd generowania pliku Excel: {str(e)}', 'error')
        return redirect(url_for('admin.offers_live', page_id=page_id))


@admin_bp.route('/offers/<int:page_id>/export-excel')
@login_required
@admin_required
def offers_export_excel(page_id):
    """
    Generuje i pobiera plik Excel z zamówieniami dla zamkniętej strony Offers.

    Tylko Admin może pobrać Excel.
    """
    from utils.excel_export import generate_offer_closure_excel
    from utils.offer_closure import get_page_summary

    page = OfferPage.query.get_or_404(page_id)

    # Sprawdź czy strona jest zamknięta
    if not page.is_fully_closed:
        flash('Ta strona nie została jeszcze całkowicie zamknięta.', 'warning')
        return redirect(url_for('admin.offers_list'))

    try:
        summary = get_page_summary(page_id, include_financials=True)
        excel_buffer = generate_offer_closure_excel(page, summary)

        # Generuj nazwę pliku
        safe_name = "".join(c for c in page.name if c.isalnum() or c in (' ', '-', '_')).strip()
        safe_name = safe_name.replace(' ', '_')[:50]  # Max 50 znaków
        filename = f'offers_{safe_name}_{to_pl(page.closed_at).strftime("%Y%m%d")}.xlsx'

        return Response(
            excel_buffer.getvalue(),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            }
        )

    except Exception as e:
        flash(f'Błąd generowania pliku Excel: {str(e)}', 'error')
        return redirect(url_for('admin.offers_summary', page_id=page_id))


# ============================================
# Powiadomienia o zmianie daty zakończenia
# ============================================

def _resolve_end_date_change_recipients(page):
    """
    Rozwiązuje listy odbiorców powiadomień o zmianie daty zakończenia sprzedaży.

    E-mail (zgodnie z RODO):
        - Klienci z aktywnym (nieanulowanym) zamówieniem na tej stronie
          → mail transakcyjny (wykonanie umowy)
        - Klienci z marketing_consent=True
          → mail informacyjny
        - Wynik = unia obu zbiorów (po User.id, bez duplikatów)
        - Filtr bazowy: User.role='client', User.is_active=True

    Push:
        - Wszyscy aktywni klienci z włączoną kategorią sale_date_changes

    Returns:
        dict: {'email_users': [User, ...], 'push_user_ids': [int, ...]}
    """
    from modules.auth.models import User
    from modules.orders.models import Order
    from modules.notifications.models import NotificationPreference
    from sqlalchemy import or_

    # E-mail recipients
    buyer_ids_subq = (
        db.session.query(Order.user_id)
        .filter(
            Order.offer_page_id == page.id,
            Order.user_id.isnot(None),
            Order.status != 'anulowane',
        )
        .distinct()
        .subquery()
    )

    email_users = (
        User.query
        .filter(User.role == 'client', User.is_active == True)
        .filter(or_(
            User.marketing_consent == True,
            User.id.in_(buyer_ids_subq),
        ))
        .all()
    )

    # Push recipients
    push_users = (
        db.session.query(User.id)
        .join(NotificationPreference, NotificationPreference.user_id == User.id)
        .filter(
            User.role == 'client',
            User.is_active == True,
            NotificationPreference.sale_date_changes == True,
        )
        .all()
    )
    push_user_ids = [row[0] for row in push_users]

    return {
        'email_users': email_users,
        'push_user_ids': push_user_ids,
    }


def _dispatch_end_date_change_notifications(app, base_url, page_id, old_ends_at, new_ends_at,
                                             email_user_ids, push_user_ids):
    """
    Uruchamia wysyłki w background thread. Każdy kanał ma osłonę try/except,
    błąd jednego nie zatrzymuje drugiego.

    Args:
        app: Flask app instance (do app_context w threadzie)
        base_url (str): request.url_root z oryginalnego żądania — używany do
                        test_request_context, by url_for(_external=True) działał
                        w threadzie bez skonfigurowanego SERVER_NAME
        page_id (int): ID strony (re-load wewnątrz threadu, bo obiekty SA
                       z głównego requestu mogą być detached)
        old_ends_at: datetime lub None
        new_ends_at: datetime lub None
        email_user_ids: lista ID Userów do wysyłki e-mail (puste = pomiń kanał)
        push_user_ids: lista ID Userów do wysyłki push (puste = pomiń kanał)
    """
    import threading

    def _run():
        # test_request_context dostarcza app context ORAZ kontekst żądania z
        # podanym base_url — dzięki temu url_for(_external=True) w mailach/push
        # buduje pełne linki mimo braku SERVER_NAME w configu.
        with app.test_request_context(base_url=base_url):
            try:
                from modules.auth.models import User
                page = db.session.get(OfferPage, page_id)
                if not page:
                    return

                if email_user_ids:
                    try:
                        from utils.email_manager import EmailManager
                        users = User.query.filter(User.id.in_(email_user_ids)).all()
                        EmailManager.notify_sale_end_date_changed(
                            page, old_ends_at, new_ends_at, users
                        )
                    except Exception as e:
                        from flask import current_app
                        current_app.logger.error(
                            f"Email channel failed for end date change (page={page_id}): {e}"
                        )

                if push_user_ids:
                    try:
                        from utils.push_manager import PushManager
                        PushManager.notify_sale_end_date_changed(
                            page, new_ends_at, push_user_ids
                        )
                    except Exception as e:
                        from flask import current_app
                        current_app.logger.error(
                            f"Push channel failed for end date change (page={page_id}): {e}"
                        )
            except Exception as e:
                from flask import current_app
                current_app.logger.error(
                    f"Dispatcher fatal error for end date change (page={page_id}): {e}"
                )

    thread = threading.Thread(target=_run)
    thread.daemon = True
    thread.start()


# ============================================
# Extra Order (admin-placed) for closed PRE-ORDER pages
# ============================================

@admin_bp.route('/offers/<int:page_id>/extra-order/users')
@login_required
@mod_required
def offers_extra_order_users(page_id):
    """
    Autocomplete: szukaj zarejestrowanych użytkowników po imieniu/nazwisku/emailu.
    Używane przez wizard "Dodaj zamówienie extra".
    """
    from modules.auth.models import User
    from sqlalchemy import or_

    page = OfferPage.query.get_or_404(page_id)
    if page.page_type != 'preorder' or not page.is_fully_closed:
        return jsonify({'error': 'invalid_page'}), 400

    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'users': []})

    like = f"%{q}%"
    users = User.query.filter(
        User.role == 'client',
        User.is_active == True,
        or_(
            User.email.ilike(like),
            User.first_name.ilike(like),
            User.last_name.ilike(like),
        ),
    ).order_by(User.last_name, User.first_name).limit(20).all()

    return jsonify({
        'users': [
            {
                'id': u.id,
                'email': u.email,
                'first_name': u.first_name or '',
                'last_name': u.last_name or '',
                'full_name': u.full_name or u.email,
            }
            for u in users
        ]
    })


@admin_bp.route('/offers/<int:page_id>/extra-order/products')
@login_required
@mod_required
def offers_extra_order_products(page_id):
    """
    Lista produktów dostępnych do dodania do extra-order.
    Tylko sekcje typu 'product' z tej strony PRE-ORDER (limity ignorowane).
    """
    page = OfferPage.query.get_or_404(page_id)
    if page.page_type != 'preorder' or not page.is_fully_closed:
        return jsonify({'error': 'invalid_page'}), 400

    sections = OfferSection.query.filter_by(
        offer_page_id=page.id,
    ).order_by(OfferSection.sort_order).all()

    products = []
    seen_product_ids = set()

    def add_product(prod):
        if not prod or prod.id in seen_product_ids:
            return
        seen_product_ids.add(prod.id)
        price = prod.sale_price if prod.sale_price else prod.price
        sizes_list = [{'id': s.id, 'name': s.name} for s in prod.sizes] if prod.sizes else []
        products.append({
            'product_id': prod.id,
            'name': prod.name,
            'sku': prod.sku,
            'price': float(price) if price else 0.0,
            'sizes': sizes_list,
        })

    for section in sections:
        if section.section_type == 'product' and section.product:
            add_product(section.product)
        elif section.section_type == 'variant_group' and section.variant_group:
            for prod in section.variant_group.products:
                add_product(prod)
        elif section.section_type == 'set':
            # Set sections list multiple OfferSetItem (each can be product or variant group)
            for set_item in section.set_items:
                if set_item.product:
                    add_product(set_item.product)
                if set_item.variant_group:
                    for prod in set_item.variant_group.products:
                        add_product(prod)

    # ===== Bonuses (manual selection by admin) =====
    bonuses = []
    bonus_records = OfferSetBonus.query.join(OfferSection).filter(
        OfferSection.offer_page_id == page.id,
        OfferSetBonus.is_active == True,
        OfferSetBonus.bonus_product_id.isnot(None),
    ).all()

    seen_bonus_keys = set()
    for bonus in bonus_records:
        if not bonus.bonus_product:
            continue
        key = (bonus.id, bonus.bonus_product_id)
        if key in seen_bonus_keys:
            continue
        seen_bonus_keys.add(key)
        prod = bonus.bonus_product
        sizes_list = [{'id': s.id, 'name': s.name} for s in prod.sizes] if prod.sizes else []
        bonuses.append({
            'bonus_id': bonus.id,
            'section_id': bonus.section_id,
            'bonus_product_id': prod.id,
            'name': prod.name,
            'sku': prod.sku,
            'bonus_quantity': bonus.bonus_quantity,
            'sizes': sizes_list,
        })

    return jsonify({'products': products, 'bonuses': bonuses})


@admin_bp.route('/offers/<int:page_id>/extra-order', methods=['POST'])
@login_required
@mod_required
def offers_extra_order_create(page_id):
    """
    Tworzy "extra" zamówienie ręcznie dla zamkniętej strony PRE-ORDER.

    Body JSON:
        user_id (int): ID zarejestrowanego klienta
        items (list): [{product_id, quantity, selected_size?}, ...]
        note (str, optional): notatka admina do zamówienia
    """
    from decimal import Decimal
    from modules.auth.models import User
    from modules.orders.models import Order, OrderItem
    from modules.orders.utils import (
        assign_order_number, get_order_prefix, order_number_placeholder,
    )
    from modules.products.models import Product
    from utils.activity_logger import log_activity

    page = OfferPage.query.get_or_404(page_id)
    if page.page_type != 'preorder' or not page.is_fully_closed:
        return jsonify({'error': 'invalid_page', 'message': 'Strona nie jest zamkniętą stroną PRE-ORDER.'}), 400

    data = request.get_json(silent=True) or {}
    user_id = data.get('user_id')
    items_data = data.get('items') or []
    bonus_data = data.get('bonuses') or []
    note = (data.get('note') or '').strip() or None

    if not user_id:
        return jsonify({'error': 'user_required', 'message': 'Wybierz klienta.'}), 400

    user = User.query.filter_by(id=user_id, role='client', is_active=True).first()
    if not user:
        return jsonify({'error': 'user_not_found', 'message': 'Nie znaleziono klienta.'}), 404

    # Filter valid items
    valid_items = []
    for it in items_data:
        try:
            pid = int(it.get('product_id'))
            qty = int(it.get('quantity', 0))
        except (TypeError, ValueError):
            continue
        if pid and qty > 0:
            valid_items.append({
                'product_id': pid,
                'quantity': qty,
                'selected_size': (it.get('selected_size') or None),
            })

    if not valid_items:
        return jsonify({'error': 'empty_cart', 'message': 'Dodaj co najmniej jeden produkt.'}), 400

    # Check products belong to this offer page (product / variant_group / set sections)
    allowed_product_ids = set()
    page_sections = OfferSection.query.filter_by(offer_page_id=page.id).all()
    for s in page_sections:
        if s.section_type == 'product' and s.product_id:
            allowed_product_ids.add(s.product_id)
        elif s.section_type == 'variant_group' and s.variant_group:
            for p in s.variant_group.products:
                allowed_product_ids.add(p.id)
        elif s.section_type == 'set':
            for si in s.set_items:
                if si.product_id:
                    allowed_product_ids.add(si.product_id)
                if si.variant_group:
                    for p in si.variant_group.products:
                        allowed_product_ids.add(p.id)

    try:
        get_order_prefix('pre_order')  # numer nadajemy po flushu, z ID rekordu
    except Exception as e:
        return jsonify({'error': 'order_number_failed', 'message': str(e)}), 500

    order = Order(
        order_number=order_number_placeholder(),
        order_type='pre_order',
        user_id=user.id,
        status='nowe',
        offer_page_id=page.id,
        offer_page_name=page.name,
        payment_stages=page.payment_stages,
        notes=note,
        total_amount=Decimal('0.00'),
        created_by_admin_id=current_user.id,
    )
    db.session.add(order)
    db.session.flush()
    assign_order_number(order, 'pre_order')

    total_amount = Decimal('0.00')
    total_items_count = 0

    for item in valid_items:
        if item['product_id'] not in allowed_product_ids:
            db.session.rollback()
            return jsonify({
                'error': 'product_not_in_offer',
                'message': f"Produkt #{item['product_id']} nie należy do tej strony sprzedaży.",
            }), 400

        product = db.session.get(Product, item['product_id'])
        if not product:
            db.session.rollback()
            return jsonify({'error': 'product_not_found'}), 404

        if product.sizes and not item['selected_size']:
            db.session.rollback()
            return jsonify({
                'error': 'size_required',
                'message': f'Wybierz rozmiar dla produktu: {product.name}',
            }), 400

        price = product.sale_price if product.sale_price else product.price
        item_total = Decimal(str(price)) * item['quantity']

        order_item = OrderItem(
            order_id=order.id,
            product_id=product.id,
            quantity=item['quantity'],
            price=Decimal(str(price)),
            total=item_total,
            selected_size=item['selected_size'],
        )
        db.session.add(order_item)

        total_amount += item_total
        total_items_count += item['quantity']

    # ===== Manual bonuses added by admin =====
    # Validate that each bonus belongs to this page
    valid_bonus_ids = {
        b.id for b in OfferSetBonus.query.join(OfferSection).filter(
            OfferSection.offer_page_id == page.id,
            OfferSetBonus.is_active == True,
        ).all()
    }

    for bonus_item in bonus_data:
        try:
            bonus_id = int(bonus_item.get('bonus_id'))
            qty = int(bonus_item.get('quantity', 0))
        except (TypeError, ValueError):
            continue
        if qty <= 0 or bonus_id not in valid_bonus_ids:
            continue

        bonus = db.session.get(OfferSetBonus, bonus_id)
        if not bonus or not bonus.bonus_product_id:
            continue

        order_item = OrderItem(
            order_id=order.id,
            product_id=bonus.bonus_product_id,
            quantity=qty,
            price=Decimal('0.00'),
            total=Decimal('0.00'),
            is_bonus=True,
            bonus_source_section_id=bonus.section_id,
            selected_size=(bonus_item.get('selected_size') or None),
        )
        db.session.add(order_item)
        total_items_count += qty

    order.total_amount = total_amount

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to commit extra-order for page {page.id}: {e}")
        return jsonify({'error': 'database_error', 'message': str(e)}), 500

    # Activity log
    try:
        log_activity(
            user=current_user,
            action='admin_extra_order_created',
            entity_type='order',
            entity_id=order.id,
            new_value={
                'order_number': order.order_number,
                'offer_page_id': page.id,
                'on_behalf_of_user_id': user.id,
                'total': float(order.total_amount),
                'items_count': total_items_count,
            },
        )
    except Exception:
        pass

    # Send dedicated email + push to the customer
    try:
        from utils.email_manager import EmailManager
        EmailManager.notify_admin_created_order(order, current_user)
    except Exception as e:
        current_app.logger.error(
            f"Failed to send admin-created order email for {order.order_number}: {e}"
        )

    try:
        from utils.push_manager import PushManager
        PushManager.notify_admin_created_order(order)
    except Exception as e:
        current_app.logger.error(
            f"Failed to send admin-created order push for {order.order_number}: {e}"
        )

    # Notify admins (reuse existing flow)
    try:
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        EmailManager.notify_admin_new_order(order)
        PushManager.notify_admin_new_order(order)
    except Exception:
        pass

    return jsonify({
        'success': True,
        'order_id': order.id,
        'order_number': order.order_number,
        'total_amount': float(order.total_amount),
        'items_count': total_items_count,
    })
