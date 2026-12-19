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
        cake = self.cake = Product.objects.create(vendor=self.shop, name='Choco Lava Cake', price=Decimal('69'), category='Cakes')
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

    # ── the cart's bill and the order's bill ──
    def rates(self):
        return self.client.get('/api/orders/cart/').data['items'][0]['vendor_billing']

    def test_cart_gets_food_gst_and_platform_fee_only_with_new_billing(self):
        self.assertIsNone(self.rates())
        with override_settings(BILLING_V2_ENABLED=True):
            self.assertEqual(self.rates(), {'food_gst': '5', 'platform_fee': '11.80'})

    def test_cart_total_and_checkout_agree(self):
        """Cart: food + GST on food + platform fee. Checkout adds only the delivery."""
        with override_settings(BILLING_V2_ENABLED=True):
            rates = self.rates()
            bill = self.client.post('/api/billing/quote/', {
                'vendor_id': str(self.shop.id), 'items': [{'product_id': str(self.cake.id), 'quantity': 1}],
                'delivery_latitude': 14.195, 'delivery_longitude': 79.165}, format='json').data['breakdown']
        cart = Decimal('69') + Decimal('69') * Decimal(rates['food_gst']) / 100 + Decimal(rates['platform_fee'])
        delivery = Decimal(bill['customer_delivery_fee']) + Decimal(bill['delivery_gst'])
        self.assertEqual(cart + delivery, Decimal(bill['customer_total']))
        self.assertFalse(bill['free_delivery'])

    def test_order_page_shows_the_saved_bill_and_old_orders_have_none(self):
        from billing.checkout import BILL_LINES, checkout_v2, save_for_order
        from orders.models import Order
        with override_settings(BILLING_V2_ENABLED=True):
            result = checkout_v2(self.shop, [{'product_id': str(self.cake.id), 'quantity': 1}], 14.195, 79.165, buyer=self.buyer)
        order = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=result['total'], subtotal=result['subtotal'],
                                     delivery_address='x', payment_mode='online')
        self.assertIsNone(self.client.get(f'/api/orders/{order.id}/').data['bill'])
        save_for_order(order, result['billing'])
        bill = self.client.get(f'/api/orders/{order.id}/').data['bill']
        self.assertEqual(Decimal(bill['customer_total']), Decimal(order.total_amount))
        v = {k: Decimal(bill[k]) for k in BILL_LINES}
        self.assertEqual(v['food_value'] - v['restaurant_discount'] - v['univerin_discount'] + v['restaurant_gst'] + v['customer_delivery_fee']
                         + v['delivery_gst'] + v['platform_fee'] + v['platform_gst'], v['customer_total'])
        self.assertEqual(bill['gst_rates']['delivery'], '5')
        self.assertNotIn('commission', bill)

    def test_registration_shows_the_terms_in_use(self):
        get = lambda: self.client.get('/api/billing/terms/').data
        self.assertEqual((get()['commission'], get()['delivery_share']), ('20', '0'))
        with override_settings(BILLING_V2_ENABLED=True):
            self.assertEqual(get(), {'new': True, 'model': 'A', 'margin': '25', 'commission': '0', 'delivery_share': '0', 'free_delivery_above': '350'})

    def test_admin_sees_the_limit_customers_get(self):
        from adminpanel.restaurants import free_delivery_above
        self.assertEqual(free_delivery_above(self.shop), Decimal('499'))
        with override_settings(BILLING_V2_ENABLED=True):
            self.assertEqual(free_delivery_above(self.shop), 350.0)
