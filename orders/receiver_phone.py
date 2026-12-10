"""Optional receiver phone number on an order.

A buyer can give a different number for the person who will receive the order
(for example a family member at another address). The delivery partner and the
shop call this number when it is set, and the buyer's login number otherwise.
"""
import re

_PHONE = re.compile(r'^[6-9][0-9]{9}$')


def clean_receiver_phone(value):
    """Return a 10 digit Indian mobile number, or '' when none was given.

    Spaces, dashes and a leading +91 or 0 are removed. Raises ValueError when
    something was given but it is not a valid mobile number.
    """
    if value is None:
        return ''
    digits = re.sub(r'[\s-]', '', str(value))
    if digits.startswith('+91'):
        digits = digits[3:]
    elif len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    if digits == '':
        return ''
    if not _PHONE.match(digits):
        raise ValueError('Enter a valid 10 digit mobile number for the receiver.')
    return digits


def contact_phone(order):
    """The number to call for delivery: the receiver's if set, else the buyer's."""
    return order.receiver_phone or (order.buyer.phone_number if order.buyer_id else '') or ''
