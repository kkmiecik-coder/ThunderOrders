"""
Pupil przypomina o płatności (spec docs/superpowers/specs/2026-12-23-pupil-przypomina-o-platnosci-design.md).

Najpilniejszy etap płatności klientki: termin za ≤ 3 dni albo już minął, kwota > 0, etap nieopłacony
i bez potwierdzenia czekającego na sprawdzenie. Zasady etapów i terminów — jedno źródło prawdy:
`modules.orders.payment_overdue_service.STAGE_DEFINITIONS` (te same co cron maili z przypomnieniami).
Dni liczone po kalendarzu polskim (dziś / jutro / wczoraj).
"""
from datetime import timedelta

from utils.timeutil import pl_date, utcnow

OKNO = timedelta(days=3)

KROTKO = {
    'product': 'produkt',
    'shipping_kr': 'wysyłka z Korei',
    'customs_vat': 'cło/VAT',
    'domestic_shipping': 'wysyłka w Polsce',
}

_NIE_PRZYPOMINAJ = ('pending', 'approved')


def _dni(n):
    return '1 dzień' if n == 1 else f'{n} dni'


def _tekst(numer, etap, termin, teraz):
    co = f'{numer} ({KROTKO.get(etap, etap)})'
    roznica = (pl_date(termin) - pl_date(teraz)).days
    if termin >= teraz:
        if roznica <= 0:
            return f'Dziś mija termin wpłaty za {co}!'
        if roznica == 1:
            return f'Jutro mija termin wpłaty za {co}!'
        return f'Hej! Zostały {_dni(roznica)} na wpłatę za {co}.'
    if roznica >= 0:
        kiedy = 'dziś'
    elif roznica == -1:
        kiedy = 'wczoraj'
    else:
        kiedy = f'{_dni(-roznica)} temu'
    return f'Ojej, termin wpłaty za {co} minął {kiedy}. Zapłacisz, żebym się nie martwił?'


def _dopisek(n):
    if n <= 0:
        return ''
    if n == 1:
        return ' …i jeszcze 1 inna płatność.'
    return f' …i jeszcze {n} inne płatności.' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 \
        else f' …i jeszcze {n} innych płatności.'


def najpilniejsza_platnosc(user, now=None):
    """Słownik dla dymka pupila albo None: order_number, stage, amount, deadline, overdue, others, text."""
    from modules.orders.models import Order
    from modules.orders.payment_overdue_service import STAGE_DEFINITIONS
    from utils.offer_closure import CLOSED_ORDER_STATUSES

    teraz = now or utcnow()
    zamowienia = Order.query.filter(Order.user_id == user.id, ~Order.status.in_(CLOSED_ORDER_STATUSES)).all()

    kandydaci = []
    for o in zamowienia:
        for etap, d in STAGE_DEFINITIONS.items():
            if not d['applies'](o):
                continue
            if d['status'](o) in _NIE_PRZYPOMINAJ:
                continue
            termin = d['deadline'](o)
            if termin is None or termin - teraz > OKNO:
                continue
            kwota = d['amount'](o)
            if not kwota or kwota <= 0:
                continue
            kandydaci.append((termin, o, etap, kwota))

    if not kandydaci:
        return None
    kandydaci.sort(key=lambda k: (k[0], k[1].id))        # najpierw najdawniej przeterminowane, potem najbliższe
    termin, o, etap, kwota = kandydaci[0]
    reszta = len(kandydaci) - 1
    return {
        'order_number': o.order_number,
        'stage': etap,
        'amount': float(kwota),
        'deadline': termin.isoformat(),
        'overdue': termin < teraz,
        'others': reszta,
        'text': _tekst(o.order_number, etap, termin, teraz) + _dopisek(reszta),
    }
