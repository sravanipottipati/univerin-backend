"""Alerts (founder's document, section 17).

scan() checks every condition below, opens an alert for each new problem and
resolves alerts whose problem has gone. It runs when an admin opens Alerts or
the dashboard (at most once a minute) and from the `scan_admin_alerts`
command, which a Railway cron job can run every few minutes.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response

from delivery_partner.models import DeliveryPartner
from orders.models import Order, Refund
from vendors.models import Vendor

from .auth import AdminPermission, audit
from .dashboard import FAILED_STATUSES, allowed_towns
from .models import AdminAccount, AdminSetting, Alert, CommercialRule
from .views import AdminView

SCAN_EVERY = timedelta(seconds=60)
LIVE = ('placed', 'accepted', 'preparing', 'dispatched')
REAL = Q(payment_mode='cod') | Q(payment_status='paid')
SEVERITY_ORDER = {'critical': 0, 'warning': 1, 'info': 2}


def find_problems(now=None):
    """{key: dict(kind, severity, title, detail, town, entity, entity_id)} for every current problem."""
    now = now or timezone.now()
    out = {}

    def add(key, **kw):
        out[key] = kw

    recent = Order.objects.filter(REAL, created_at__gte=now - timedelta(hours=12)).select_related('vendor')

    # Orders without a delivery partner.
    for o in recent.filter(status__in=('accepted', 'preparing'), delivery_partner__isnull=True,
                           created_at__lte=now - timedelta(minutes=10)):
        mins = int((now - o.created_at).total_seconds() // 60)
        add(f'unassigned:{o.id}', kind='unassigned_order', severity='critical' if mins >= 20 else 'warning',
            title=f'Order #{o.order_number} has no delivery partner ({mins} min)',
            detail=f'{o.vendor.shop_name}. Assign a partner from the order page.',
            town=o.vendor.town, entity='order', entity_id=str(o.id))

    # The delivery point is the middle of a town: the buyer probably did not set the exact place (31 Dec 2026).
    from orders.rough_location import is_rough, middles
    points = middles()                                       # once, not once per order (31 Dec 2026 speed fix)
    for o in recent.filter(status__in=('placed', 'accepted', 'preparing', 'ready', 'dispatched')).only(
            'id', 'order_number', 'delivery_latitude', 'delivery_longitude', 'vendor__town'):
        if is_rough(o, points):
            add(f'rough_location:{o.id}', kind='rough_location', severity='warning',
                title=f'Order #{o.order_number}: delivery location not exact',
                detail='The pin is at the middle of the town. Call the customer and tell the rider the exact place.',
                town=o.vendor.town, entity='order', entity_id=str(o.id))

    # A delivery partner pressed SOS.
    from delivery_partner.assistant import SOS_OPEN
    from delivery_partner.models import PartnerSOS
    for c in (PartnerSOS.objects.filter(ended_at__isnull=True, created_at__gte=now - SOS_OPEN)
              .select_related('partner__user')):
        dp = c.partner
        fresh = dp.location_updated_at and dp.location_updated_at >= c.created_at and dp.current_latitude is not None
        lat, lng = (dp.current_latitude, dp.current_longitude) if fresh else (c.latitude, c.longitude)
        where = f'https://www.google.com/maps?q={lat},{lng}' if lat is not None else 'Place not known.'
        add(f'sos:{c.id}', kind='partner_sos', severity='critical', title=f'SOS: {dp.user.full_name} needs help now',
            detail=f'Call {dp.user.phone_number}. Last place: {where}', town=dp.user.town or '', entity='partner', entity_id=str(dp.id))

    # Problems a delivery partner reported, while the order is still with them.
    from orders.batching import ACTIVE
    from orders.models import DeliveryProblem
    WHAT = {'customer_no_answer': ('The customer does not answer', 'Call the customer, then tell the partner what to do.'),
            'breakdown': ('Vehicle broke down, the food is with the partner', 'Call the partner and arrange the delivery.'),
            'other': ('The partner needs help', 'Call the partner.')}
    for p in (DeliveryProblem.objects.filter(kind__in=WHAT, created_at__gte=now - timedelta(hours=12), order__dp_status__in=ACTIVE)
              .exclude(order__status__in=('cancelled', 'rejected', 'delivered')).select_related('order__vendor', 'partner')):
        if p.partner_id != p.order.delivery_partner_id:
            continue
        title, todo = WHAT[p.kind]
        add(f'partner_problem:{p.order_id}:{p.kind}', kind='partner_problem', severity='warning' if p.kind == 'other' else 'critical',
            title=f'#{p.order.order_number}: {title}',
            detail=f'{p.partner.full_name}, {p.partner.phone_number}. {todo}' + (f' Note: {p.note}' if p.note else ''),
            town=p.order.vendor.town, entity='order', entity_id=str(p.order_id))

    # Late deliveries.
    for o in recent.filter(status__in=('accepted', 'preparing', 'dispatched'), created_at__lte=now - timedelta(minutes=60)):
        mins = int((now - o.created_at).total_seconds() // 60)
        add(f'late:{o.id}', kind='delayed_delivery', severity='critical' if mins >= 90 else 'warning',
            title=f'Order #{o.order_number} is running late ({mins} min)',
            detail=f'{o.vendor.shop_name}. Call the restaurant or the delivery partner.',
            town=o.vendor.town, entity='order', entity_id=str(o.id))

    # Restaurant has not accepted for 10 minutes.
    for o in recent.filter(status='placed', created_at__lte=now - timedelta(minutes=10)):
        add(f'not_accepted:{o.id}', kind='not_accepted', severity='warning',
            title=f'#{o.order_number} not accepted by {o.vendor.shop_name}',
            detail='The buyer is waiting. Call the restaurant.', town=o.vendor.town,
            entity='order', entity_id=str(o.id))

    # Towns with orders in progress but no partner online.
    busy_towns = {(t or '').strip().lower(): (t or '').strip() for t in
                  recent.filter(status__in=LIVE).values_list('vendor__town', flat=True)}
    online = {(t or '').strip().lower() for t in DeliveryPartner.objects.filter(status='approved', is_online=True)
              .values_list('user__town', flat=True)}
    for low, name in busy_towns.items():
        if low and low not in online:
            add(f'no_partners:{low}', kind='insufficient_partners', severity='critical',
                title=f'No delivery partners online in {name}',
                detail='Orders are in progress but no approved partner is online in this town.', town=name)

    # High cancellation rate (last 7 days, at least 5 orders).
    week = Order.objects.filter(REAL, created_at__gte=now - timedelta(days=7)).values('vendor_id', 'vendor__shop_name', 'vendor__town') \
        .annotate(n=Count('id'), bad=Count('id', filter=Q(status__in=FAILED_STATUSES)))
    for r in week:
        if r['n'] >= 5 and r['bad'] * 100 >= 25 * r['n']:
            add(f'cancel_rate:{r["vendor_id"]}', kind='high_cancellation', severity='warning',
                title=f'{r["vendor__shop_name"]}: {round(r["bad"] * 100 / r["n"])}% of orders cancelled or rejected this week',
                detail=f'{r["bad"]} of {r["n"]} orders.', town=r['vendor__town'], entity='restaurant',
                entity_id=str(r['vendor_id']))

    # Live restaurants with no orders for 14 days.
    active_ids = set(Order.objects.filter(created_at__gte=now - timedelta(days=14)).values_list('vendor_id', flat=True))
    for v in Vendor.objects.filter(status='approved', is_visible=True, created_at__lte=now - timedelta(days=14)).exclude(id__in=active_ids):
        add(f'inactive:{v.id}', kind='inactive_restaurant', severity='info',
            title=f'{v.shop_name} has had no orders for 14 days', detail='Check the menu, hours and photos.',
            town=v.town, entity='restaurant', entity_id=str(v.id))

    # Buyer rewards: the month's budget is nearly used, or used.
    from offers.models import RewardTown
    from offers.rewards import budget, month_start
    for t in RewardTown.objects.filter(is_on=True, monthly_budget__gt=0):
        b = budget(t, now)
        gone = (b['used'] + b['waiting']) * 100 / t.monthly_budget
        level = next((n for n in (100, 90, 75) if gone >= n), 100 if b['left'] < 15 else None)
        if level:
            add(f'rewards:{t.id}:{month_start(now):%Y-%m}:{level}', kind='reward_budget', severity='info' if level == 75 else 'warning',
                title=f'Buyer rewards in {t.town}: ' + ('budget used up' if level == 100 else f'{level}% of the budget is used'),
                detail='New rewards have stopped. Rewards already given still work.' if level == 100 else 'Increase the budget if rewards must go on.',
                town=t.town)

    # Refunds.
    for r in Refund.objects.filter(processing_state='requires_review').select_related('order__vendor'):
        add(f'refund_review:{r.id}', kind='payment_problem', severity='critical',
            title=f'Refund for #{r.order.order_number} needs checking in Razorpay',
            detail=r.failure_reason or 'The payment system could not confirm this refund.',
            town=r.order.vendor.town, entity='refund', entity_id=str(r.id))
    for r in Refund.objects.filter(processing_state='not_started', status='requested',
                                   requested_at__lte=now - timedelta(hours=24)).select_related('order__vendor'):
        add(f'refund_waiting:{r.id}', kind='refund_pending', severity='warning',
            title=f'Refund request for #{r.order.order_number} waiting over a day',
            detail=f'Reason: {r.reason[:120]}', town=r.order.vendor.town, entity='refund', entity_id=str(r.id))

    # Daily bonus rewards of delivery partners waiting for a check.
    from billing.models import PartnerReward
    for r in (PartnerReward.objects.filter(status='held').order_by().values('town').annotate(n=Count('id'))):
        add(f"rewards_waiting:{r['town'].lower()}", kind='approval_pending', severity='warning',
            title=f"{r['n']} partner bonus(es) waiting for a check in {r['town']}",
            detail='Open Rider pay, Daily bonus, and approve or reject them.', town=r['town'])

    # Documents to verify.
    for v in Vendor.objects.filter(status='pending'):
        add(f'restaurant_pending:{v.id}', kind='documents', severity='info',
            title=f'New restaurant waiting for approval: {v.shop_name}', town=v.town,
            entity='restaurant', entity_id=str(v.id))
    # Restaurants asking to change billing model (Model A / Model B).
    from billing.models import PricingModelRequest
    for r in PricingModelRequest.objects.filter(status='pending').select_related('vendor'):
        add(f'model_request:{r.id}', kind='agreement', severity='info',
            title=f'{r.vendor.shop_name} wants Model {r.to_model} (now Model {r.from_model})',
            detail='Open the restaurant and approve or reject. It starts the next day.',
            town=r.vendor.town, entity='restaurant', entity_id=str(r.vendor_id))
    # Invites that look like one person with two accounts.
    from offers.models import Invite
    for i in Invite.objects.filter(status='check').select_related('order__vendor', 'inviter'):
        add(f'invite:{i.id}', kind='reward_budget', severity='info', title=f'Check an invite by {i.inviter.full_name or i.inviter.phone_number}',
            detail='Open Buyer rewards, Invites, and approve or reject it.', town=i.order.vendor.town if i.order_id else '')
    # Offers asked for by a town admin.
    from offers.models import UniverinOffer
    for o in UniverinOffer.objects.filter(status='pending'):
        add(f'offer_request:{o.id}', kind='agreement', severity='info', title=f'{o.created_by} asks for an offer: {o.name} ({o.code})',
            detail='The Super Admin can approve or reject it in UNIVERIN offers.', town=o.towns[0] if o.towns else '',
            entity='univerin_offer', entity_id=str(o.id))
    # Sellers who lost their old SIM and need a new login number.
    from users.models import LoginNumberChange
    for c in LoginNumberChange.objects.filter(status='pending', user__vendor__isnull=False).select_related('user__vendor'):
        shop = c.user.vendor
        add(f'login_number:{c.id}', kind='documents', severity='warning',
            title=f'{shop.shop_name} lost the old SIM and wants a new login number',
            detail='Check the owner\'s documents, then open the restaurant to approve or reject.',
            town=shop.town, entity='restaurant', entity_id=str(shop.id))
    # Live restaurants without an FSSAI certificate photo (old signup screen never sent it).
    for v in Vendor.objects.filter(status='approved').filter(Q(fssai_certificate='') | Q(fssai_certificate__isnull=True)):
        add(f'fssai_missing:{v.id}', kind='documents', severity='warning',
            title=f'{v.shop_name}: FSSAI certificate photo missing',
            detail='Ask the owner to upload it in the seller app: Profile, Edit shop, FSSAI certificate photo.',
            town=v.town, entity='restaurant', entity_id=str(v.id))
    for dp in DeliveryPartner.objects.filter(status='pending_verification').select_related('user'):
        add(f'partner_pending:{dp.id}', kind='documents', severity='info',
            title=f'Delivery partner KYC waiting: {dp.user.full_name}', town=dp.user.town or '',
            entity='partner', entity_id=str(dp.id))

    # Delivery partners rated low by buyers (5+ ratings, average under 3.5, last 30 days).
    from django.db.models import Avg, Count as _Count
    from orders.models import Review
    low = (Review.objects.filter(dp_rating__isnull=False, created_at__gte=now - timedelta(days=30))
           .values('delivery_partner_id', 'delivery_partner__full_name', 'delivery_partner__town')
           .annotate(avg=Avg('dp_rating'), n=_Count('id')).filter(n__gte=5, avg__lt=3.5))
    for r in low:
        dp = DeliveryPartner.objects.filter(user_id=r['delivery_partner_id']).first()
        add(f"partner_rating:{r['delivery_partner_id']}", kind='partner_rating', severity='warning',
            title=f"Low buyer ratings: {r['delivery_partner__full_name']} ({r['avg']:.1f}★ from {r['n']})",
            detail='Check the comments on the partner page and talk to the partner.',
            town=r['delivery_partner__town'] or '', entity='partner', entity_id=str(dp.id) if dp else '')

    from .models import ApprovalRequest
    for req in ApprovalRequest.objects.filter(status='pending'):
        add(f'approval:{req.id}', kind='approval_pending', severity='warning',
            title=f'Waiting for your approval: {req.title}', detail=f'Reason: {req.reason[:150]}',
            town=req.town, entity='restaurant', entity_id=req.entity_id)

    # Commercial rules: waiting for approval, or ending within 7 days.
    for rule in CommercialRule.objects.filter(status='pending'):
        add(f'rule_pending:{rule.id}', kind='approval_pending', severity='info',
            title=f'Commercial rule waiting for approval: {rule.name}', entity='commercial_rule', entity_id=str(rule.id))
    for rule in CommercialRule.objects.filter(status='approved', ends_at__gt=now, ends_at__lte=now + timedelta(days=7)):
        add(f'rule_expiring:{rule.id}', kind='rule_expiring', severity='info',
            title=f'Commercial rule ends on {timezone.localtime(rule.ends_at):%d %b}: {rule.name}',
            detail='Make a new version if it should continue.', entity='commercial_rule', entity_id=str(rule.id))
    # Delivery partners holding more cash than the limit.
    from .partner_cash import cash_problems
    out.update(cash_problems(now))
    from .app_errors import error_problems
    out.update(error_problems(now))
    return out


def scan(now=None):
    now = now or timezone.now()
    problems = find_problems(now)
    with transaction.atomic():
        open_alerts = {a.key: a for a in Alert.objects.select_for_update().exclude(status='resolved')}
        for key, p in problems.items():
            a = open_alerts.get(key)
            if a:
                changed = a.title != p['title'] or a.severity != p['severity'] or a.detail != p.get('detail', '')
                a.title, a.severity, a.detail, a.last_seen_at = p['title'], p['severity'], p.get('detail', ''), now
                a.save(update_fields=['title', 'severity', 'detail', 'last_seen_at'] if changed else ['last_seen_at'])
            else:
                Alert.objects.create(key=key, kind=p['kind'], severity=p['severity'], title=p['title'],
                                     detail=p.get('detail', ''), town=p.get('town', '') or '',
                                     entity=p.get('entity', ''), entity_id=p.get('entity_id', ''),
                                     created_at=now, last_seen_at=now)
        gone = [a.id for k, a in open_alerts.items() if k not in problems]
        Alert.objects.filter(id__in=gone).update(status='resolved', resolved_at=now, resolution='Solved (checked automatically)')
        AdminSetting.objects.update_or_create(key='alerts-last-scan', defaults={'value': {'at': now.isoformat()}})
    return len(problems)


def scan_if_due():
    s = AdminSetting.objects.filter(key='alerts-last-scan').first()
    if s:
        from django.utils.dateparse import parse_datetime
        last = parse_datetime(s.value.get('at', ''))
        if last and timezone.now() - last < SCAN_EVERY:
            return
    scan()


def visible_alerts(admin):
    qs = Alert.objects.select_related('assigned_to', 'resolved_by')
    towns = allowed_towns(admin)
    if towns is None:
        return qs
    from .dashboard import town_q
    return qs.filter(town_q('town', towns))  # town-wide and network-wide alerts stay with all-town admins


def alert_json(a):
    return {'id': a.id, 'kind': a.kind, 'severity': a.severity, 'title': a.title, 'detail': a.detail,
            'town': a.town, 'entity': a.entity, 'entity_id': a.entity_id, 'status': a.status,
            'assigned_to': a.assigned_to and {'id': str(a.assigned_to_id), 'name': a.assigned_to.full_name},
            'created_at': a.created_at.isoformat(), 'last_seen_at': a.last_seen_at.isoformat(),
            'resolved_at': a.resolved_at and a.resolved_at.isoformat(),
            'resolved_by': a.resolved_by and a.resolved_by.full_name, 'resolution': a.resolution}


class AlertsView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        scan_if_due()
        qs = visible_alerts(request.user)
        state = request.query_params.get('state', 'open')
        if state == 'resolved':
            rows = list(qs.filter(status='resolved').order_by('-resolved_at')[:100])
        else:
            rows = sorted(qs.exclude(status='resolved')[:300], key=lambda a: (SEVERITY_ORDER[a.severity], -a.created_at.timestamp()))
        counts = {s: qs.exclude(status='resolved').filter(severity=s).count() for s in ('critical', 'warning', 'info')}
        admins = [{'id': str(a.id), 'name': a.full_name} for a in AdminAccount.objects.filter(status='active', totp_confirmed=True)]
        return Response({'alerts': [alert_json(a) for a in rows], 'counts': counts, 'admins': admins})


class AlertActionView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def post(self, request, alert_id, action):
        a = visible_alerts(request.user).filter(id=alert_id).first()
        if not a:
            return Response({'error': 'Not found'}, status=404)
        if a.status == 'resolved':
            return Response({'error': 'This alert is already resolved.'}, status=400)
        note = (request.data.get('note') or '').strip()
        if action == 'acknowledge':
            a.status = 'acknowledged'
            a.assigned_to = a.assigned_to or request.user
        elif action == 'assign':
            target = AdminAccount.objects.filter(id=request.data.get('admin_id'), status='active').first()
            if not target:
                return Response({'error': 'Choose an admin.'}, status=400)
            a.assigned_to, a.status = target, 'acknowledged'
        elif action == 'resolve':
            if len(note) < 3:
                return Response({'error': 'Write what was done.'}, status=400)
            a.status, a.resolved_at, a.resolved_by, a.resolution = 'resolved', timezone.now(), request.user, note
        else:
            return Response({'error': 'Unknown action'}, status=400)
        a.save()
        audit(request, f'alert_{action}', entity='alert', entity_id=a.id, reason=note,
              after={'title': a.title, 'assigned_to': a.assigned_to and a.assigned_to.full_name})
        return Response({'ok': True, 'alert': alert_json(a)})
