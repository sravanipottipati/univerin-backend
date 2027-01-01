"""Buyer management (founder's document, section 13).

Profile, orders, spending, refunds, support notes, and putting an account on
hold (no new orders; the buyer can still sign in, see orders and delete the
account). Buyers are in an admin's area if they live in one of its towns or
ordered from a restaurant there.
"""
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, DecimalField, Exists, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from rest_framework.response import Response

from orders.models import Order, Refund
from orders.refund_status import buyer_refund_status
from users.models import User

from .auth import AdminPermission, audit
from .dashboard import FAILED_STATUSES, allowed_towns, money, town_q
from .models import BuyerHold, BuyerNote
from .views import AdminView

PAGE_SIZE = 30
MONEY = DecimalField(max_digits=14, decimal_places=2)


def scoped_buyers(admin):
    qs = User.objects.filter(user_type='buyer', is_deleted=False)
    towns = allowed_towns(admin)
    if towns is not None:
        in_area = Order.objects.filter(buyer_id=OuterRef('pk')).filter(town_q('vendor__town', towns))
        qs = qs.filter(town_q('town', towns) | Q(Exists(in_area)))
    return qs


def with_stats(qs):
    real = Order.objects.filter(Q(payment_mode='cod') | Q(payment_status='paid'))
    return qs.annotate(
        order_count=Coalesce(Subquery(real.filter(buyer_id=OuterRef('pk')).order_by().values('buyer_id')
                                      .annotate(n=Count('id')).values('n')[:1]), Value(0)),
        spent=Coalesce(Subquery(real.filter(buyer_id=OuterRef('pk')).exclude(status__in=FAILED_STATUSES)
                                .order_by().values('buyer_id').annotate(s=Sum('total_amount')).values('s')[:1],
                                output_field=MONEY), Value(0), output_field=MONEY),
        refund_count=Coalesce(Subquery(Refund.objects.filter(order__buyer_id=OuterRef('pk')).order_by()
                                       .values('order__buyer_id').annotate(n=Count('id')).values('n')[:1]), Value(0)),
        on_hold=Exists(BuyerHold.objects.filter(user_id=OuterRef('pk'))),
    )


def row(u):
    return {'id': str(u.id), 'name': u.full_name, 'phone': u.phone_number or '', 'email': u.email or '',
            'town': u.town or '', 'joined': u.created_at.isoformat(), 'active': u.is_active,
            'on_hold': u.on_hold, 'orders': u.order_count, 'spent': money(u.spent), 'refunds': u.refund_count}


class BuyersView(AdminView):
    permission_classes = [AdminPermission.require('buyers.view')]

    def get(self, request):
        p = request.query_params
        qs = scoped_buyers(request.user)
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(full_name__icontains=q) | Q(phone_number__icontains=q) | Q(email__icontains=q))
        qs = with_stats(qs)
        if p.get('state') == 'on_hold':
            qs = qs.filter(on_hold=True)
        elif p.get('state') == 'refunds':
            qs = qs.filter(refund_count__gt=0)
        sort = {'spent': '-spent', 'orders': '-order_count', 'refunds': '-refund_count'}.get(p.get('sort'), '-created_at')
        page = Paginator(qs.order_by(sort, 'id'), PAGE_SIZE).get_page(p.get('page') or 1)
        return Response({'buyers': [row(u) for u in page], 'page': page.number,
                         'pages': page.paginator.num_pages, 'total': page.paginator.count})


