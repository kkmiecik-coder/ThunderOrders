"""Wspólny serwis wysyłki — web (trasy shipping.py) + mobilne API (E7).

Logika przeniesiona 1:1 z modules/client/shipping.py (adresy + zlecenia). Serwis NIE importuje
nic z modules.api_mobile (brak cyklu). Funkcje zwracają (ok, err[, value]) — kanał serializuje.
"""

import json

from extensions import db
from modules.auth.models import ShippingAddress, Settings
from modules.orders.models import Order, ShippingRequest, ShippingRequestOrder
from modules.client.cart_service import get_initial_shipping_status
from utils.activity_logger import log_activity

_HOME_REQUIRED = ['shipping_name', 'shipping_address', 'shipping_postal_code', 'shipping_city']
_PICKUP_REQUIRED = ['pickup_courier', 'pickup_point_id', 'pickup_address',
                    'pickup_postal_code', 'pickup_city']

_SNAPSHOT_FIELDS = ('shipping_name', 'shipping_address', 'shipping_postal_code', 'shipping_city',
                    'shipping_voivodeship', 'shipping_country', 'pickup_courier', 'pickup_point_id',
                    'pickup_address', 'pickup_postal_code', 'pickup_city')


# Od 07.12.2026 wysyłamy tylko do Paczkomatów InPost (patrz ShippingAddress.is_delivery_enabled).
DELIVERY_DISABLED_MESSAGE = ('Wysyłamy tylko do Paczkomatów InPost. '
                             'Dodaj adres Paczkomatu i wybierz go do wysyłki.')


def validate_address_payload(data):
    """(True, None) lub (False, {'code': ...}). Parytet web l. 52-101."""
    atype = (data or {}).get('address_type')
    if atype not in ('home', 'pickup_point'):
        return False, {'code': 'invalid_address_type'}
    if not ShippingAddress.delivery_enabled_for(atype, data.get('pickup_courier')):
        return False, {'code': 'delivery_disabled'}
    required = _HOME_REQUIRED if atype == 'home' else _PICKUP_REQUIRED
    for field in required:
        if not data.get(field):
            return False, {'code': 'missing_field', 'field': field}
    return True, None


def list_active_addresses(user_id):
    """Aktywne adresy usera, default first, potem najnowsze (parytet web l. 30-33)."""
    return ShippingAddress.query.filter_by(user_id=user_id, is_active=True).order_by(
        ShippingAddress.is_default.desc(), ShippingAddress.created_at.desc()).all()


def _clear_default(user_id):
    ShippingAddress.query.filter_by(user_id=user_id, is_default=True).update(
        {'is_default': False})
    db.session.flush()


def create_address(user, data):
    """(True, None, address). Zakłada walidację (validate_address_payload). Parytet web l. 44-117."""
    is_default = bool(data.get('is_default', False))
    if is_default:
        _clear_default(user.id)
    addr = ShippingAddress(user_id=user.id, address_type=data['address_type'],
                           is_default=is_default, name=data.get('name'))
    if data['address_type'] == 'pickup_point':
        for f in _PICKUP_REQUIRED:
            setattr(addr, f, data.get(f))
    else:
        for f in _HOME_REQUIRED:
            setattr(addr, f, data.get(f))
        addr.shipping_voivodeship = data.get('shipping_voivodeship')
        addr.shipping_country = data.get('shipping_country', 'Polska')
    db.session.add(addr)
    db.session.commit()
    try:                                                       # achievement hook (parytet l. 106-111)
        from modules.achievements.services import AchievementService
        AchievementService().check_event(user, 'address_added')
    except Exception:
        pass
    return True, None, addr


def set_default_address(user_id, address_id):
    """(ok, err, address). Cudzy/nieaktywny → not_found (maskowanie). Parytet web l. 131-145."""
    addr = ShippingAddress.query.filter_by(id=address_id, user_id=user_id, is_active=True).first()
    if not addr:
        return False, {'code': 'not_found'}, None
    _clear_default(user_id)
    addr.is_default = True
    db.session.commit()
    return True, None, addr


def soft_delete_address(user_id, address_id):
    """(ok, err). is_active=False; cudzy/nieaktywny → not_found. Parytet web l. 161-169."""
    addr = ShippingAddress.query.filter_by(id=address_id, user_id=user_id, is_active=True).first()
    if not addr:
        return False, {'code': 'not_found'}
    addr.is_active = False
    db.session.commit()
    return True, None


# ============================================================================
# ZLECENIA WYSYŁKI (ekstrakcja z shipping.py — parytet)
# ============================================================================

