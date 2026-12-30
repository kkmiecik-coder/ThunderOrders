"""
Admin Payment Confirmations Routes
Zarządzanie potwierdzeniami płatności w panelu admina
"""

from flask import render_template, request, jsonify, flash, redirect, url_for
from flask_login import login_required, current_user
from modules.admin import admin_bp
from utils.decorators import role_required
# Lazy import log_activity inside functions to avoid circular import
from extensions import db
from modules.orders.models import PaymentConfirmation, Order
from decimal import Decimal, InvalidOperation

import logging
from utils.timeutil import utcnow
logger = logging.getLogger(__name__)


def _check_sr_auto_oplacone(order):
    """
    After approving a domestic_shipping (E4) payment, check if ALL orders
    in the associated ShippingRequest have approved E4.
    If so, auto-change SR status to 'oplacone'.
    """
    from modules.orders.models import ShippingRequest, ShippingRequestOrder, ShippingRequestStatus

    # Find SR containing this order
    sro = ShippingRequestOrder.query.filter_by(order_id=order.id).first()
    if not sro:
        return

    sr = sro.shipping_request
    if not sr:
        return

    # Paczka zbiorcza: każdy uczestnik rozlicza się osobno, więc status ustawiamy
    # per zlecenie źródłowe, a paczkę podnosimy dopiero, gdy zapłacili wszyscy.
    if sr.is_consolidation:
        _sprawdz_oplacenie_konsolidacji(sr)
        return

    # Zlecenie źródłowe nie ma własnych zamówień — pętla poniżej nie wykonałaby ani
    # jednej iteracji i uznała je za opłacone (all_paid startuje jako True).
    # Obrona w głąb: `sr` wyżej pochodzi z wiersza junction (ShippingRequestOrder),
    # a ten po konsolidacji zawsze wskazuje paczkę zbiorczą, nigdy puste źródło —
    # dzisiejszymi ścieżkami wywołania is_consolidated_source=True tu nie zajdzie.
    # Guard zostaje na wypadek przyszłego wywołującego, który poda `sr` inną drogą.
    if sr.is_consolidated_source:
        return

    # Only transition from 'czeka_na_oplacenie'
    if sr.status != 'czeka_na_oplacenie':
        return

    # Wszystkie zamówienia ROZLICZONE — nie „mają zatwierdzone potwierdzenie".
    # Zamówienie z kosztem 0 zł nie ma jak takiego potwierdzenia dostać
    # (can_upload_stage_4 odmawia uploadu przy zerze, a wiersz powstaje wyłącznie
    # przy uploadzie klienta), więc wymaganie go trzymało całe zlecenie w
    # „czeka na opłacenie" na zawsze. Predykat is_domestic_shipping_settled jest
    # jedyną definicją tego stanu — patrz Order w modules/orders/models.py.
    # Po zamówieniach AKTYWNYCH: anulowane i zwroty nigdy nie dostaną potwierdzenia
    # płatności, a liczone razem z resztą trzymały zlecenie w „czeka na opłacenie"
    # na zawsze (patrz ShippingRequest.active_orders).
    aktywne = sr.active_orders
    # Pusta lista przeszłaby przez `all()` jako komplet — zlecenie bez żywych
    # zamówień nie ma czego wysłać, więc nie awansuje.
    all_paid = bool(aktywne) and all(o.is_domestic_shipping_settled for o in aktywne)

    if all_paid:
        # Verify 'oplacone' status exists and is active
        status_obj = ShippingRequestStatus.query.filter_by(slug='oplacone', is_active=True).first()
        if not status_obj:
            logger.warning("SR status 'oplacone' not found or inactive — skipping auto-transition")
            return

        old_status = sr.status
        sr.status = 'oplacone'
        # sr tutaj jest zawsze zwykłym (nieskonsolidowanym) zleceniem — gałęzie dla
        # paczki zbiorczej i dla zlecenia źródłowego wróciły przez return wyżej, więc
        # propaguj_na_zrodla(sr) byłoby tu trwałym no-opem (is_consolidation=False) —
        # celowo pominięte, żeby kod nie sugerował propagacji, której nie ma.
        db.session.commit()

        logger.info(f"SR {sr.request_number} auto-transitioned to 'oplacone' (all E4 approved)")

        # Send notification about SR status change
        try:
            from utils.email_manager import EmailManager
            from utils.push_manager import PushManager
            EmailManager.notify_shipping_status_change(sr, old_status)
            PushManager.notify_shipping_status_change(sr, status_obj.name)
        except Exception as e:
            logger.error(f"Error sending SR status change notification for {sr.request_number}: {e}")


