"""Changing a restaurant's login number (founder, 15 Dec 2026).

Seller has both SIMs   OTP on the old and the new number; changes at once.
Old SIM is lost        OTP on the new number, then an admin approves after checking documents.
Seller cannot log in   An admin starts it from the restaurant page; the seller reads out the OTP
                       that comes to the new number.
"""
import re
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from users.models import LoginNumberChange, PasswordResetOTP, User
from users.ratelimit import blocked, hit

OTP_MINUTES = 10
MAX_ATTEMPTS = 5
MAX_SENDS = 5          # per account and per new number, in 15 minutes
TAKEN = 'This number is already used by another UNIVERIN account. Please use a different number.'


class PhoneChangeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _check_free(user, phone):
    if User.objects.filter(phone_number=phone).exclude(pk=user.pk).exists():
        raise PhoneChangeError(TAKEN)


def start(user, new_phone, old_lost=False, by_admin=''):
    """Send the OTP(s). Returns the change, waiting for codes."""
    from users.sms import send_otp_sms
    new_phone = re.sub(r'\D', '', str(new_phone or ''))
    if not re.fullmatch(r'[6-9]\d{9}', new_phone):
        raise PhoneChangeError('Enter a valid 10-digit mobile number.')
    if new_phone == user.phone_number:
        raise PhoneChangeError('This is already your login number.')
    _check_free(user, new_phone)
    keys = (f'phonechange:user:{user.pk}', f'phonechange:new:{new_phone}')
    if any(blocked(k, MAX_SENDS) for k in keys):
        raise PhoneChangeError('Too many OTP requests. Please try again after 15 minutes.', 429)
    for k in keys:
        hit(k)
    need_old = not old_lost and not by_admin
    with transaction.atomic():
        LoginNumberChange.objects.filter(user=user, status__in=('otp', 'pending')).update(status='withdrawn')
        change = LoginNumberChange.objects.create(
            user=user, old_phone=user.phone_number or '', new_phone=new_phone, old_lost=not need_old, started_by=by_admin,
            new_code=PasswordResetOTP.generate_otp(), old_code=PasswordResetOTP.generate_otp() if need_old else '',
            expires_at=timezone.now() + timedelta(minutes=OTP_MINUTES))
    if not send_otp_sms(new_phone, change.new_code) or (need_old and not send_otp_sms(user.phone_number, change.old_code)):
        raise PhoneChangeError('Could not send the OTP. Please try again.', 503)
    return change


def _same(a, b):
    return bool(a) and secrets.compare_digest(a.encode(), str(b or '').strip().encode())


def confirm(user, new_code, old_code='', admin=''):
    """Check the codes, then change the number or leave it for an admin to approve."""
    problem = None
    with transaction.atomic():
        change = (LoginNumberChange.objects.select_for_update().filter(user=user, status='otp').order_by('-id').first())
        if change is None or change.expires_at <= timezone.now():
            problem = 'The OTP has expired. Please start again.'
        elif bool(change.started_by) != bool(admin):
            problem = 'Please start again.'
        elif change.attempts >= MAX_ATTEMPTS:
            problem = 'Too many wrong OTPs. Please start again.'
        elif not _same(change.new_code, new_code) or (not change.old_lost and not _same(change.old_code, old_code)):
            change.attempts += 1
            change.save(update_fields=['attempts'])
            problem = 'Incorrect OTP. Please check and try again.'
        elif change.old_lost and not admin:
            change.status, change.new_code = 'pending', ''
            change.save(update_fields=['status', 'new_code'])
        else:
            apply(change, admin)
    if problem:   # raised outside, so the attempt above is kept
        raise PhoneChangeError(problem)
    return change


def apply(change, decided_by=''):
    """Change the number everywhere it is the owner's own."""
    from orders.views import create_notification
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=change.user_id)
        if (user.phone_number or '') != change.old_phone:
            raise PhoneChangeError('The login number has changed since this was requested. Please start again.', 409)
        _check_free(user, change.new_phone)
        user.phone_number = change.new_phone
        try:
            with transaction.atomic():
                user.save(update_fields=['phone_number', 'updated_at'])
        except IntegrityError:
            raise PhoneChangeError(TAKEN, 409)
        vendor = getattr(user, 'vendor', None)
        if vendor is not None and vendor.phone_number == change.old_phone:
            vendor.phone_number = change.new_phone
            vendor.save(update_fields=['phone_number', 'updated_at'])
        PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)   # codes sent to the old SIM
        change.status, change.new_code, change.old_code = 'done', '', ''
        change.decided_by, change.decided_at = decided_by, timezone.now()
        change.save()
        create_notification(user=user, notif_type='account', title='Login number changed',
                            message=f'Your UNIVERIN login number is now {change.new_phone}. '
                                    'If you did not ask for this, contact support at once.')
    return change


def reject(change, decided_by, reason):
    from orders.views import create_notification
    change.status, change.decided_by, change.decided_at, change.reason = 'rejected', decided_by, timezone.now(), reason[:300]
    change.save()
    create_notification(user=change.user, notif_type='account', title='Login number not changed', message=f'Reason: {reason[:300]}')


def change_json(c):
    return {'id': c.id, 'old_phone': c.old_phone, 'new_phone': c.new_phone, 'status': c.status, 'old_lost': c.old_lost,
            'requested_at': c.created_at.isoformat(), 'decided_by': c.decided_by, 'reason': c.reason,
            'decided_at': c.decided_at and c.decided_at.isoformat()}
