"""Helpful reminders (12 Dec 2026), run by the delivery worker every few minutes.

1. Buyers: a saved dine-in coupon ends within 24 hours and is not used yet.
2. Delivery partners: orders are waiting in their town and too few partners are
   free, so offline partners are told there is demand. Never promises earnings
   and never pressures anyone (founder's addendum B); at most once an hour each.
"""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

WAIT_MINUTES = 3
DEMAND_EVERY = timedelta(hours=1)


def coupon_reminders(now=None):
    from offers.models import CouponClaim
    from orders.views import create_notification
    now = now or timezone.now()
    due = (CouponClaim.objects.filter(status='active', reminded_at__isnull=True, coupon__status='active',
                                      coupon__channel__in=('dine_in', 'both'),
                                      coupon__ends_at__gt=now, coupon__ends_at__lte=now + timedelta(hours=24))
           .select_related('coupon__vendor', 'buyer')[:200])
    n = 0
    for cl in due:
        c = cl.coupon
        create_notification(user=cl.buyer, notif_type='coupon', title='Your coupon ends soon',
                            message=f'Your {c.vendor.shop_name} coupon "{c.name}" ends '
                                    f'{timezone.localtime(c.ends_at).strftime("%d %b, %I:%M %p")}. '
                                    'Show it from Profile → My Coupons.')
        CouponClaim.objects.filter(pk=cl.pk).update(reminded_at=now)
        n += 1
    return n


def demand_alerts(now=None):
    from billing.incentives import incentives_for
    from delivery_partner.availability import ACTIVE_DP_STATUSES
    from delivery_partner.models import AvailabilityPreference, DeliveryPartner
    from orders.models import Notification, Order
    from orders.views import create_notification
    now = now or timezone.now()
    waiting = (Order.objects.filter(status__in=['accepted', 'preparing'], delivery_partner__isnull=True,
                                    created_at__lte=now - timedelta(minutes=WAIT_MINUTES), created_at__gte=now - timedelta(hours=3))
               .values('vendor__town').annotate(n=Count('id')))
    sent = 0
    busy = set(Order.objects.filter(delivery_partner__isnull=False, dp_status__in=ACTIVE_DP_STATUSES)
               .exclude(status__in=['cancelled', 'rejected', 'delivered']).values_list('delivery_partner_id', flat=True))
    away = set(AvailabilityPreference.objects.filter(unavailable_until__gte=timezone.localdate())
               .values_list('partner_id', flat=True))
    recently = set(Notification.objects.filter(type='demand', created_at__gte=now - DEMAND_EVERY)
                   .values_list('user_id', flat=True))
    for row in waiting:
        town = (row['vendor__town'] or '').strip()
        if not town:
            continue
        partners = DeliveryPartner.objects.filter(status='approved', user__town__iexact=town).select_related('user')
        free = sum(1 for p in partners if p.is_online and p.user_id not in busy)
        if free >= row['n']:
            continue
        bonus = incentives_for(town, now)
        extra = (' ' + ', '.join(f"{b['name']} bonus +₹{float(b['amount']):.0f} per delivery" for b in bonus) + ' is on.') if bonus else ''
        for p in partners:
            if p.is_online or p.id in away or p.user_id in recently:
                continue
            create_notification(user=p.user, notif_type='demand', title=f'Orders waiting in {town}',
                                message=f'There are orders waiting for a delivery partner in {town} right now.{extra} '
                                        'Go online only if you would like to deliver.')
            recently.add(p.user_id)
            sent += 1
    return sent