def _sprawdz_oplacenie_konsolidacji(zbiorcze):
    """Rozlicza paczkę zbiorczą per uczestnik.

    Klient płaci za swoje zamówienia niezależnie, więc jego zlecenie źródłowe
    przechodzi na 'oplacone' od razu po zatwierdzeniu jego E4. Sama paczka czeka
    na komplet — WMS i tak nie wypuści nieopłaconej.
    """
    from modules.orders.models import ShippingRequestStatus
    from modules.orders.consolidation import przelicz_status_zbiorczego

    status_obj = ShippingRequestStatus.query.filter_by(slug='oplacone', is_active=True).first()
    if not status_obj:
        logger.warning("SR status 'oplacone' not found or inactive — skipping auto-transition")
        return

    zmienione = []
    for uczestnik in zbiorcze.consolidation_participants:
        zrodlo = uczestnik['source_request']
        if zrodlo.status != 'czeka_na_oplacenie' or not uczestnik['orders']:
            continue
        # Ten sam predykat co w _check_sr_auto_oplacone — uczestnik z zamówieniem
        # na 0 zł (paczka zbiorcza, w której dołożenie osoby nie zmienia ceny
        # kartonu) inaczej wisiałby na „czeka na opłacenie" bez możliwości zapłaty.
        wszystkie_oplacone = all(
            o.is_domestic_shipping_settled for o in uczestnik['orders']
        )
        if wszystkie_oplacone:
            zrodlo.status = 'oplacone'
            zmienione.append(zrodlo)

    if not zmienione:
        return

    przelicz_status_zbiorczego(zmienione[0])
    db.session.commit()

    for zrodlo in zmienione:
        logger.info(f"SR {zrodlo.request_number} auto-transitioned to 'oplacone' "
                    f"(paczka {zbiorcze.request_number})")
        try:
            from utils.email_manager import EmailManager
            from utils.push_manager import PushManager
            EmailManager.notify_shipping_status_change(zrodlo, 'czeka_na_oplacenie')
            PushManager.notify_shipping_status_change(zrodlo, status_obj.name)
        except Exception as e:
            logger.error(f"Error sending SR status change notification "
                         f"for {zrodlo.request_number}: {e}")


