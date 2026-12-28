"""Launch day (founder, 28 Dec 2026): tell every approved seller that the new billing has started.

    python manage.py tell_sellers_new_billing            # shows how many would get it
    python manage.py tell_sellers_new_billing --send     # sends (once per seller; safe to run again)

Each seller gets an app notification (and a push) in English and Telugu, pointing to Profile → My agreement.
"""
from django.core.management.base import BaseCommand

TITLE = 'New billing starts today / కొత్త బిల్లింగ్ ఈరోజు నుండి'
MESSAGE = ('From today every bill is worked out by UNIVERIN, with GST added for you. See your plan (Model A or Model B) '
           'and what you receive on each order in Profile → My agreement. '
           '/ ఈరోజు నుండి ప్రతి బిల్ UNIVERIN లెక్కిస్తుంది, GST కూడా మేమే జోడిస్తాం. మీ ప్లాన్ (Model A లేదా Model B), '
           'ప్రతి ఆర్డర్‌కు మీకు వచ్చేది Profile → My agreement లో చూడండి.')


def send_once(now=None):
    """Worker (launch, 28 Dec 2026): when the new billing is on, tell each approved seller once,
    only between 9 AM and 8 PM India time. Returns how many were sent."""
    from django.conf import settings
    from django.utils import timezone
    from orders.models import Notification
    from orders.views import create_notification
    from vendors.models import Vendor
    if not getattr(settings, 'BILLING_V2_ENABLED', False):
        return 0
    if not 9 <= timezone.localtime(now or timezone.now()).hour < 20:
        return 0
    already = set(Notification.objects.filter(title=TITLE).values_list('user_id', flat=True))
    todo = [v for v in Vendor.objects.filter(status='approved').select_related('user') if v.user_id and v.user_id not in already]
    for v in todo:
        create_notification(user=v.user, notif_type='agreement', title=TITLE, message=MESSAGE)
    return len(todo)


class Command(BaseCommand):
    help = 'Tell every approved seller that the new billing has started (once each).'

    def add_arguments(self, parser):
        parser.add_argument('--send', action='store_true', help='Really send (without it, only counts).')

    def handle(self, *args, **opts):
        from orders.models import Notification
        from orders.views import create_notification
        from vendors.models import Vendor
        sellers = list(Vendor.objects.filter(status='approved').select_related('user'))
        already = set(Notification.objects.filter(title=TITLE).values_list('user_id', flat=True))
        todo = [v for v in sellers if v.user_id and v.user_id not in already]
        if not opts['send']:
            self.stdout.write(f'{len(todo)} seller(s) would get the message ({len(sellers) - len(todo)} already have it). Add --send to send.')
            return
        for v in todo:
            create_notification(user=v.user, notif_type='agreement', title=TITLE, message=MESSAGE)
        self.stdout.write(f'Sent to {len(todo)} seller(s).')
