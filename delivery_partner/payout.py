"""Partner payout details: UPI ID or bank account (12 Dec 2026).

Changing payout details is a common fraud route, so every change is timestamped,
the partner is notified, and the admin sees a warning for 48 hours.
"""
import re
from datetime import timedelta

from django.utils import timezone

UPI_RE = re.compile(r'^[A-Za-z0-9.\-_]{2,256}@[A-Za-z]{2,64}$')
IFSC_RE = re.compile(r'^[A-Z]{4}0[A-Z0-9]{6}$')


def mask(v, keep=4):
    v = v or ''
    return ('X' * max(0, len(v) - keep)) + v[-keep:] if v else ''


def payout_json(dp, full=False):
    return {'method': dp.payout_method or None,
            'upi_id': dp.upi_id if full else (mask(dp.upi_id.split('@')[0], 3) + '@' + dp.upi_id.split('@')[1] if '@' in dp.upi_id else ''),
            'bank_account_name': dp.bank_account_name,
            'bank_account_number': dp.bank_account_number if full else mask(dp.bank_account_number),
            'bank_ifsc': dp.bank_ifsc,
            'updated_at': dp.payout_updated_at and dp.payout_updated_at.isoformat(),
            'recently_changed': bool(dp.payout_updated_at and timezone.now() - dp.payout_updated_at < timedelta(hours=48))}


def save_payout(dp, data):
    method = data.get('method')
    if method == 'upi':
        upi = (data.get('upi_id') or '').strip()
        if not UPI_RE.match(upi):
            return 'Enter a valid UPI ID, like 9876543210@ybl.'
        dp.payout_method, dp.upi_id = 'upi', upi
    elif method == 'bank':
        name = (data.get('bank_account_name') or '').strip()
        num = re.sub(r'\s', '', data.get('bank_account_number') or '')
        ifsc = (data.get('bank_ifsc') or '').strip().upper()
        if len(name) < 3:
            return 'Enter the account holder name as in the bank.'
        if not num.isdigit() or not 9 <= len(num) <= 18:
            return 'Account number must be 9 to 18 digits.'
        if num != re.sub(r'\s', '', data.get('confirm_account_number') or ''):
            return 'The two account numbers do not match.'
        if not IFSC_RE.match(ifsc):
            return 'Enter a valid IFSC code, like SBIN0001234.'
        dp.payout_method, dp.bank_account_name, dp.bank_account_number, dp.bank_ifsc = 'bank', name[:120], num, ifsc
    else:
        return 'Choose UPI or bank account.'
    dp.payout_updated_at = timezone.now()
    dp.save(update_fields=['payout_method', 'upi_id', 'bank_account_name', 'bank_account_number', 'bank_ifsc',
                           'payout_updated_at', 'updated_at'])
    from orders.views import create_notification
    create_notification(user=dp.user, notif_type='settlement', title='Payout details changed',
                        message='Your payout details were changed just now. If this was not you, contact UNIVERIN support at once.')
    return None