def allowed_request_statuses():
    """Verbatim z web l. 262-270 (NIE Settings.get_value — typ settingu niepewny)."""
    setting = Settings.query.filter_by(key='shipping_request_allowed_statuses').first()
    if setting and setting.value:
        try:
            return json.loads(setting.value)
        except (json.JSONDecodeError, TypeError):
            return ['dostarczone_gom']
    return ['dostarczone_gom']


def _orders_in_request_ids(order_ids):
    rows = ShippingRequestOrder.query.filter(ShippingRequestOrder.order_id.in_(order_ids)).all()
    return {r.order_id for r in rows}


def unclaimed_orders_query():
    """Zamówienia gotowe do wysyłki, których klient nie wrzucił do żadnego zlecenia.

    Zwraca Query, nie listę — panel admina dokłada własne `options()` i sortowanie,
    a strefa klienta zawęża do jednego użytkownika. Jedno źródło warunku: gdyby admin
    miał własną kopię, zmiana `shipping_request_allowed_statuses` przestawiłaby tylko
    jeden z widoków i lista zaczęłaby kłamać.
    """
    in_req = db.session.query(ShippingRequestOrder.order_id).filter(
        ShippingRequestOrder.order_id == Order.id).exists()
    return Order.query.filter(Order.status.in_(allowed_request_statuses()), ~in_req)


def get_available_orders(user_id):
    """Zamówienia usera w dozwolonym statusie i bez aktywnego zlecenia (parytet web l. 277-288)."""
    return unclaimed_orders_query().filter(Order.user_id == user_id).order_by(
        Order.created_at.desc()).all()


def _delivery_method_for(address):
    """Parytet web l. 425-437."""
    if address.address_type == 'home':
        return 'kurier'
    if address.address_type == 'pickup_point' and address.pickup_courier:
        c = address.pickup_courier.lower()
        if 'inpost' in c or 'paczkomat' in c:
            return 'paczkomat'
        if 'orlen' in c:
            return 'orlen_paczka'
        if 'dpd' in c:
            return 'dpd_pickup'
    return None


def validate_and_create_request(user, order_ids, address_id,
                                 client_package_preference=None, client_notes=None):
    """(ok, err, request). All-or-nothing; dedupe (D5). Parytet web l. 330-479 z rozbiciem kodów.

    Status początkowy: reużywa get_initial_shipping_status() z cart_service (E2) — funkcja jest
    verbatim równoważna webowemu fallbackowi (Settings -> is_initial -> sort_order -> 'nowe').
    NIE duplikujemy jej (plan zakładał lokalny _resolve_initial_status_slug; reuse > kopia).
    """
    if not order_ids:
        return False, {'code': 'no_orders'}, None
    if not address_id:
        return False, {'code': 'no_address'}, None
    order_ids = list(dict.fromkeys(order_ids))                 # dedupe (D5)
    allowed = allowed_request_statuses()
    owned = {o.id: o for o in Order.query.filter(
        Order.id.in_(order_ids), Order.user_id == user.id).all()}
    missing = sorted(set(order_ids) - set(owned))
    if missing:
        return False, {'code': 'orders_not_found', 'missing_order_ids': missing}, None
    in_req = _orders_in_request_ids(order_ids)
    unavailable = sorted(oid for oid in order_ids
                         if owned[oid].status not in allowed or oid in in_req)
    if unavailable:
        return False, {'code': 'orders_not_available', 'unavailable_order_ids': unavailable}, None
    # Gate Cło/VAT (task 869e674fd) — dwa różne powody odmowy:
    # 'not_set'  = admin nie ustalił jeszcze cła (klient nie ma czego opłacić),
    # 'unpaid'   = cło naliczone, ale niezatwierdzone (E3 != approved).
    not_set = sorted(oid for oid in order_ids if owned[oid].is_customs_vat_not_set)
    if not_set:
        return False, {'code': 'customs_vat_not_set',
                       'customs_vat_not_set_order_ids': not_set}, None
    unpaid_tax = sorted(oid for oid in order_ids if not owned[oid].is_customs_vat_settled)
    if unpaid_tax:
        return False, {'code': 'customs_vat_unpaid', 'customs_vat_unpaid_order_ids': unpaid_tax}, None
    address = ShippingAddress.query.filter_by(
        id=address_id, user_id=user.id, is_active=True).first()
    if not address:
        return False, {'code': 'address_not_found'}, None
    if not address.is_delivery_enabled:
        return False, {'code': 'delivery_disabled'}, None

    req = ShippingRequest(request_number=ShippingRequest.generate_request_number(),
                          user_id=user.id, status=get_initial_shipping_status(),
                          address_type=address.address_type)
    for f in _SNAPSHOT_FIELDS:
        setattr(req, f, getattr(address, f))
    pref = (client_package_preference or '').strip().lower() or None
    if pref not in ('karton', 'koperta'):
        pref = None
    req.client_package_preference = pref
    notes = (client_notes or '').strip() or None
    if notes and len(notes) > 2000:
        notes = notes[:2000]
    req.client_notes = notes
    db.session.add(req)
    db.session.flush()
    dm = _delivery_method_for(address)
    orders = [owned[oid] for oid in order_ids]
    for order in orders:
        db.session.add(ShippingRequestOrder(shipping_request_id=req.id, order_id=order.id))
        if dm and not order.delivery_method:
            order.delivery_method = dm
    db.session.commit()
    for order in orders:                                       # log per order (parytet l. 453-464)
        log_activity(user=user, action='shipping_requested', entity_type='order',
                     entity_id=order.id,
                     new_value={'request_number': req.request_number,
                                'order_number': order.order_number,
                                'address_type': address.address_type})
    try:                                                       # notify (parytet l. 466-473)
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        EmailManager.notify_shipping_request_created(req, user)
        PushManager.notify_admin_shipping_request(req)
    except Exception as e:
        from flask import current_app
        current_app.logger.error(f'Shipping request notify failed: {e}')
    return True, None, req


