from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.models import Order, Refund
from users.models import User
from vendors.models import Vendor

from .models import AuditLog, OrderNote
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class OrdersAndRefundsTests(TestCase):
    def setUp(self):
        self.n = 0
        self.buyer = self.user('buyer', 'Ravi Buyer')
        self.nellore = self.shop('Nellore Biryani', 'Nellore')
        self.kavali = self.shop('Kavali Tiffins', 'Kavali')
        self.order = self.make_order(self.nellore, '800', 'delivered')
        self.other = self.make_order(self.kavali, '300', 'delivered')
        self.refund = Refund.objects.create(order=self.order, requested_by=self.buyer, reason='Food was cold', status='requested')
        self.kavali_refund = Refund.objects.create(order=self.other, requested_by=self.buyer, reason='Missing item', status='requested')

    def user(self, kind, name='U'):
        self.n += 1
        return User.objects.create(full_name=name, phone_number=f'92000{self.n:05d}', user_type=kind)

    def shop(self, name, town):
        return Vendor.objects.create(user=self.user('vendor'), shop_name=name, category='restaurant',
                                     phone_number='9200099999', address='x', town=town)

    def make_order(self, vendor, amount, status):
        return Order.objects.create(buyer=self.buyer, vendor=vendor, total_amount=Decimal(amount), status=status,
                                    delivery_address='x', payment_mode='cod')

    def act(self, c, refund, action, **body):
        body.setdefault('reason', 'Checked photos and called buyer')
        return c.post(API + f'refunds/{refund.id}/{action}/', body, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    # orders --------------------------------------------------------------
    def test_order_search_scoped(self):
        c = signed_in('town_admin', towns=['Nellore'])
        d = c.get(API + 'orders/').data
        self.assertEqual([o['order_number'] for o in d['orders']], [self.order.order_number])
        self.assertEqual(c.get(API + f'orders/{self.other.id}/').status_code, 404)
        self.assertEqual(c.get(API + f'orders/?q=%23{self.order.order_number}').data['total'], 1)
        self.assertEqual(c.get(API + 'orders/?q=9200000001').data['total'], 1)  # buyer phone

    def test_order_detail_and_notes(self):
        c = signed_in('support', scope_all=True)
        d = c.get(API + f'orders/{self.order.id}/').data
        self.assertEqual(d['buyer']['name'], 'Ravi Buyer')
        self.assertEqual(d['refund']['stage'], 'waiting_decision')
        r = c.post(API + f'orders/{self.order.id}/notes/', {'text': 'Buyer called, food cold', 'escalate': True},
                   format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 201)
        self.assertTrue(OrderNote.objects.get().escalated)
        self.assertTrue(AuditLog.objects.filter(action='order_escalated').exists())

    # refunds -------------------------------------------------------------
    def test_support_cannot_approve_but_can_recommend(self):
        c = signed_in('support', scope_all=True)
        self.assertEqual(self.act(c, self.refund, 'approve', amount='100').status_code, 403)
        r = self.act(c, self.refund, 'recommend', amount='300')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['stage'], 'higher_approval')

    def test_manager_limit_enforced(self):
        c = signed_in('refunds_manager', scope_all=True)
        r = self.act(c, self.refund, 'approve', amount='600')    # default limit 500
        self.assertEqual(r.status_code, 403)
        self.assertIn('above your approval limit', r.data['error'])
        r = self.act(c, self.refund, 'approve', amount='400')
        self.assertEqual(r.status_code, 200)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, 'approved')
        self.assertEqual(self.refund.admin_decision.amount, Decimal('400.00'))

    def test_amount_cannot_exceed_order(self):
        c = signed_in('super_admin', scope_all=True, email='s@univerin.in')
        r = self.act(c, self.refund, 'approve', amount='900')
        self.assertEqual(r.status_code, 400)

    def test_no_self_approval(self):
        c = signed_in('super_admin', scope_all=True, email='s@univerin.in')
        self.assertEqual(self.act(c, self.refund, 'recommend', amount='700').status_code, 200)
        r = self.act(c, self.refund, 'approve')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Another admin', r.data['error'])

    def test_higher_approval_then_paid(self):
        mgr = signed_in('refunds_manager', scope_all=True, email='m@univerin.in')
        self.assertEqual(self.act(mgr, self.refund, 'recommend', amount='700').status_code, 200)
        self.assertEqual(self.act(mgr, self.refund, 'approve').status_code, 403)  # own recommendation
        boss = signed_in('super_admin', scope_all=True, email='s@univerin.in')
        self.assertEqual(self.act(boss, self.refund, 'approve').status_code, 200)
        self.assertEqual(self.act(boss, self.refund, 'approve').status_code, 400)  # already decided
        fin = signed_in('finance_admin', scope_all=True, email='f@univerin.in')
        self.assertEqual(self.act(fin, self.refund, 'mark-paid', reference='').status_code, 400)
        r = self.act(fin, self.refund, 'mark-paid', reference='rfnd_ABC123')
        self.assertEqual(r.status_code, 200)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, 'processed')
        self.assertEqual(self.refund.admin_decision.paid_reference, 'rfnd_ABC123')
        self.assertTrue(AuditLog.objects.filter(action='refund_paid').exists())

    def test_reject(self):
        c = signed_in('refunds_manager', scope_all=True)
        self.assertEqual(self.act(c, self.refund, 'reject').status_code, 200)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, 'rejected')

    def test_automatic_refunds_left_alone(self):
        self.refund.processing_state = 'reserved'
        self.refund.save()
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.act(c, self.refund, 'approve', amount='100').status_code, 400)

    def test_refund_list_scoped(self):
        c = signed_in('town_admin', towns=['Kavali'])
        d = c.get(API + 'refunds/').data
        self.assertEqual([r['order']['order_number'] for r in d['refunds']], [self.other.order_number])
        self.assertEqual(self.act(c, self.refund, 'recommend', amount='100').status_code, 404)

    def test_limits_only_super_admin(self):
        mgr = signed_in('refunds_manager', scope_all=True, email='m@univerin.in')
        r = mgr.put(API + 'settings/refund-limits/', {'limits': {'refunds_manager': 5000}}, format='json',
                    HTTP_X_ADMIN_CSRF=csrf(mgr))
        self.assertEqual(r.status_code, 403)
        boss = signed_in('super_admin', scope_all=True, email='s@univerin.in')
        r = boss.put(API + 'settings/refund-limits/', {'limits': {'refunds_manager': 1000}}, format='json',
                     HTTP_X_ADMIN_CSRF=csrf(boss))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.act(mgr, self.refund, 'approve', amount='700').status_code, 200)

    def test_needs_sign_in(self):
        self.assertIn(APIClient().get(API + 'orders/').status_code, (401, 403))
