"""Right packet at pickup (sir, 17 Dec 2026).

The receipt and the seller app show a QR and a 4-digit pickup code. The delivery
partner scans or types it before the order becomes "picked up", so they cannot
leave with another order. The partner's app never receives the code from us.

App versions before 1.0.5 send no code; they still work, and the order shows
no pickup check.
"""
import hashlib
import hmac

from django.conf import settings

QR_PREFIX = 'UNIVERIN:PICK:'
MAX_WRONG = 10   # per order in 15 minutes


def pickup_code(order):
    """Always the same 4 digits for an order, so a reprinted receipt still works."""
    digest = hmac.new(settings.SECRET_KEY.encode(), f'pickup:{order.pk}'.encode(), hashlib.sha256).hexdigest()
    return f'{int(digest[:12], 16) % 10000:04d}'


def pickup_json(order):
    """For the restaurant only."""
    code = pickup_code(order)
    return {'pickup_code': code, 'pickup_qr': f'{QR_PREFIX}{order.order_number}:{code}'}


class PickupError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.body = {'error': message, 'pickup_error': kind, **extra}


def check(order, raw):
    """'scan' or 'code' when it is this order's packet, otherwise PickupError."""
    from users.ratelimit import blocked, hit
    key = f'pickup:{order.pk}'
    if blocked(key, MAX_WRONG):
        raise PickupError('too_many', 'Too many wrong tries. Wait 15 minutes or call support.')
    raw = str(raw or '').strip()
    how = 'code'
    if raw.upper().startswith(QR_PREFIX):
        how = 'scan'
        number, _, raw = raw[len(QR_PREFIX):].rpartition(':')
        if number != order.order_number:
            hit(key)
            short = number.split('-')[-1][:12]
            raise PickupError('wrong_order', f'Wrong order. This packet is #{short}.', packet=short)
    if not hmac.compare_digest(raw.encode(), pickup_code(order).encode()):
        hit(key)
        raise PickupError('wrong_code', 'This code is not correct. Check the code on the packet.')
    return how