def list_client_requests(user_id):
    """Zlecenia wysyłki widoczne dla klienta.

    Paczki zbiorcze są bytem magazynu: mają user_id klienta wiodącego, więc bez
    tego filtra zobaczyłby w panelu zamówienia obcych osób. Każdy uczestnik widzi
    swoje zlecenie źródłowe — ono zostaje.
    """
    return (
        ShippingRequest.query
        .filter_by(user_id=user_id)
        .filter(~ShippingRequest.consolidated_sources.any())
        .order_by(ShippingRequest.created_at.desc())
        .all()
    )


def cancel_request(user_id, request_id):
    """(ok, err). Cudzy/brak → not_found; nie can_cancel → cannot_cancel. Parytet web l. 493-515.

    Uwaga: sprawdzenie konsolidacji MUSI iść przed can_cancel — model.can_cancel już
    zwraca False dla zleceń w paczce zbiorczej, więc gdyby to był drugi warunek,
    zawsze przegrywałby z generycznym 'cannot_cancel' i klient nie dostałby
    właściwego powodu odmowy.
    """
    req = ShippingRequest.query.filter_by(id=request_id, user_id=user_id).first()
    if not req:
        return False, {'code': 'not_found'}
    # Paczka zbiorcza to ustalenie kilku osób i magazynu — klient nie może się z niej
    # wypisać sam. Blokada musi być tutaj, bo cancel_request KASUJE rekord, a
    # request_orders ma cascade='all, delete-orphan'.
    if req.is_consolidated_source or req.is_consolidation:
        return False, {'code': 'consolidated'}
    if not req.can_cancel:
        return False, {'code': 'cannot_cancel'}

    # ANULUJEMY, nie kasujemy — ta sama semantyka co po stronie admina.
    #
    # Twardy DELETE miał dwie wady. Po pierwsze kasował historię i robił dziurę
    # w numeracji WYS/N. Po drugie — w odróżnieniu od tras admina — nie czyścił
    # wiersza `WmsSessionShippingRequest`, a FK `shipping_request_id` nie ma
    # `ondelete`, więc skasowanie zlecenia, które trafiło już do sesji WMS,
    # wywracało się na ograniczeniu klucza obcego (u klienta: błąd zamiast
    # anulowania).
    #
    # Zamówienia zwalniamy przez relację, żeby wróciły do puli i mogły trafić
    # do nowego zlecenia — inaczej zostałyby uwięzione w anulowanym rekordzie.
    for ro in list(req.request_orders):
        req.request_orders.remove(ro)
    req.status = 'anulowane'
    db.session.commit()
    return True, None


def get_shipping_pricing():
    """Cennik wysyłki z aktywnych materiałów (cena + gabaryt). Do podglądu u klienta."""
    from modules.orders.wms_models import PackagingMaterial
    mats = PackagingMaterial.query.filter(
        PackagingMaterial.is_active.is_(True),
        PackagingMaterial.sale_price.isnot(None),
        PackagingMaterial.size_category.isnot(None),
    ).order_by(PackagingMaterial.sale_price.asc()).all()
    rows = [{
        'size_category': m.size_category,
        'size_display': m.size_display,
        'type': m.type,
        'type_display': m.type_display,
        'sale_price': float(m.sale_price),
    } for m in mats]
    return {'min_price': rows[0]['sale_price'] if rows else None, 'rows': rows}