@admin_bp.route('/payment-confirmations')
@login_required
@role_required('admin', 'mod')
def payment_confirmations_list():
    """
    Lista potwierdzeń płatności
    Zakładki:
      - pending (domyślna) — tylko status='pending'
      - processed — status='approved' (jeszcze nie w archiwum) + wszystkie status='rejected'
      - archive — status='approved' AND updated_at < 3 dni temu
    Sortowanie: najstarsze na początku w każdej zakładce
    """
    from datetime import timedelta

    # Zakładka: pending / processed / archive
    tab = request.args.get('tab', 'pending')
    # Backward-compat: stary link ?tab=active traktuj jako pending
    if tab == 'active':
        tab = 'pending'
    if tab not in ('pending', 'processed', 'archive'):
        tab = 'pending'

    # Filtry
    stage_filter = request.args.get('stage', 'all')
    ocr_filter = request.args.get('ocr', 'all')
    # Wyszukiwarka (numer zamówienia / klient: imię, nazwisko, email)
    search_query = request.args.get('search', '').strip()

    # Granica archiwum: 3 dni od teraz
    archive_cutoff = utcnow() - timedelta(days=3)

    # Warunki filtrowania — wspólne dla paginacji grup i pobrania potwierdzeń.
    conditions = []

    # Filtruj po zakładce
    if tab == 'archive':
        conditions += [
            PaymentConfirmation.status == 'approved',
            PaymentConfirmation.updated_at < archive_cutoff,
        ]
    elif tab == 'processed':
        conditions.append(
            db.or_(
                db.and_(
                    PaymentConfirmation.status == 'approved',
                    PaymentConfirmation.updated_at >= archive_cutoff
                ),
                PaymentConfirmation.status == 'rejected'
            )
        )
    else:  # pending
        conditions.append(PaymentConfirmation.status == 'pending')

    # Filtruj po etapie
    if stage_filter != 'all':
        conditions.append(PaymentConfirmation.payment_stage == stage_filter)

    # Filtruj po OCR
    if ocr_filter == 'auto':
        conditions.append(PaymentConfirmation.auto_approved == True)
    elif ocr_filter == 'suggested':
        from modules.auth.models import Settings
        suggest_thresh = Settings.get_value('ocr_suggest_threshold', 60)
        auto_thresh = Settings.get_value('ocr_auto_approve_threshold', 90)
        conditions += [
            PaymentConfirmation.ocr_score >= suggest_thresh,
            PaymentConfirmation.ocr_score < auto_thresh,
            PaymentConfirmation.auto_approved == False,
        ]
    elif ocr_filter == 'manual':
        from modules.auth.models import Settings
        suggest_thresh = Settings.get_value('ocr_suggest_threshold', 60)
        conditions.append(
            db.or_(
                PaymentConfirmation.ocr_score < suggest_thresh,
                PaymentConfirmation.ocr_score.is_(None)
            )
        )

    # Wyszukiwanie po numerze zamówienia lub kliencie (imię, nazwisko, email).
    # Dane klienta są w tabeli users (Order.user); user_id bywa NULL (usunięci
    # użytkownicy), więc join do User musi być LEFT (outerjoin), by nie zgubić
    # potwierdzeń takich zamówień z reszty listy.
    if search_query:
        from modules.auth.models import User
        from sqlalchemy import func
        like = f"%{search_query}%"
        conditions.append(
            db.or_(
                Order.order_number.ilike(like),
                User.email.ilike(like),
                func.concat(
                    func.coalesce(User.first_name, ''),
                    ' ',
                    func.coalesce(User.last_name, '')
                ).ilike(like),
            )
        )

    # Kolumna sortowania (najstarsze na początku) zależna od zakładki
    sort_col = (PaymentConfirmation.uploaded_at if tab == 'pending'
                else PaymentConfirmation.updated_at)

    # --- Paginacja PO GRUPACH (proof_file), nie po pojedynczych potwierdzeniach ---
    # Grupa = jeden upload (wspólny proof_file). NULL proof_file => każdy wiersz
    # to osobna grupa. Grupujemy PRZED paginacją, żeby grupa nigdy nie rozjechała
    # się na granicy strony — inaczej suma w kolumnie „Kwota" byłaby zaniżona.
    from sqlalchemy import select, func
    group_key = func.coalesce(
        PaymentConfirmation.proof_file,
        func.concat('__single__', PaymentConfirmation.id)
    )

    page = request.args.get('page', 1, type=int)
    per_page = 20

    groups_stmt = (
        select(group_key.label('gkey'), func.min(sort_col).label('gsort'))
        .join(Order, PaymentConfirmation.order_id == Order.id)
    )
    if search_query:
        from modules.auth.models import User
        groups_stmt = groups_stmt.outerjoin(User, Order.user_id == User.id)
    groups_stmt = (
        groups_stmt
        .where(*conditions)
        .group_by(group_key)
        .order_by(func.min(sort_col).asc(), func.min(PaymentConfirmation.id).asc())
    )
    # db.paginate na select(...) zwraca skalary pierwszej kolumny (gkey);
    # druga kolumna (gsort) służy tylko do sortowania w SQL.
    pagination = db.paginate(groups_stmt, page=page, per_page=per_page, error_out=False)
    page_keys = list(pagination.items)

    # Pobierz WSZYSTKIE potwierdzenia należące do grup z bieżącej strony,
    # następnie zbuduj grupy zachowując kolejność paginacji.
    groups = []
    if page_keys:
        confs_query = PaymentConfirmation.query.join(Order)
        if search_query:
            from modules.auth.models import User
            confs_query = confs_query.outerjoin(User, Order.user_id == User.id)
        confs = (
            confs_query
            .filter(*conditions)
            .filter(group_key.in_(page_keys))
            .order_by(sort_col.asc(), PaymentConfirmation.id.asc())
            .all()
        )
        group_map = {}
        for conf in confs:
            key = conf.proof_file if conf.proof_file else f'__single__{conf.id}'
            group_map.setdefault(key, []).append(conf)
        groups = [{'items': group_map[k]} for k in page_keys if k in group_map]

    # Liczniki do badge w zakładkach — liczymy grupy (po proof_file), tak jak w widoku.
    # Wiersze z NULL proof_file są liczone pojedynczo (każdy jako osobna grupa).
    from sqlalchemy import func, distinct

    def _count_groups(*filters):
        with_proof = db.session.query(
            func.count(distinct(PaymentConfirmation.proof_file))
        ).filter(*filters, PaymentConfirmation.proof_file.isnot(None)).scalar() or 0
        without_proof = PaymentConfirmation.query.filter(
            *filters, PaymentConfirmation.proof_file.is_(None)
        ).count()
        return with_proof + without_proof

    pending_count = _count_groups(PaymentConfirmation.status == 'pending')
    processed_count = _count_groups(
        db.or_(
            db.and_(
                PaymentConfirmation.status == 'approved',
                PaymentConfirmation.updated_at >= archive_cutoff
            ),
            PaymentConfirmation.status == 'rejected'
        )
    )
    archive_count = _count_groups(
        PaymentConfirmation.status == 'approved',
        PaymentConfirmation.updated_at < archive_cutoff
    )

    # Statystyki etapów
    stage_counts = {
        'product': PaymentConfirmation.query.filter_by(payment_stage='product').count(),
        'korean_shipping': PaymentConfirmation.query.filter_by(payment_stage='korean_shipping').count(),
        'customs_vat': PaymentConfirmation.query.filter_by(payment_stage='customs_vat').count(),
        'domestic_shipping': PaymentConfirmation.query.filter_by(payment_stage='domestic_shipping').count(),
    }

    auto_approved_count = PaymentConfirmation.query.filter_by(auto_approved=True).count()

    return render_template(
        'admin/payment_confirmations/list.html',
        groups=groups,
        pagination=pagination,
        tab=tab,
        stage_filter=stage_filter,
        ocr_filter=ocr_filter,
        search_query=search_query,
        pending_count=pending_count,
        processed_count=processed_count,
        archive_count=archive_count,
        auto_approved_count=auto_approved_count,
        stage_counts=stage_counts,
        page_title='Potwierdzenia płatności'
    )


