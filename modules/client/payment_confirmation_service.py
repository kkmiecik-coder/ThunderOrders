"""Wspólny serwis potwierdzeń płatności — web (bulk upload, lista) + mobilne API (E6)."""

from decimal import Decimal

from extensions import db
from modules.orders.models import Order, PaymentConfirmation
from utils.activity_logger import log_activity
from utils.timeutil import utcnow

VALID_STAGES = {'product', 'korean_shipping', 'customs_vat', 'domestic_shipping'}
_CAN_UPLOAD = {
    'product': 'can_upload_product_payment',
    'korean_shipping': 'can_upload_stage_2',
    'customs_vat': 'can_upload_stage_3',
    'domestic_shipping': 'can_upload_stage_4',
}
_STAGE_NAMES_PL = {
    'product': 'Płatność za produkt', 'korean_shipping': 'Wysyłka z Korei',
    'customs_vat': 'Cło i VAT', 'domestic_shipping': 'Wysyłka krajowa',
}


def order_stage_keys(order):
    """Zbiór etapów STRUKTURALNIE obecnych dla zamówienia (kanon: web + E5 + walidacja bulku).

    customs_vat: obecność rozstrzyga Order.has_customs_vat_stage — patrz tam po
    znaczenie NULL / 0 / > 0. Etap nieobecny oznacza: brak wiersza u klienta,
    brak możliwości opłacenia, brak powiadomień, brak wpływu na 'w pełni opłacone'.
    """
    keys = {'product', 'domestic_shipping'}
    if order.payment_stages == 4:
        keys.add('korean_shipping')
    if order.has_customs_vat_stage:
        keys.add('customs_vat')
    return keys


def stage_amount(order, stage):
    """Autorytatywna kwota etapu (przeniesione 1:1 z webowej pętli, l. 351-358).

    Zwraca kwotę POZOSTAŁĄ do zapłaty, nie pełną należność: gdy koszt
    wzrósł po zaksięgowaniu wpłaty (korekta, kolejna partia z Korei), klient dopłaca
    różnicę, a nie całość drugi raz (inaczej `paid_amount` urósłby o zawyżoną kwotę).
    """
    return {
        'product': order.stage_1_remaining,
        'korean_shipping': order.stage_2_remaining,
        'customs_vat': order.stage_3_remaining,
        'domestic_shipping': order.stage_4_remaining,
    }[stage]


def validate_bulk_upload(user_id, order_stages):
    """Walidacja bulku ALL-OR-NOTHING (parytet web l. 273-308) + klasyfikacja błędów dla mobile.

    order_stages: [{'order_id': int, 'stages': [str]}] (stages już przefiltrowane do VALID_STAGES).
    Zwraca (True, None) lub (False, {'code', ...details}):
      orders_not_found        — brakujące/cudze id (missing_order_ids)
      stage_not_applicable    — etap strukturalnie nieobecny (failures[])
      stage_not_uploadable    — can_upload False mimo obecności (failures[])
    Web skleja oba ostatnie w jeden komunikat (parytet zachowany w trasie webowej).
    """
    all_ids = [e['order_id'] for e in order_stages]
    orders = Order.query.filter(Order.id.in_(all_ids), Order.user_id == user_id).all()
    orders_by_id = {o.id: o for o in orders}
    missing = sorted(set(all_ids) - set(orders_by_id))
    if missing:
        return False, {'code': 'orders_not_found', 'missing_order_ids': missing}

    not_applicable, not_uploadable = [], []
    for entry in order_stages:
        order = orders_by_id[entry['order_id']]
        present = order_stage_keys(order)
        for stage in entry['stages']:
            fail = {'order_id': order.id, 'order_number': order.order_number,
                    'payment_stage': stage}
            if stage not in present:
                not_applicable.append(fail)
            elif not getattr(order, _CAN_UPLOAD[stage]):
                not_uploadable.append(fail)
    if not_applicable:
        return False, {'code': 'stage_not_applicable', 'failures': not_applicable}
    if not_uploadable:
        return False, {'code': 'stage_not_uploadable', 'failures': not_uploadable}
    return True, None


