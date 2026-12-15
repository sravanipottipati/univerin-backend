"""Bills for new-billing orders: Model A / Model B figures and the Provisional mark (13 Dec 2026)."""
import uuid
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from reportlab import rl_config
from rest_framework.test import APIClient

from billing.models import PricingConfig
from users.models import User
from vendors.models import Product, Vendor


def text(resp):
    assert resp.status_code == 200, getattr(resp, 'data', resp.status_code)
    body = b''.join(resp.streaming_content) if getattr(resp, 'streaming', False) else resp.content
    assert body.startswith(b'%PDF')
    return body.decode('latin-1')


@override_settings(BILLING_V2_ENABLED=True)
class NewBillTests(TestCase):
    def setUp(self):
        self._comp = rl_config.pageCompression
        rl_config.pageCompression = 0            # so the test can read the PDF text
        self.buyer = User.objects.create(full_name='Buyer', phone_number='9890000001', user_type='buyer')
        self.owner_a = User.objects.create(full_name='A', phone_number='9890000002', user_type='vendor')
        self.owner_b = User.objects.create(full_name='B', phone_number='9890000003', user_type='vendor')
        kw = dict(category='restaurant', phone_number='9', address='Main road', town='Kodur', status='approved',
                  bank_account_number='1234567890', bank_ifsc_code='TEST0001234', latitude=D('17.3850'), longitude=D('78.4867'))
        self.shop_a = Vendor.objects.create(user=self.owner_a, shop_name='Margin Meals', pricing_model='A', **kw)
        self.shop_b = Vendor.objects.create(user=self.owner_b, shop_name='Commission Cafe', **kw)
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def tearDown(self):
        rl_config.pageCompression = self._comp

    def place(self, shop):
        dish = Product.objects.create(vendor=shop, name='Biryani', price=D('180'), gst_percentage=D('5'), gst_pricing_mode='exclusive')
        with patch('orders.views.create_notification'):
            r = self.c.post('/api/orders/place/', {
                'vendor_id': str(shop.pk), 'client_request_id': str(uuid.uuid4()), 'delivery_address': 'Home',
                'delivery_latitude': 17.392, 'delivery_longitude': 78.4867, 'payment_mode': 'cod',
                'items': [{'product_id': str(dish.pk), 'quantity': 1}]}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        from orders.models import Order
        return Order.objects.filter(vendor=shop).latest('created_at')

    def test_model_a_buyer_bill_and_payout_advice(self):
        o = self.place(self.shop_a)
        bill = text(self.c.get(f'/api/invoices/buyer/{o.id}/'))
        self.assertIn('PROVISIONAL', bill)
        self.assertIn('Rs.225.00', bill)                     # the buyer's food price
        self.assertIn('Rs.269.05', bill)                     # total from the saved breakdown
        seller = APIClient(); seller.force_authenticate(self.owner_a)
        adv = text(seller.get(f'/api/invoices/commission/{o.id}/'))
        self.assertIn('PAYOUT ADVICE', adv)
        self.assertNotIn('COMMISSION INVOICE', adv)          # no commission in Model A
        self.assertIn('Rs.180.00', adv)

    def test_model_b_commission_invoice(self):
        o = self.place(self.shop_b)
        seller = APIClient(); seller.force_authenticate(self.owner_b)
        inv = text(seller.get(f'/api/invoices/commission/{o.id}/'))
        self.assertIn('COMMISSION INVOICE \\(PROVISIONAL\\)', inv)
        self.assertIn('Rs.18.00', inv)                       # commission
        self.assertIn('Rs.140.76', inv)                      # what the restaurant receives
        self.assertIn('CGST @ 9% on commission', inv)

    def test_ca_reference_removes_provisional(self):
        PricingConfig.objects.create(version='ca-ok', effective_from=__import__('django.utils.timezone', fromlist=['now']).now() - timedelta(minutes=1),
                                     is_approved=True, legal_reference='CA letter 14 Dec 2026')
        o = self.place(self.shop_b)
        bill = text(self.c.get(f'/api/invoices/buyer/{o.id}/'))
        self.assertNotIn('PROVISIONAL', bill)
        self.assertIn('TAX INVOICE', bill)

    def test_weekly_statement_lists_both_models(self):
        from django.utils import timezone
        from orders.models import Order
        a, b = self.place(self.shop_a), self.place(self.shop_b)
        last_week = timezone.now() - timedelta(days=7)
        Order.objects.filter(pk__in=[a.pk, b.pk]).update(status='delivered', created_at=last_week, delivered_at=last_week)
        seller = APIClient(); seller.force_authenticate(self.owner_a)
        st = text(seller.get('/api/invoices/settlement/'))
        self.assertIn('SETTLEMENT STATEMENT', st)
        self.assertIn('Rs.180.00', st)


from django.test import override_settings as _ov


@_ov(DEBUG=False)
class CaReferenceSettingTests(TestCase):
    def test_super_admin_saves_ca_reference_and_model_a_rates_carry_over(self):
        from adminpanel.test_dashboard import API, signed_in
        from billing.config import active_config
        c = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        self.assertFalse(c.get(API + 'settings/gst/').data['ca_confirmed'])
        r = c.put(API + 'settings/gst/', {'ca_reference': 'CA letter 16 Dec 2026', 'reason': 'CA confirmed the rates'}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['ca_confirmed'])
        cfg = active_config()
        self.assertEqual((cfg.legal_reference, cfg.margin_rate, cfg.allocation_rate), ('CA letter 16 Dec 2026', D('25'), D('10')))