@admin_bp.route('/payment-confirmations/<int:confirmation_id>/approve', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_approve(confirmation_id):
    """Akceptuj potwierdzenie płatności"""
    from utils.activity_logger import log_activity
    confirmation = PaymentConfirmation.query.get_or_404(confirmation_id)
    order = confirmation.order

    if confirmation.status != 'pending':
        return jsonify({
            'success': False,
            'message': 'To potwierdzenie nie jest w statusie oczekującym.'
        }), 400

    # Zmień status
    confirmation.status = 'approved'
    confirmation.updated_at = utcnow()

    order.przelicz_wplaty()

    db.session.commit()

    # Activity log
    log_activity(
        user=current_user,
        action='payment_confirmation_approved',
        entity_type='order',
        entity_id=order.id,
        old_value={'status': 'pending'},
        new_value={
            'status': 'approved',
            'order_number': order.order_number,
            'amount': float(confirmation.amount),
            'payment_stage': confirmation.payment_stage
        }
    )

    # Wyślij email + push do klienta
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    EmailManager.notify_payment_approved(order, confirmation)
    PushManager.notify_payment_approved(order, confirmation)

    # Auto-transition SR to 'oplacone' if all E4 payments approved
    if confirmation.payment_stage == 'domestic_shipping':
        _check_sr_auto_oplacone(order)

    return jsonify({
        'success': True,
        'message': f'Potwierdzenie płatności dla zamówienia {order.order_number} zostało zaakceptowane.',
        'new_status': 'approved'
    })


@admin_bp.route('/payment-confirmations/bulk-approve', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_bulk_approve():
    """Zatwierdzenie wielu potwierdzeń naraz (konsolidacja tego samego dowodu)"""
    from utils.activity_logger import log_activity

    data = request.get_json()
    confirmation_ids = data.get('confirmation_ids', []) if data else []

    if not confirmation_ids:
        return jsonify({'success': False, 'message': 'Brak potwierdzeń do zatwierdzenia.'}), 400

    confirmations = PaymentConfirmation.query.filter(
        PaymentConfirmation.id.in_(confirmation_ids),
        PaymentConfirmation.status == 'pending'
    ).all()

    if not confirmations:
        return jsonify({'success': False, 'message': 'Nie znaleziono oczekujących potwierdzeń.'}), 400

    approved_orders = []
    for confirmation in confirmations:
        order = confirmation.order
        confirmation.status = 'approved'
        confirmation.updated_at = utcnow()

        order.przelicz_wplaty()

        approved_orders.append(order.order_number)

        log_activity(
            user=current_user,
            action='payment_confirmation_approved',
            entity_type='order',
            entity_id=order.id,
            old_value={'status': 'pending'},
            new_value={
                'status': 'approved',
                'order_number': order.order_number,
                'amount': float(confirmation.amount),
                'payment_stage': confirmation.payment_stage,
                'bulk': True
            }
        )

    db.session.commit()

    # Wyślij emaile - 1 mail per potwierdzenie (OK)
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    for confirmation in confirmations:
        EmailManager.notify_payment_approved(confirmation.order, confirmation)

    # Skonsolidowane push - 1 push per user_id (zapobiega race condition
    # gdy N wątków równolegle próbuje wysłać pusha do tych samych subskrypcji)
    confirmations_by_user = {}
    for confirmation in confirmations:
        order = confirmation.order
        if not order or not order.user_id:
            continue
        confirmations_by_user.setdefault(order.user_id, []).append(confirmation)

    for user_id, user_confirmations in confirmations_by_user.items():
        PushManager.notify_payment_bulk_approved(user_id, user_confirmations)

    # Auto-transition SRs to 'oplacone' if all E4 payments approved
    checked_orders = set()
    for confirmation in confirmations:
        if confirmation.payment_stage == 'domestic_shipping' and confirmation.order_id not in checked_orders:
            checked_orders.add(confirmation.order_id)
            _check_sr_auto_oplacone(confirmation.order)

    return jsonify({
        'success': True,
        'message': f'Zatwierdzono {len(confirmations)} potwierdzeń ({", ".join(approved_orders)}).',
        'new_status': 'approved'
    })


@admin_bp.route('/payment-confirmations/bulk-reject', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_bulk_reject():
    """Odrzucenie wielu potwierdzeń naraz (ten sam dowód dla kilku zamówień)"""
    from utils.activity_logger import log_activity

    data = request.get_json()
    confirmation_ids = data.get('confirmation_ids', []) if data else []
    rejection_reason = data.get('rejection_reason', '').strip() if data else ''

    if not confirmation_ids:
        return jsonify({'success': False, 'message': 'Brak potwierdzeń do odrzucenia.'}), 400

    if not rejection_reason or len(rejection_reason) < 10:
        return jsonify({'success': False, 'message': 'Powód odrzucenia jest wymagany (min. 10 znaków).'}), 400

    confirmations = PaymentConfirmation.query.filter(
        PaymentConfirmation.id.in_(confirmation_ids),
        PaymentConfirmation.status != 'rejected'
    ).all()

    if not confirmations:
        return jsonify({'success': False, 'message': 'Nie znaleziono potwierdzeń do odrzucenia.'}), 400

    rejected_orders = []
    for confirmation in confirmations:
        order = confirmation.order
        old_status = confirmation.status


        confirmation.status = 'rejected'
        confirmation.rejection_reason = rejection_reason
        confirmation.updated_at = utcnow()
        order.przelicz_wplaty()
        rejected_orders.append(order.order_number)

        log_activity(
            user=current_user,
            action='payment_confirmation_rejected',
            entity_type='order',
            entity_id=order.id,
            old_value={'status': old_status},
            new_value={
                'status': 'rejected',
                'order_number': order.order_number,
                'amount': float(confirmation.amount),
                'payment_stage': confirmation.payment_stage,
                'rejection_reason': rejection_reason,
                'bulk': True
            }
        )

    db.session.commit()

    # Emaile - 1 mail per potwierdzenie (OK)
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    for confirmation in confirmations:
        EmailManager.notify_payment_rejected(confirmation.order, confirmation, rejection_reason)

    # Skonsolidowane push - 1 push per user_id
    confirmations_by_user = {}
    for confirmation in confirmations:
        order = confirmation.order
        if not order or not order.user_id:
            continue
        confirmations_by_user.setdefault(order.user_id, []).append(confirmation)

    for user_id, user_confirmations in confirmations_by_user.items():
        PushManager.notify_payment_bulk_rejected(user_id, user_confirmations, rejection_reason)

    return jsonify({
        'success': True,
        'message': f'Odrzucono {len(confirmations)} potwierdzeń ({", ".join(rejected_orders)}).',
        'new_status': 'rejected'
    })


@admin_bp.route('/payment-confirmations/<int:confirmation_id>/reject', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_reject(confirmation_id):
    """Odrzuć potwierdzenie płatności"""
    from utils.activity_logger import log_activity
    confirmation = PaymentConfirmation.query.get_or_404(confirmation_id)
    order = confirmation.order

    data = request.get_json()
    rejection_reason = data.get('rejection_reason', '').strip() if data else ''

    if not rejection_reason or len(rejection_reason) < 10:
        return jsonify({
            'success': False,
            'message': 'Powód odrzucenia jest wymagany (min. 10 znaków).'
        }), 400

    if confirmation.status == 'rejected':
        return jsonify({
            'success': False,
            'message': 'To potwierdzenie jest już odrzucone.'
        }), 400

    old_status = confirmation.status


    # Zmień status
    confirmation.status = 'rejected'
    confirmation.rejection_reason = rejection_reason
    confirmation.updated_at = utcnow()
    order.przelicz_wplaty()

    db.session.commit()

    # Activity log
    log_activity(
        user=current_user,
        action='payment_confirmation_rejected',
        entity_type='order',
        entity_id=order.id,
        old_value={'status': old_status},
        new_value={
            'status': 'rejected',
            'order_number': order.order_number,
            'amount': float(confirmation.amount),
            'payment_stage': confirmation.payment_stage,
            'rejection_reason': rejection_reason
        }
    )

    # Wyślij email + push do klienta
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager
    EmailManager.notify_payment_rejected(order, confirmation, rejection_reason)
    PushManager.notify_payment_rejected(order, confirmation, rejection_reason)

    return jsonify({
        'success': True,
        'message': f'Potwierdzenie płatności dla zamówienia {order.order_number} zostało odrzucone.',
        'new_status': 'rejected',
        'old_status': old_status
    })


# Etapy płatności — te same slugi, których używa PaymentConfirmation.payment_stage.
ETAPY_PLATNOSCI = ('product', 'korean_shipping', 'customs_vat', 'domestic_shipping')


@admin_bp.route('/payment-confirmations/register/<int:order_id>', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_register(order_id):
    """Rejestruje wpłatę przyjętą poza systemem (gotówka, przelew na konto).

    Do tej pory admin nie miał ŻADNEJ ścieżki, którą oznaczyłby etap jako
    opłacony: PaymentConfirmation powstawał wyłącznie przy uploadzie klienta.
    Zostawały dwa obejścia i żadne nie było
    funkcją — odrzucić zatwierdzone potwierdzenie i prosić klienta o ponowne
    wgranie, albo spakować zlecenie mimo braku zapłaty.

    Tworzymy zwykły wiersz potwierdzenia (bez `proof_file` — wpłata offline nie
    ma załącznika), dzięki czemu bramki `all(is_..._settled)` działają dalej bez
    wyjątków w regule, a w historii zostaje ślad kto i kiedy zaksięgował.
    """
    from utils.activity_logger import log_activity

    order = Order.query.get_or_404(order_id)
    data = request.get_json() or {}

    stage = (data.get('payment_stage') or '').strip()
    if stage not in ETAPY_PLATNOSCI:
        return jsonify({
            'success': False,
            'message': f'Nieznany etap płatności: „{stage}".'
        }), 400

    try:
        amount = Decimal(str(data.get('amount'))).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError, TypeError):
        return jsonify({
            'success': False,
            'message': 'Kwota wpłaty musi być liczbą.'
        }), 400

    if amount <= 0:
        return jsonify({
            'success': False,
            'message': 'Kwota wpłaty musi być większa od zera.'
        }), 400

    note = (data.get('note') or '').strip() or None
    now = utcnow()

    existing = PaymentConfirmation.query.filter_by(
        order_id=order.id, payment_stage=stage
    ).order_by(PaymentConfirmation.id.desc()).first()

    # Zatwierdzona płatność klienta jest nietykalna — jej nadpisanie skasowałoby
    # dowód wpłaty i podwoiło paid_amount. Korekta idzie ścieżką odrzucenia.
    #
    # Wyjątek: DOPŁATA. Gdy koszt wzrósł po zaksięgowaniu
    # wpłaty, etap ma zatwierdzone potwierdzenie, a mimo to nie jest rozliczony —
    # blokada po samym statusie zamykała wtedy jedyną drogę domknięcia zlecenia
    # (klient też nie mógł dopłacić). Powstaje NOWY wiersz na różnicę, stary
    # dowód zostaje nietknięty.
    if existing and existing.is_approved:
        pozostalo = {
            'product': order.stage_1_remaining,
            'korean_shipping': order.stage_2_remaining,
            'customs_vat': order.stage_3_remaining,
            'domestic_shipping': order.stage_4_remaining,
        }.get(stage, 0)
        if pozostalo <= 0:
            return jsonify({
                'success': False,
                'message': (f'Etap „{stage}" jest już opłacony. Aby skorygować, '
                            f'najpierw odrzuć istniejące potwierdzenie.')
            }), 409
        existing = None

    if existing:
        # Jedno gniazdo na etap — klient wgrał dowód, ale zapłacił inaczej.
        existing.amount = amount
        existing.status = 'approved'
        existing.rejection_reason = None
        existing.updated_at = now
        confirmation = existing
        akcja = 'payment_confirmation_registered_over_pending'
    else:
        confirmation = PaymentConfirmation(
            order_id=order.id,
            payment_stage=stage,
            amount=amount,
            status='approved',
            proof_file=None,
            uploaded_at=None,
        )
        db.session.add(confirmation)
        akcja = 'payment_confirmation_registered_offline'

    order.przelicz_wplaty()

    db.session.commit()

    log_activity(
        user=current_user,
        action=akcja,
        entity_type='order',
        entity_id=order.id,
        new_value={
            'order_number': order.order_number,
            'payment_stage': stage,
            'amount': float(amount),
            'note': note,
        },
    )

    # Ta sama kaskada co po zatwierdzeniu potwierdzenia klienta — bez niej
    # zlecenie zostałoby na „czeka na opłacenie" mimo zaksięgowanej wpłaty.
    if stage == 'domestic_shipping':
        _check_sr_auto_oplacone(order)

    return jsonify({
        'success': True,
        'message': f'Zaksięgowano {amount} zł dla zamówienia {order.order_number}.',
        'confirmation_id': confirmation.id,
        'paid_amount': float(order.paid_amount),
    })


@admin_bp.route('/payment-confirmations/refund/<int:order_id>', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_refund(order_id):
    """Zamyka nadpłatę etapu: pieniądze oddane klientowi albo zaliczone na coś innego.

    Zapisujemy ją jako zatwierdzony wiersz z kwotą UJEMNĄ, więc suma wpłat etapu
    schodzi do należności, a dowód klienta zostaje nietknięty. Kwotę liczy serwer.
    Pomyłkę cofa odrzucenie tego wiersza na liście potwierdzeń.
    """
    from utils.activity_logger import log_activity

    # Blokada wiersza: drugie kliknięcie czeka i widzi już rozliczoną nadpłatę.
    order = (Order.query.filter(Order.id == order_id)
             .with_for_update().populate_existing().first_or_404())
    stage = ((request.get_json(silent=True) or {}).get('payment_stage') or '').strip()
    if stage not in ETAPY_PLATNOSCI:
        return jsonify({'success': False, 'message': 'Nieznany etap płatności.'}), 400

    nadplata = next((n for n in order.nadplaty if n['stage'] == stage), None)
    if nadplata is None:
        return jsonify({'success': False, 'message': 'Ten etap nie ma już nadpłaty.'}), 409

    db.session.add(PaymentConfirmation(
        order_id=order.id, payment_stage=stage, amount=-nadplata['amount'],
        status='approved', proof_file=None, uploaded_at=None))
    order.przelicz_wplaty()
    db.session.commit()

    log_activity(
        user=current_user,
        action='payment_overpayment_settled',
        entity_type='order',
        entity_id=order.id,
        new_value={'order_number': order.order_number, 'payment_stage': stage,
                   'amount': float(nadplata['amount'])},
    )
    return jsonify({
        'success': True,
        'message': f'Rozliczono nadpłatę {nadplata["amount"]} zł ({nadplata["label"]}).',
        'paid_amount': float(order.paid_amount),
    })


@admin_bp.route('/payment-confirmations/register-request/<int:sr_id>', methods=['POST'])
@login_required
@role_required('admin')
def payment_confirmation_register_request(sr_id):
    """Księguje wpłatę offline za wysyłkę CAŁEGO zlecenia.

    Klient płaci jedną kwotę za przesyłkę, nie osobno za każde zamówienie
    w kartonie — a modal konsolidacji operuje właśnie na zleceniach uczestników.
    Wariant per zamówienie (`payment_confirmation_register`) zostaje dla korekt
    pojedynczych pozycji z karty zamówienia.

    Pomijamy zamówienia bez należności (0 zł jest już rozliczone — patrz
    `Order.is_domestic_shipping_settled`) oraz te z zatwierdzoną płatnością
    klienta, żeby nie dublować salda ani nie kasować jego dowodu wpłaty.
    """
    from utils.activity_logger import log_activity
    from modules.orders.models import ShippingRequest

    sr = ShippingRequest.query.get_or_404(sr_id)
    data = request.get_json() or {}
    note = (data.get('note') or '').strip() or None
    now = utcnow()

    # Zamówienia uczestnika, nie surowe request_orders: dla zlecenia źródłowego
    # wiersze junction wiszą przy paczce zbiorczej.
    zamowienia = sr.display_orders

    zaksiegowane = []
    for order in zamowienia:
        # Kwota POZOSTAŁA, nie pełna należność: gdy klient zapłacił część,
        # księgujemy różnicę. `stage_4_remaining` daje 0 dla pozycji rozliczonych
        # (także tych z kosztem 0 zł), więc jeden warunek zastępuje dwa.
        kwota = order.stage_4_remaining
        if kwota <= 0:
            continue

        existing = PaymentConfirmation.query.filter_by(
            order_id=order.id, payment_stage='domestic_shipping'
        ).order_by(PaymentConfirmation.id.desc()).first()
        # Zatwierdzone potwierdzenie zostaje nietknięte — dopłata to NOWY wiersz,
        # inaczej skasowalibyśmy dowód klienta i zawyżyli paid_amount.
        if existing and existing.is_approved:
            existing = None

        kwota = kwota.quantize(Decimal('0.01'))
        if existing:
            existing.amount = kwota
            existing.status = 'approved'
            existing.rejection_reason = None
            existing.updated_at = now
        else:
            db.session.add(PaymentConfirmation(
                order_id=order.id,
                payment_stage='domestic_shipping',
                amount=kwota,
                status='approved',
                proof_file=None,
                uploaded_at=None,
            ))

        order.przelicz_wplaty()
        zaksiegowane.append((order, kwota))

    if not zaksiegowane:
        return jsonify({
            'success': False,
            'message': (f'Zlecenie {sr.request_number} nie ma nic do zaksięgowania — '
                        f'wszystkie pozycje są rozliczone albo mają zerowy koszt.')
        }), 400

    db.session.commit()

    suma = sum(kwota for _o, kwota in zaksiegowane)
    log_activity(
        user=current_user,
        action='payment_confirmation_registered_offline_request',
        entity_type='shipping_request',
        entity_id=sr.id,
        new_value={
            'request_number': sr.request_number,
            'amount': float(suma),
            'orders': [o.order_number for o, _k in zaksiegowane],
            'note': note,
        },
    )

    # Kaskada z DOWOLNEGO zaksięgowanego zamówienia — _check_sr_auto_oplacone
    # sam odnajduje zlecenie i rozgałęzia na paczkę zbiorczą.
    _check_sr_auto_oplacone(zaksiegowane[0][0])

    return jsonify({
        'success': True,
        'message': (f'Zaksięgowano {suma} zł za wysyłkę zlecenia '
                    f'{sr.request_number} ({len(zaksiegowane)} zam.).'),
        'amount': float(suma),
        'orders_count': len(zaksiegowane),
    })