def record_bulk_payment_proofs(user, order_stages, saved_filename, payment_method_id):
    """Pętla record + commit + OCR + notify (przeniesione 1:1 z webowej trasy l. 341-481).

    Zakłada wcześniejszą walidację (validate_bulk_upload); approved → defensywny skip (P2).
    Jeden saved_filename współdzielony przez wszystkie wiersze. Zwraca listę utworzonych/
    nadpisanych wpisów: [{'confirmation': pc, 'order': order, 'stage': str, 'action': str}].
    """
    now = utcnow()
    all_ids = [e['order_id'] for e in order_stages]
    orders_by_id = {o.id: o for o in Order.query.filter(
        Order.id.in_(all_ids), Order.user_id == user.id).all()}
    entries = []
    for entry in order_stages:
        order = orders_by_id.get(entry['order_id'])
        if not order:
            continue
        for stage in entry['stages']:
            amount = stage_amount(order, stage)
            existing = PaymentConfirmation.query.filter_by(
                order_id=order.id, payment_stage=stage
            ).order_by(PaymentConfirmation.id.desc()).first()
            if existing and existing.is_approved:
                # Etap dopuszcza DOPŁATĘ: należność potrafi wzrosnąć po
                # zaksięgowaniu wpłaty (dołożona rzecz, korekta wyceny, kolejna partia z Korei),
                # a klient nie ma wtedy jak dopłacić, jeśli traktujemy etap jako
                # zamknięty. Powstaje NOWY wiersz na różnicę — nadpisanie
                # zatwierdzonego skasowałoby dowód i zawyżyło paid_amount.
                if amount <= 0:
                    continue
                existing = None
            if existing:
                existing.proof_file = saved_filename
                existing.proof_hidden_for_client = False   # własny dowód — widoczny
                existing.uploaded_at = now
                existing.status = 'pending'
                existing.rejection_reason = None
                existing.amount = amount
                existing.payment_method_id = payment_method_id
                pc, action = existing, 'payment_confirmation_reuploaded'
            else:
                pc = PaymentConfirmation(order_id=order.id, payment_stage=stage, amount=amount,
                                         proof_file=saved_filename, uploaded_at=now,
                                         status='pending', payment_method_id=payment_method_id)
                db.session.add(pc)
                action = 'payment_confirmation_uploaded'
            log_activity(user=user, action=action, entity_type='order', entity_id=order.id,
                         new_value={'order_number': order.order_number, 'payment_stage': stage,
                                    'filename': saved_filename, 'amount': float(amount)})
            entries.append({'confirmation': pc, 'order': order, 'stage': stage, 'action': action})
    db.session.commit()
    _submit_ocr(user, entries, saved_filename, payment_method_id)
    _notify_admins(entries)
    return entries


def _submit_ocr(user, entries, saved_filename, payment_method_id):
    """JEDEN task OCR dla całego bulku (parytet l. 421-461; tylko gdy ocr_enabled)."""
    from flask import current_app
    try:
        from modules.auth.models import Settings
        if not Settings.get_value('ocr_enabled', False):
            return
        total = sum((Decimal(str(e['confirmation'].amount)) for e in entries), Decimal('0.00'))
        from extensions import executor
        from utils.ocr_background import process_ocr_verification
        executor.submit(process_ocr_verification, {
            'saved_filename': saved_filename, 'payment_method_id': payment_method_id,
            'user_id': user.id,
            'order_numbers': sorted({e['order'].order_number for e in entries}),
            'total_expected': float(total)})
    except Exception as e:
        current_app.logger.error(f'Error submitting OCR background task: {e}')


