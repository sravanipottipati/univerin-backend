from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.test_dashboard import API, signed_in
from billing.models import PartnerEarning
from billing.statement import statement_pdf
from orders.models import Order
from users.models import User
from vendors.models import Vendor


@override_settings(DEBUG=False)
class StatementTests(TestCase):
    def setUp(self):
        buyer = User.objects.create(full_name='B', phone_number='9960000001', user_type='buyer')
        self.owner = User.objects.create(full_name='O', phone_number='9960000002', user_type='vendor')
        self.dp = User.objects.create(full_name='Ravi', phone_number='9960000003', user_type='delivery_partner', town='Kodur')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='Kodur Meals', category='restaurant', phone_number='9', address='x',
                                          town='Kodur', bank_account_number='123456789012', bank_ifsc_code='SBIN0001')
        yday = timezone.now() - timedelta(days=1)
        for mode in ('cod', 'online'):
            o = Order.objects.create(buyer=buyer, vendor=self.shop, total_amount=Decimal('200'), subtotal=Decimal('150'),
                                     commission_amount=Decimal('15'), delivery_fee=Decimal('25'), status='delivered',
                                     dp_status='delivered', delivery_address='x', payment_mode=mode, delivery_partner=self.dp)
            Order.objects.filter(pk=o.pk).update(delivered_at=yday)
        self.day = timezone.localdate() - timedelta(days=1)
        self.c = signed_in('super_admin', scope_all=True)
        self.h = {'HTTP_X_ADMIN_CSRF': self.c.get(API + 'auth/me/').data['csrf']}

    def run_kind(self, kind, approve=True):
        r = self.c.post(API + 'settlements/', {'kind': kind, 'from': str(self.day), 'to': str(self.day)}, format='json', **self.h)
        sid = r.data['settlement']['id']
        if approve:
            self.c.post(API + f'settlements/{sid}/approve/', format='json', **self.h)
        return sid, r.data['settlement']['lines'][0]['id']

    def test_restaurant_statement(self):
        sid, lid = self.run_kind('restaurant', approve=False)
        seller = APIClient(); seller.force_authenticate(self.owner)
        self.assertEqual(seller.get(f'/api/wallet/statement/{lid}/').status_code, 404)         # draft: not for the seller
        r = self.c.get(API + f'settlements/{sid}/lines/{lid}/statement/')
        self.assertEqual((r.status_code, r['Content-Type']), (200, 'application/pdf'))
        self.c.post(API + f'settlements/{sid}/approve/', format='json', **self.h)
        r = seller.get(f'/api/wallet/statement/{lid}/')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))
        other = User.objects.create(full_name='X', phone_number='9960000009', user_type='vendor')
        Vendor.objects.create(user=other, shop_name='Other', category='restaurant', phone_number='9', address='x', town='Kodur')
        x = APIClient(); x.force_authenticate(other)
        self.assertEqual(x.get(f'/api/wallet/statement/{lid}/').status_code, 404)              # not their shop

    def test_partner_statement(self):
        sid, lid = self.run_kind('partner')
        app = APIClient(); app.force_authenticate(self.dp)
        r = app.get(f'/api/statement/{lid}/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(app.get('/api/dp/earnings/').data['payouts'][0]['id'], lid)
        from billing.models import SettlementLine
        self.assertTrue(statement_pdf(SettlementLine.objects.get(id=lid)).startswith(b'%PDF'))
        seller = APIClient(); seller.force_authenticate(self.owner)
        self.assertEqual(seller.get(f'/api/statement/{lid}/').status_code, 404)
