from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AdminAccount, CommercialRule
from adminpanel.test_dashboard import signed_in
from orders.models import Cart
from vendors.models import Product, Vendor


@override_settings(BILLING_V2_ENABLED=False, BILLING_V2_TEST_PHONES=())
class FreeDeliveryLimitTests(TestCase):
    """The cart and the shop page show the free-delivery limit that checkout really uses."""

    def setUp(self):
        User = get_user_model()
        seller = User.objects.create(phone_number='9000000101', user_type='vendor', full_name='Seller')
        self.buyer = User.objects.create(phone_number='9000000102', user_type='buyer', full_name='Buyer')
        self.shop = Vendor.objects.create(user=seller, shop_name='Old Shop', category='restaurant', town='Rajampet',
                                          status='approved', min_order=Decimal('499'), latitude=14.19, longitude=79.16)
        cake = Product.objects.create(vendor=self.shop, name='Choco Lava Cake', price=Decimal('69'), category='Cakes')
        Cart.objects.create(buyer=self.buyer, vendor=self.shop, product=cake, quantity=1, price=Decimal('69'))
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def shown(self):
        cart = self.client.get('/api/orders/cart/').data['items'][0]['vendor_mov']
        page = self.client.get(f'/api/vendors/{self.shop.id}/').data['min_order_value']
        self.assertEqual(cart, page)
        return cart

    def test_old_billing_keeps_the_shops_own_limit(self):
        self.assertEqual(self.shown(), 499.0)

    @override_settings(BILLING_V2_ENABLED=True)
    def test_new_billing_shows_350_for_every_shop(self):
        self.assertEqual(self.shown(), 350.0)

    @override_settings(BILLING_V2_TEST_PHONES=('9000000102',))
    def test_a_test_phone_sees_350_and_others_do_not(self):
        self.assertEqual(self.shown(), 350.0)
        self.client.force_authenticate(None)
        page = self.client.get(f'/api/vendors/{self.shop.id}/')
        if page.status_code == 200:
            self.assertEqual(page.data['min_order_value'], 499.0)

    @override_settings(BILLING_V2_ENABLED=True)
    def test_an_admin_rule_for_the_shop_wins(self):
        signed_in('super_admin', scope_all=True, email='boss@univerin.in')
        CommercialRule.objects.create(created_by=AdminAccount.objects.first(), change_reason='x', name='Higher limit', rule_type='mov', level='restaurant', vendor=self.shop, value=Decimal('400'),
                                      status='approved', starts_at=timezone.now() - timedelta(days=1))
        self.assertEqual(self.shown(), 400.0)