def _notify_admins(entries):
    """Notify BATCHOWANE PER ORDER (parytet l. 463-481): 1 email + 1 push per zamówienie."""
    from flask import current_app
    by_order = {}
    for e in entries:
        by_order.setdefault(e['order'].id, {'order': e['order'], 'stages': []})
        by_order[e['order'].id]['stages'].append(e['stage'])
    for group in by_order.values():
        stage_names = ', '.join(_STAGE_NAMES_PL.get(s, s) for s in group['stages'])
        try:
            from utils.email_manager import EmailManager
            from utils.push_manager import PushManager
            EmailManager.notify_admin_payment_uploaded(group['order'], stage_names)
            PushManager.notify_admin_payment_uploaded(group['order'], stage_names)
        except Exception as e:
            current_app.logger.error(f'Błąd powiadomienia admina o płatności: {e}')


def get_confirmation_orders(user_id):
    """Kwalifikacja zamówień do widoku potwierdzeń (przeniesione 1:1 z webowej trasy l. 84-153).

    Zwraca {'payable': [...], 'recent_paid': [...], 'archived': [...]} — kolejność created_at desc.
    archive = wszystkie etapy approved I ostatnie zatwierdzenie starsze niż 3 dni;
    recent_paid = wszystkie approved, ale świeższe (zostaje w zakładce aktywnej).
    Exclusive widoczne dopiero po zamknięciu strony (is_fully_closed).
    """
    from datetime import timedelta
    from sqlalchemy import func

    archive_cutoff = utcnow() - timedelta(days=3)

    # Dozwolone statusy (te same co w Order.can_upload_product_payment)
    allowed_statuses = [
        'oczekujace',
        'dostarczone_proxy',
        'w_drodze_polska',
        'urzad_celny',
        'dostarczone_gom',
        'spakowane',
    ]

    all_orders = Order.query.filter(
        Order.user_id == user_id,
        db.or_(
            Order.offer_page_id.isnot(None),          # offer orders (exclusive, pre-order)
            Order.order_type == 'on_hand',
        ),
        db.or_(
            Order.status.in_(allowed_statuses),
            db.and_(Order.order_type.in_(['pre_order', 'on_hand']), Order.status == 'nowe'),
        )
    ).order_by(Order.created_at.desc()).all()

    # Exclusive: pokaż tylko gdy strona zamknięta (is_fully_closed)
    all_orders = [
        order for order in all_orders
        if order.order_type != 'exclusive'
        or not order.offer_page
        or order.offer_page.is_fully_closed
    ]

    # Sumy wpłat jednym zapytaniem — strona pyta o nie po kilka razy na zamówienie.
    wplaty = {}
    for order_id, stage, suma in db.session.query(
            PaymentConfirmation.order_id, PaymentConfirmation.payment_stage,
            func.sum(PaymentConfirmation.amount)).filter(
            PaymentConfirmation.order_id.in_([o.id for o in all_orders]),
            PaymentConfirmation.status == 'approved').group_by(
            PaymentConfirmation.order_id, PaymentConfirmation.payment_stage):
        wplaty.setdefault(order_id, {})[stage] = Decimal(str(suma))
    for order in all_orders:
        order._cached_stage_paid = wplaty.get(order.id, {})

    payable, recent_paid, archived = [], [], []
    for order in all_orders:
        keys = order_stage_keys(order)                # jedno źródło prawdy o obecności etapów
        statuses = [order.product_payment_status]
        if 'korean_shipping' in keys:
            statuses.append(order.stage_2_status or 'none')
        if 'customs_vat' in keys:
            statuses.append(order.stage_3_status)
        statuses.append(order.stage_4_status)

        if all(s == 'approved' for s in statuses):
            last_approval = db.session.query(
                func.max(PaymentConfirmation.updated_at)
            ).filter(
                PaymentConfirmation.order_id == order.id,
                PaymentConfirmation.status == 'approved',
            ).scalar()
            if last_approval and last_approval < archive_cutoff:
                archived.append(order)
            else:
                recent_paid.append(order)
        else:
            payable.append(order)

    return {'payable': payable, 'recent_paid': recent_paid, 'archived': archived}