class BuyerDetailView(AdminView):
    permission_classes = [AdminPermission.require('buyers.view')]

    def get(self, request, buyer_id):
        u = with_stats(scoped_buyers(request.user)).filter(id=buyer_id).first()
        if not u:
            return Response({'error': 'Not found'}, status=404)
        orders = (Order.objects.filter(buyer=u).select_related('vendor', 'refund__admin_decision')
                  .order_by('-created_at')[:20])
        statuses = dict(Order.objects.filter(buyer=u).values_list('status').annotate(n=Count('id')))
        hold = BuyerHold.objects.select_related('created_by').filter(user=u).first()
        refunds = Refund.objects.filter(order__buyer=u).select_related('order', 'admin_decision').order_by('-requested_at')[:20]
        data = row(u)
        data.update({
            'status_counts': statuses,
            'hold': hold and {'reason': hold.reason, 'by': hold.created_by.full_name, 'at': hold.created_at.isoformat()},
            'orders_list': [{'id': str(o.id), 'order_number': o.order_number, 'shop': o.vendor.shop_name,
                             'town': o.vendor.town, 'status': o.status, 'total': money(o.total_amount),
                             'created_at': o.created_at.isoformat()} for o in orders],
            'refunds_list': [{'order_number': r.order.order_number, 'reason': r.reason,
                              'stage': (buyer_refund_status(r.order) or {}).get('stage'),
                              'requested_at': r.requested_at.isoformat()} for r in refunds],
            'notes': [{'id': n.id, 'text': n.text, 'by': n.author.full_name, 'at': n.created_at.isoformat()}
                      for n in BuyerNote.objects.filter(user=u).select_related('author')[:50]],
            'can_manage': request.user.can('buyers.manage'),
            'can_delete': request.user.can('buyers.manage') and request.user.role.key == 'super_admin' and not u.is_deleted,
        })
        return Response(data)


class BuyerNoteView(AdminView):
    permission_classes = [AdminPermission.require('buyers.view')]

    def post(self, request, buyer_id):
        u = scoped_buyers(request.user).filter(id=buyer_id).first()
        if not u:
            return Response({'error': 'Not found'}, status=404)
        text = (request.data.get('text') or '').strip()
        if not text or len(text) > 2000:
            return Response({'error': 'Write a note (up to 2000 characters).'}, status=400)
        BuyerNote.objects.create(user=u, author=request.user, text=text)
        audit(request, 'buyer_note', entity='buyer', entity_id=u.id, reason=text[:500])
        return Response({'ok': True}, status=201)


class BuyerHoldView(AdminView):
    permission_classes = [AdminPermission.require('buyers.manage')]

    def post(self, request, buyer_id, action):
        if action == 'delete':
            return self.delete_account(request, buyer_id)
        if action not in ('hold', 'release'):
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        u = scoped_buyers(request.user).filter(id=buyer_id).first()
        if not u:
            return Response({'error': 'Not found'}, status=404)
        with transaction.atomic():
            existing = BuyerHold.objects.select_for_update().filter(user=u).first()
            if action == 'hold':
                if existing:
                    return Response({'error': 'This account is already on hold.'}, status=400)
                BuyerHold.objects.create(user=u, reason=reason, created_by=request.user)
            else:
                if not existing:
                    return Response({'error': 'This account is not on hold.'}, status=400)
                existing.delete()
            audit(request, f'buyer_{action}', entity='buyer', entity_id=u.id, reason=reason,
                  after={'buyer': u.full_name, 'phone': u.phone_number})
        return Response({'ok': True})

    def delete_account(self, request, buyer_id):
        """Founder, 29 Dec 2026: Super Admin deletes a buyer account (e.g. someone who signed up as a
        buyer by mistake and wants to join as a delivery partner). Only buyers with no orders, payments or
        reviews; the phone number becomes free to register again. Cannot be undone."""
        from users.deletion.buyer_erasure import (BuyerErasureNotReadyError, close_buyer_keep_records,
                                                  erase_buyer_personal_data)
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only a Super Admin can delete accounts.'}, status=403)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        u = scoped_buyers(request.user).filter(id=buyer_id, is_deleted=False).first()
        if not u:
            return Response({'error': 'Not found'}, status=404)
        before = {'buyer': u.full_name, 'phone': u.phone_number}
        try:
            with transaction.atomic():
                erase_buyer_personal_data(u)
                audit(request, 'buyer_delete', entity='buyer', entity_id=u.id, reason=reason, after=before)
        except BuyerErasureNotReadyError:
            # Founder, 1 Jan 2027: a buyer with past orders is closed instead; the orders stay for
            # accounts and GST, and the phone number is free to join again (e.g. as a seller).
            try:
                with transaction.atomic():
                    close_buyer_keep_records(u)
                    audit(request, 'buyer_close', entity='buyer', entity_id=u.id, reason=reason, after=before)
            except BuyerErasureNotReadyError as e:
                return Response({'error': f'This account cannot be deleted yet: {e} Try again when it is finished.'}, status=400)
            return Response({'ok': True, 'kept_orders': True})
        return Response({'ok': True})
