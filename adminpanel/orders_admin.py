"""Phase D: orders, internal notes, buyer refund requests, refund limits.

Refund decisions follow the founder's document (section 16):
- each role has an approval limit the Super Admin sets on the Settings page;
- a refund above your limit is "sent for higher approval", and a different
  admin with a high enough limit decides it (no one approves their own);
- approving records the decision only. Money is paid by Finance in Razorpay
  (or by UPI/cash for COD) and then marked paid here with the reference.
  This file never calls Razorpay, so a refund can never be sent twice.
"""
from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from orders.models import Order, Refund
from orders.multi_shop_reports import admin_json as multi_shop_json
from orders.refund_status import notify_buyer_refund

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money, town_q
from .restaurants import image_url
from .models import AdminRole, AdminSetting, AuditLog, OrderNote, RefundDecision
from .views import AdminView

PAGE_SIZE = 30
REFUND_LIMITS_KEY = 'refund-limits'
DEFAULT_REFUND_LIMITS = {'refunds_manager': 500}  # rupees; Super Admin has no limit


# ── helpers ─────────────────────────────────────────────────────────────────

def scoped_orders(admin):
    qs = Order.objects.select_related('vendor', 'buyer', 'delivery_partner')
    towns = allowed_towns(admin)
    return qs if towns is None else qs.filter(town_q('vendor__town', towns))


def refund_limits():
    s = AdminSetting.objects.filter(key=REFUND_LIMITS_KEY).first()
    return {**DEFAULT_REFUND_LIMITS, **(s.value if s else {})}


def limit_for(admin):
    """None = no limit (Super Admin). 0 = cannot approve."""
    if admin.is_super_admin:
        return None
    if not admin.can('refunds.approve'):
        return Decimal('0')
    return Decimal(str(refund_limits().get(admin.role.key, 0)))


def within_limit(admin, amount):
    lim = limit_for(admin)
    return lim is None or amount <= lim


