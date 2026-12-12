from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from orders.models import Notification, Order
from users.models import User
from vendors.models import Vendor


@patch('orders.push_service.queue_push_notification')
class PayoutTests(TestCase):
    def setUp(self):
        self.u = User.objects.create(full_name='Ravi', phone_number='9880000001', user_type='delivery_partner', town='Kodur')
        self.dp = DeliveryPartner.objects.create(user=self.u, status='approved')
        self.c = APIClient(); self.c.force_authenticate(self.u)

    def test_upi_and_bank_validation_masking_and_notice(self, _p):
        self.assertEqual(self.c.put('/api/dp/payout/', {'method': 'upi', 'upi_id': 'not-an-upi'}, format='json').status_code, 400)
        r = self.c.put('/api/dp/payout/', {'method': 'upi', 'upi_id': '9876543210@ybl'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['payout']['upi_id'], 'XXXXXXX210@ybl')
        self.assertTrue(Notification.objects.filter(user=self.u, title='Payout details changed').exists())
        bad = self.c.put('/api/dp/payout/', {'method': 'bank', 'bank_account_name': 'Ravi K', 'bank_account_number': '123456789012',
                                              'confirm_account_number': '123456789013', 'bank_ifsc': 'SBIN0001234'}, format='json')
        self.assertIn('do not match', bad.data['error'])
        ok = self.c.put('/api/dp/payout/', {'method': 'bank', 'bank_account_name': 'Ravi K', 'bank_account_number': '1234 5678 9012',
                                             'confirm_account_number': '123456789012', 'bank_ifsc': 'sbin0001234'}, format='json')
        self.assertEqual(ok.data['payout']['bank_account_number'], 'XXXXXXXX9012')
        self.assertEqual(ok.data['payout']['bank_ifsc'], 'SBIN0001234')
        self.assertTrue(ok.data['payout']['recently_changed'])

    @override_settings(DEBUG=False)
    def test_settlement_line_has_payout_and_warning(self, _p):
        from adminpanel.test_dashboard import API, signed_in
        self.c.put('/api/dp/payout/', {'method': 'upi', 'upi_id': 'ravi@okaxis'}, format='json')
        owner = User.objects.create(full_name='O', phone_number='9880000002', user_type='vendor')
        buyer = User.objects.create(full_name='B', phone_number='9880000003', user_type='buyer')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur')
        o = Order.objects.create(buyer=buyer, vendor=shop, total_amount=Decimal('100'), delivery_address='x', payment_mode='online',
                                 status='delivered', dp_status='delivered', delivery_partner=self.u, delivery_fee=Decimal('25'))
        Order.objects.filter(pk=o.pk).update(delivered_at=timezone.now() - timedelta(days=1))
        boss = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        day = str(timezone.localdate() - timedelta(days=1))
        line = boss.post(API + 'settlements/', {'kind': 'partner', 'from': day, 'to': day}, format='json', **h).data['settlement']['lines'][0]
        self.assertEqual(line['bank']['method'], 'UPI')
        self.assertIn('48 hours', line['bank']['warning'])
