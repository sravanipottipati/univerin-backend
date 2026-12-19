"""Restaurants choose Model A / B; admins approve; buyers see Model A prices (13 Dec 2026)."""
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AuditLog
from adminpanel.test_dashboard import API, signed_in
from billing.choice import effective_model
from billing.models import PricingModelRequest
from orders.models import Notification
from users.models import User
from vendors.models import Product, ProductVariant, Vendor


@override_settings(DEBUG=False)
class ModelChoiceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(full_name='Owner', phone_number='9880000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='Kodur Meals', category='restaurant', phone_number='9',
                                          address='x', town='Kodur', status='approved')
        self.seller = APIClient(); self.seller.force_authenticate(self.owner)

    def admin(self, role='super_admin', **kw):
        c = signed_in(role, scope_all=True, **kw)
        return c, {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}

    def test_seller_sees_both_models_and_asks(self):
        d = self.seller.get('/api/billing/my-agreement/').data['model']
        self.assertEqual(d['current'], 'B')
        self.assertEqual((d['models']['A']['example']['buyer_sees'], d['models']['A']['example']['you_get']), ('225.00', '180.00'))
        self.assertEqual(d['models']['B']['example']['you_get'], '140.76')
        self.assertEqual(self.seller.post('/api/billing/my-agreement/model/', {'model': 'A'}, format='json').status_code, 400)  # must accept
        self.assertEqual(self.seller.post('/api/billing/my-agreement/model/', {'model': 'B', 'accept': True}, format='json').status_code, 400)  # already B
        r = self.seller.post('/api/billing/my-agreement/model/', {'model': 'A', 'accept': True}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(self.seller.get('/api/billing/my-agreement/').data['model']['pending']['to'], 'A')

    def test_admin_approves_and_it_starts_next_midnight(self):
        self.seller.post('/api/billing/my-agreement/model/', {'model': 'A', 'accept': True}, format='json')
        req = PricingModelRequest.objects.get()
        c, h = self.admin()
        page = c.get(API + f'restaurants/{self.shop.id}/').data['billing_model']
        self.assertEqual((page['current'], page['pending']['to_model'], page['can_decide']), ('B', 'A', True))
        self.assertEqual(c.post(API + f'model-requests/{req.id}/reject/', {}, format='json', **h).status_code, 400)  # needs reason
        r = c.post(API + f'model-requests/{req.id}/approve/', {}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.shop.refresh_from_db()
        self.assertEqual((self.shop.pricing_model, self.shop.pricing_model_next), ('B', 'A'))
        self.assertEqual(effective_model(self.shop), 'B')                                  # still today
        self.assertEqual(effective_model(self.shop, at=self.shop.pricing_model_from + timedelta(minutes=1)), 'A')
        self.shop.refresh_from_db()
        self.assertEqual((self.shop.pricing_model, self.shop.pricing_model_next), ('A', ''))
        self.assertTrue(Notification.objects.filter(user=self.owner, type='agreement').exists())
        self.assertTrue(AuditLog.objects.filter(action='pricing_model_approve').exists())
        self.assertEqual(c.post(API + f'model-requests/{req.id}/approve/', {}, format='json', **h).status_code, 400)  # decided

    def test_town_admin_outside_town_cannot_decide(self):
        self.seller.post('/api/billing/my-agreement/model/', {'model': 'A', 'accept': True}, format='json')
        req = PricingModelRequest.objects.get()
        c = signed_in('town_admin', email='town@univerin.in', towns=['Rajampet'])
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        self.assertIn(c.post(API + f'model-requests/{req.id}/approve/', {}, format='json', **h).status_code, (403, 404))


class BuyerPriceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(full_name='Owner', phone_number='9880000011', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='Margin', category='restaurant', phone_number='9',
                                          address='x', town='Kodur', status='approved', pricing_model='A')
        self.dish = Product.objects.create(vendor=self.shop, name='Biryani', price=D('180'), mrp=D('200'),
                                           customisations=[{'name': 'Extra', 'type': 'multi', 'required': False,
                                                            'options': [{'name': 'Raita', 'price': 20}]}])
        ProductVariant.objects.create(product=self.dish, name='Full', price=D('300'), mrp=D('320'))
        self.buyer = User.objects.create(full_name='B', phone_number='9880000012', user_type='buyer')

    def menu(self, user):
        c = APIClient()
        if user:
            c.force_authenticate(user)
        return c.get(f'/api/vendors/{self.shop.id}/products/').data['products'][0]

    @override_settings(BILLING_V2_ENABLED=True)
    def test_buyer_sees_margin_prices_owner_sees_own(self):
        p = self.menu(self.buyer)
        self.assertEqual((p['price'], p['mrp'], p['variants'][0]['price']), ('225.00', '250.00', '375.00'))
        self.assertEqual(p['customisations'][0]['options'][0]['price'], 25.0)
        mine = self.menu(self.owner)
        self.assertEqual(D(mine['price']), D('180'))
        shop = APIClient(); shop.force_authenticate(self.buyer)
        self.assertEqual(shop.get(f'/api/vendors/{self.shop.id}/').data['products'][0]['price'], '225.00')

    @override_settings(BILLING_V2_ENABLED=False, BILLING_V2_TEST_PHONES=())
    def test_old_billing_shows_seller_prices(self):
        self.assertEqual(D(self.menu(self.buyer)['price']), D('180'))        # matches what old checkout charges


class NewShopModelTests(TestCase):
    """Founder, 19 Dec 2026: a shop that registers now starts on Model A; shops already here keep theirs."""

    def test_a_new_shop_starts_on_model_a_and_old_shops_do_not_change(self):
        from types import SimpleNamespace
        from users.models import User
        from vendors.models import Vendor
        from vendors.serializers import VendorRegisterSerializer
        old = Vendor.objects.create(user=User.objects.create(phone_number='9811111101', user_type='vendor', full_name='Old'),
                                    shop_name='Old', category='restaurant', phone_number='9', address='x', town='Rajampet')
        user = User.objects.create(phone_number='9811111102', user_type='vendor', full_name='New')
        new = VendorRegisterSerializer(context={'request': SimpleNamespace(user=user)}).create(
            {'shop_name': 'New', 'category': 'restaurant', 'phone_number': '9', 'address': 'x', 'town': 'Rajampet'})
        old.refresh_from_db()
        self.assertEqual((effective_model(new), effective_model(old)), ('A', 'B'))