def parse_amount(raw, order):
    try:
        amount = Decimal(str(raw)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        return None, 'Enter a valid amount.'
    if amount <= 0:
        return None, 'The amount must be more than ₹0.'
    if amount > order.total_amount:
        return None, f'The amount cannot be more than the order total (₹{order.total_amount}).'
    return amount, None


def refund_stage(r):
    d = getattr(r, 'admin_decision', None)
    if r.processing_state != 'not_started':
        # Full refund reserved automatically when an online order was cancelled/rejected.
        return {'completed': 'paid', 'requires_review': 'needs_review'}.get(r.processing_state, 'automatic')
    if d:
        return {'recommended': 'higher_approval', 'approved': 'waiting_payment',
                'rejected': 'rejected', 'paid': 'paid'}[d.stage]
    return 'waiting_decision'


def refund_json(r, admin=None):
    d = getattr(r, 'admin_decision', None)
    o = r.order
    stage = refund_stage(r)
    data = {
        'id': str(r.id), 'stage': stage, 'reason': r.reason, 'comment': r.comment or '',
        'photo': image_url(r.photo),
        'requested_at': r.requested_at.isoformat(),
        'order': {'id': str(o.id), 'order_number': o.order_number, 'total': money(o.total_amount),
                  'payment_mode': o.payment_mode, 'shop': o.vendor.shop_name, 'town': o.vendor.town,
                  'buyer': o.buyer.full_name, 'buyer_phone': o.buyer.phone_number or ''},
        'amount': money(d.amount) if d else money(Decimal(r.amount_paise or 0) / 100) if r.amount_paise else None,
        'automatic': r.processing_state != 'not_started',
        'failure_reason': r.failure_reason or '',
        'decision': d and {
            'recommended_by': getattr(d.recommended_by, 'full_name', None),
            'recommended_by_id': str(d.recommended_by_id) if d.recommended_by_id else None,
            'recommend_reason': d.recommend_reason,
            'decided_by': getattr(d.decided_by, 'full_name', None), 'decided_at': d.decided_at and d.decided_at.isoformat(),
            'decision_reason': d.decision_reason,
            'paid_by': getattr(d.paid_by, 'full_name', None), 'paid_at': d.paid_at and d.paid_at.isoformat(),
            'paid_reference': d.paid_reference,
        },
    }
    if admin is not None:
        amount = d.amount if d else None
        data['can'] = {
            'decide': stage in ('waiting_decision', 'higher_approval') and admin.can('refunds.approve')
            and not (d and d.recommended_by_id == admin.id),
            'recommend': stage == 'waiting_decision' and (admin.can('orders.view')),
            'mark_paid': stage == 'waiting_payment' and admin.can('finance.manage'),
            'limit': None if limit_for(admin) is None else money(limit_for(admin)),
            'over_limit': bool(amount and not within_limit(admin, amount)),
        }
    return data


# ── orders ──────────────────────────────────────────────────────────────────

class OrdersView(AdminView):
    permission_classes = [AdminPermission.require('orders.view')]

    def get(self, request):
        p = request.query_params
        qs = scoped_orders(request.user)
        town = (p.get('town') or '').strip()
        if town:
            if not request.user.sees_town(town):
                return Response({'error': 'You do not have access to this town.'}, status=403)
            qs = qs.filter(vendor__town__iexact=town)
        q = (p.get('q') or '').strip().lstrip('#')
        if q:
            qs = qs.filter(Q(order_number__icontains=q) | Q(buyer__phone_number__icontains=q) |
                           Q(receiver_phone__icontains=q) | Q(vendor__shop_name__icontains=q) |
                           Q(buyer__full_name__icontains=q))
        status = p.get('status')
        if status == 'live':
            qs = qs.filter(status__in=('placed', 'accepted', 'preparing', 'dispatched'))
        elif status in ('delivered', 'cancelled', 'rejected'):
            qs = qs.filter(status=status)
        tz = timezone.get_current_timezone()
        for key, op, t in (('from', 'gte', time.min), ('to', 'lte', time.max)):
            raw = p.get(key)
            if raw:
                try:
                    d = datetime.combine(datetime.strptime(raw, '%Y-%m-%d').date(), t, tzinfo=tz)
                    qs = qs.filter(**{f'created_at__{op}': d})
                except ValueError:
                    return Response({'error': 'Dates must look like 2026-12-31.'}, status=400)
        page = Paginator(qs.order_by('-created_at'), PAGE_SIZE).get_page(p.get('page') or 1)
        return Response({
            'orders': [{
                'id': str(o.id), 'order_number': o.order_number, 'status': o.status, 'dp_status': o.dp_status,
                'shop': o.vendor.shop_name, 'town': o.vendor.town, 'buyer': o.buyer.full_name,
                'total': money(o.total_amount), 'payment_mode': o.payment_mode, 'payment_status': o.payment_status,
                'created_at': o.created_at.isoformat(), 'multi_shop': bool(o.multi_checkout_id),
            } for o in page],
            'page': page.number, 'pages': page.paginator.num_pages, 'total': page.paginator.count,
        })


class OrderDetailView(AdminView):
    permission_classes = [AdminPermission.require('orders.view')]

    def get(self, request, order_id):
        o = scoped_orders(request.user).prefetch_related('items__product', 'items__variant').filter(id=order_id).first()
        if not o:
            return Response({'error': 'Not found'}, status=404)
        dp = o.delivery_partner
        refund = Refund.objects.select_related('order__vendor', 'order__buyer').filter(order=o).first()
        history = AuditLog.objects.filter(entity='order', entity_id=str(o.id)).order_by('-id')[:30]
        return Response({
            'id': str(o.id), 'order_number': o.order_number, 'status': o.status, 'dp_status': o.dp_status,
            'created_at': o.created_at.isoformat(), 'updated_at': o.updated_at.isoformat(),
            'stages': [{'label': label, 'at': t.isoformat()} for label, t in (
                ('Placed', o.created_at), ('Accepted by restaurant', o.accepted_at),
                ('Delivery partner assigned', o.partner_assigned_at), ('Food ready', o.food_ready_at), ('Picked up', o.picked_up_at),
                ('Delivered', o.delivered_at), ('Cancelled / rejected', o.closed_at)) if t],
            'shop': {'id': str(o.vendor_id), 'name': o.vendor.shop_name, 'town': o.vendor.town, 'phone': o.vendor.phone_number},
            'buyer': {'name': o.buyer.full_name, 'phone': o.buyer.phone_number or ''},
            'receiver_phone': o.receiver_phone, 'address': o.delivery_address, 'instructions': o.instructions or '',
            'location': {'lat': o.delivery_latitude, 'lng': o.delivery_longitude} if o.delivery_latitude else None,
            'partner': dp and {'name': dp.full_name, 'phone': dp.phone_number or ''},
            'pickup_check': o.get_pickup_check_display() if o.pickup_check else '',
            'can_manage_partner': request.user.can('orders.manage'),
            'items': [{
                'name': i.product.name + (f' ({i.variant.name})' if i.variant else ''), 'quantity': i.quantity,
                'price': money(i.price), 'line_total': money(i.price * i.quantity),
                'extras': [c.get('label') or c.get('name') or '' for c in (i.customisation or []) if isinstance(c, dict)],
            } for i in o.items.all()],
            'money': {'subtotal': money(o.subtotal), 'delivery_fee': money(o.delivery_fee),
                      'platform_fee': money(o.platform_fee), 'total': money(o.total_amount),
                      'payment_mode': o.payment_mode, 'payment_status': o.payment_status,
                      'razorpay_payment_id': o.razorpay_payment_id or ''},
            'refund': refund and refund_json(refund, request.user),
            'multi_shop': multi_shop_json(o, scoped_orders(request.user), lambda r: {
                'stage': refund_stage(r), 'amount': refund_json(r)['amount']}),
            'notes': [{'id': n.id, 'text': n.text, 'escalated': n.escalated, 'by': n.author.full_name,
                       'at': n.created_at.isoformat()} for n in o.admin_notes.select_related('author')[:50]],
            'history': [{'at': h.created_at.isoformat(), 'by': h.actor_email, 'action': h.action, 'reason': h.reason}
                        for h in history],
        })


class OrderNoteView(AdminView):
    permission_classes = [AdminPermission.require('orders.view')]

    def post(self, request, order_id):
        o = scoped_orders(request.user).filter(id=order_id).first()
        if not o:
            return Response({'error': 'Not found'}, status=404)
        text = (request.data.get('text') or '').strip()
        if not text:
            return Response({'error': 'Write a note first.'}, status=400)
        if len(text) > 2000:
            return Response({'error': 'Keep the note under 2000 characters.'}, status=400)
        escalated = bool(request.data.get('escalate'))
        note = OrderNote.objects.create(order=o, author=request.user, text=text, escalated=escalated)
        audit(request, 'order_escalated' if escalated else 'order_note', entity='order', entity_id=o.id,
              after={'order': o.order_number}, reason=text[:500])
        return Response({'id': note.id}, status=201)


# ── refunds ─────────────────────────────────────────────────────────────────

def scoped_refunds(admin):
    qs = Refund.objects.select_related('order__vendor', 'order__buyer', 'admin_decision__recommended_by',
                                       'admin_decision__decided_by', 'admin_decision__paid_by')
    towns = allowed_towns(admin)
    return qs if towns is None else qs.filter(town_q('order__vendor__town', towns))


class RefundsView(AdminView):
    permission_classes = [AdminPermission.require('orders.view')]

    def get(self, request):
        rows = list(scoped_refunds(request.user).order_by('-requested_at')[:500])
        stage = request.query_params.get('stage')
        counts = {}
        for r in rows:
            s = refund_stage(r)
            counts[s] = counts.get(s, 0) + 1
        if stage:
            rows = [r for r in rows if refund_stage(r) == stage]
        return Response({'refunds': [refund_json(r, request.user) for r in rows[:100]], 'counts': counts,
                         'my_limit': None if limit_for(request.user) is None else money(limit_for(request.user))})


class RefundActionView(AdminView):
    permission_classes = [AdminPermission.require('orders.view')]

    def post(self, request, refund_id, action):
        me = request.user
        reason = (request.data.get('reason') or '').strip()
        if action not in ('approve', 'reject', 'recommend', 'mark-paid'):
            return Response({'error': 'Unknown action'}, status=400)
        if action != 'mark-paid' and len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)

        with transaction.atomic():
            r = scoped_refunds(me).select_for_update(of=('self',)).filter(id=refund_id).first()
            if not r:
                return Response({'error': 'Not found'}, status=404)
            if r.processing_state != 'not_started':
                return Response({'error': 'This is an automatic refund for a cancelled order. It is handled by the payment system.'}, status=400)
            stage = refund_stage(r)
            d = getattr(r, 'admin_decision', None)
            order = r.order
            now = timezone.now()

            if action == 'recommend':
                if stage != 'waiting_decision':
                    return Response({'error': 'This refund has already moved on.'}, status=400)
                amount, err = parse_amount(request.data.get('amount'), order)
                if err:
                    return Response({'error': err}, status=400)
                d = RefundDecision.objects.create(refund=r, stage='recommended', amount=amount, recommended_by=me,
                                                  recommended_at=now, recommend_reason=reason)
                audit(request, 'refund_recommended', entity='refund', entity_id=r.id, reason=reason,
                      after={'order': order.order_number, 'amount': str(amount)})
                return Response({'ok': True, 'stage': refund_stage(r)})

            if action in ('approve', 'reject'):
                if not me.can('refunds.approve'):
                    return Response({'error': 'Your role cannot approve or reject refunds.'}, status=403)
                if stage not in ('waiting_decision', 'higher_approval'):
                    return Response({'error': 'This refund has already been decided.'}, status=400)
                if d and d.recommended_by_id == me.id:
                    return Response({'error': 'Another admin must decide a refund you sent for approval.'}, status=403)
                if action == 'approve':
                    if d:
                        amount = d.amount
                    else:
                        amount, err = parse_amount(request.data.get('amount'), order)
                        if err:
                            return Response({'error': err}, status=400)
                    if not within_limit(me, amount):
                        return Response({'error': f'₹{amount} is above your approval limit (₹{limit_for(me)}). '
                                                  'Send it for higher approval instead.'}, status=403)
                else:
                    amount = d.amount if d else order.total_amount
                if d is None:
                    d = RefundDecision(refund=r, amount=amount)
                d.stage = 'approved' if action == 'approve' else 'rejected'
                d.decided_by, d.decided_at, d.decision_reason = me, now, reason
                d.save()
                r.status = 'approved' if action == 'approve' else 'rejected'
                r.admin_note = reason
                r.save(update_fields=['status', 'admin_note', 'updated_at'])
                notify_buyer_refund(r, 'approved' if action == 'approve' else 'not_approved')
                audit(request, 'refund_approved' if action == 'approve' else 'refund_rejected', entity='refund',
                      entity_id=r.id, reason=reason, after={'order': order.order_number, 'amount': str(amount)})
                return Response({'ok': True, 'stage': refund_stage(r)})

            # mark-paid
            if not me.can('finance.manage'):
                return Response({'error': 'Only Finance can mark refunds as paid.'}, status=403)
            if stage != 'waiting_payment':
                return Response({'error': 'Only an approved refund can be marked as paid.'}, status=400)
            ref = (request.data.get('reference') or '').strip()
            if len(ref) < 4:
                return Response({'error': 'Enter the Razorpay refund ID or UPI reference.'}, status=400)
            d.stage, d.paid_by, d.paid_at, d.paid_reference = 'paid', me, now, ref[:100]
            d.save()
            r.status, r.completed_at = 'processed', now
            r.save(update_fields=['status', 'completed_at', 'updated_at'])
            if order.status == 'delivered':      # Phase 2: credit note + ledger, behind LEDGER_ENABLED
                from ledger.engine import credit_note, safe
                safe(credit_note, order, d.amount, f'refund:{r.id}')
            notify_buyer_refund(r, 'paid')
            audit(request, 'refund_paid', entity='refund', entity_id=r.id, reason=f'Reference {ref[:100]}',
                  after={'order': order.order_number, 'amount': str(d.amount), 'reference': ref[:100]})
            return Response({'ok': True, 'stage': refund_stage(r)})


