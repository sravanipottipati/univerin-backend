from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from billing.models import PartnerEarning, Settlement, SettlementOrder
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class SettlementTests(TestCase):
    def setUp(self):
        buyer = User.objects.create(full_name='B', phone_number='9940000001', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9940000002', user_type='vendor')
        self.dp = User.objects.create(full_name='Ravi', phone_number='9940000003', user_type='delivery_partner', town='Kodur')
        self.shop = Vendor.objects.create(user=owner, shop_name='Kodur Meals', category='restaurant', phone_number='9',
                                          address='x', town='Kodur', bank_account_number='123456789012', bank_ifsc_code='SBIN0001')
        yday = timezone.now() - timedelta(days=1)
        self.orders = []
        for mode in ('cod', 'online'):
            o = Order.objects.create(buyer=buyer, vendor=self.shop, total_amount=Decimal('200'), subtotal=Decimal('150'),
                                     commission_amount=Decimal('15'), delivery_fee=Decimal('25'), status='delivered',
                                     dp_status='delivered', delivery_address='x', payment_mode=mode, delivery_partner=self.dp)
            Order.objects.filter(pk=o.pk).update(delivered_at=yday)
            self.orders.append(o)
        PartnerEarning.objects.create(order=self.orders[1], partner=self.dp, town='Kodur', base_pay=Decimal('29'),
                                      incentive=Decimal('10'), total=Decimal('39'), delivered_at=yday)
        self.day = timezone.localdate() - timedelta(days=1)

    def client_for(self, role='super_admin', **kw):
        c = signed_in(role, scope_all=True, **kw)
        return c, {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}

    def test_restaurant_run_paid_once(self):
        c, h = self.client_for()
        body = {'kind': 'restaurant', 'from': str(self.day), 'to': str(self.day)}
        r = c.post(API + 'settlements/', body, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        line = r.data['settlement']['lines'][0]
        # 2 orders × (150 − 15 − 2.70 GST on commission) = 264.60
        self.assertEqual((line['orders'], line['gross'], line['amount']), (2, '300.00', '264.60'))
        self.assertEqual(line['bank']['account'], '123456789012')      # 30 Dec 2026: Super Admin sees it in full
        self.assertEqual(c.post(API + 'settlements/', body, format='json', **h).status_code, 400)  # nothing left
        sid = r.data['settlement']['id']
        self.assertEqual(c.post(API + f"settlements/{sid}/lines/{line['id']}/paid/", {'reference': 'UTR1234'}, format='json', **h).status_code, 400)  # draft
        c.post(API + f'settlements/{sid}/approve/', format='json', **h)
        self.assertEqual(c.post(API + f"settlements/{sid}/lines/{line['id']}/paid/", {'reference': 'UTR1234'}, format='json', **h).status_code, 200)
        d = c.get(API + f'settlements/{sid}/').data
        self.assertEqual((d['paid'], d['lines_paid']), ('264.60', 1))
        self.assertTrue(AuditLog.objects.filter(action='settlement_line_paid').exists())
        self.assertEqual(c.post(API + f'settlements/{sid}/cancel/', format='json', **h).status_code, 400)  # approved
        from orders.models import Notification
        n = Notification.objects.filter(title__startswith='₹264.60 paid').first()
        self.assertIsNotNone(n)
        self.assertIn('UTR1234', n.message)

    def test_partner_run_nets_cod_cash(self):
        c, h = self.client_for()
        r = c.post(API + 'settlements/', {'kind': 'partner', 'from': str(self.day), 'to': str(self.day)}, format='json', **h)
        line = r.data['settlement']['lines'][0]
        # pay: 25 (older COD order at delivery fee) + 29 + 10 incentive = 64; COD cash held 200 → owes 136
        self.assertEqual((line['gross'], line['deductions'], line['amount']), ('64.00', '200.00', '-136.00'))
        self.assertEqual(r.data['settlement']['to_collect'], '136.00')

    def test_cancel_frees_orders_and_roles(self):
        c, h = self.client_for()
        r = c.post(API + 'settlements/', {'kind': 'restaurant', 'from': str(self.day), 'to': str(self.day)}, format='json', **h)
        sid = r.data['settlement']['id']
        c.post(API + f'settlements/{sid}/cancel/', format='json', **h)
        self.assertEqual(SettlementOrder.objects.count(), 0)
        self.assertEqual(c.post(API + 'settlements/', {'kind': 'restaurant', 'from': str(self.day), 'to': str(self.day)}, format='json', **h).status_code, 200)
        today = c.post(API + 'settlements/', {'kind': 'partner', 'from': str(self.day), 'to': str(timezone.localdate())}, format='json', **h)
        self.assertEqual(today.status_code, 400)  # period must end before today
        sup, hs = self.client_for('support', email='s@univerin.in')
        self.assertEqual(sup.get(API + 'settlements/').status_code, 403)