# ── settings: refund limits (Super Admin only) ──────────────────────────────

class RefundLimitsView(AdminView):
    def get(self, request):
        roles = [r for r in AdminRole.objects.all() if r.key != AdminRole.SUPER_ADMIN and r.allows('refunds.approve')]
        limits = refund_limits()
        return Response({'limits': [{'role': r.key, 'name': r.name, 'limit': limits.get(r.key, 0)} for r in roles],
                         'editable': request.user.is_super_admin})

    def put(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can change refund limits.'}, status=403)
        allowed = {r.key for r in AdminRole.objects.all() if r.key != AdminRole.SUPER_ADMIN and r.allows('refunds.approve')}
        new = {}
        for key, val in (request.data.get('limits') or {}).items():
            if key not in allowed:
                return Response({'error': f'Unknown role: {key}'}, status=400)
            try:
                n = int(val)
            except (TypeError, ValueError):
                return Response({'error': 'Limits must be whole rupees.'}, status=400)
            if not 0 <= n <= 100000:
                return Response({'error': 'Limits must be between ₹0 and ₹1,00,000.'}, status=400)
            new[key] = n
        before = refund_limits()
        AdminSetting.objects.update_or_create(key=REFUND_LIMITS_KEY, defaults={'value': {**before, **new},
                                                                                 'updated_by': request.user})
        audit(request, 'refund_limits_changed', entity='setting', entity_id=REFUND_LIMITS_KEY,
              before=before, after={**before, **new}, reason=(request.data.get('reason') or '').strip())
        return Response({'ok': True})
