import uuid
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import OrderPricingBreakdown
from orders.models import Order
from users.models import User
from vendors.models import Product, Vendor

from .models import CouponRedemption, RestaurantCoupon

SHOP = (D('17.3850'), D('78.4867'))
BUYER = (17.412, 78.4867)


@override_settings(BILLING_V2_ENABLED=True)
class OnlineCouponTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000401', user_type='buyer')
        seller = User.objects.create(full_name='S', phone_number='9000000402', user_type='vendor')
        self.vendor = Vendor.objects.create(
            user=seller, shop_name='Coupon Shop', category='restaurant', phone_number='9', address='Shop', town='Town',
            status='approved', bank_account_number='1234567890', bank_ifsc_code='TEST0001234', latitude=SHOP[0], longitude=SHOP[1])
        self.meal = Product.objects.create(vendor=self.vendor, name='Meal', price=D('300.00'), gst_percentage=D('5'),
                                           gst_pricing_mode='exclusive')
        now = timezone.now()
        self.c10 = RestaurantCoupon.objects.create(vendor=self.vendor, name='Ten', code='TEN', discount_type='percent',
                                                   discount_value=D('10'), channel='online', starts_at=now - timedelta(days=1),
                                                   ends_at=now + timedelta(days=5), status='active')
        self.flat50 = RestaurantCoupon.objects.create(vendor=self.vendor, name='Fifty', code='FIFTY', discount_type='flat',
                                                      discount_value=D('50'), min_bill=D('250'), channel='both',
                                                      starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5), status='active')
        RestaurantCoupon.objects.create(vendor=self.vendor, name='Dine only', code='DINE', discount_type='flat',
                                        discount_value=D('80'), channel='dine_in', starts_at=now - timedelta(days=1),
                                        ends_at=now + timedelta(days=5), status='active')
        self.client = APIClient(); self.client.force_authenticate(self.buyer)

    def quote(self, **kw):
        body = {'vendor_id': str(self.vendor.pk), 'items': [{'product_id': str(self.meal.pk), 'quantity': 1}],
                'delivery_latitude': BUYER[0], 'delivery_longitude': BUYER[1], **kw}
        return self.client.post('/api/billing/quote/', body, format='json').data

    def test_auto_applies_best_and_lists_online_only(self):
        q = self.quote()
        self.assertEqual(q['coupon']['code'], 'FIFTY')                    # ₹50 beats 10% of ₹300
        self.assertEqual(sorted(c['code'] for c in q['available_coupons']), ['FIFTY', 'TEN'])   # dine-in only hidden
        b = q['breakdown']
        self.assertEqual(D(b['restaurant_discount']), D('50.00'))
        self.assertEqual(D(b['food_taxable_value']), D('250.00'))         # GST and commission on the discounted value
        none = self.quote(coupon_code='')
        self.assertIsNone(none['coupon'])
        self.assertEqual(D(none['breakdown']['customer_total']) - D(b['customer_total']), D('52.75'))  # 50 + 5% food GST + 0.25 less delivery GST (10% share falls by 5)
        bad = self.quote(coupon_code='DINE')
        self.assertIn('dining in', bad['coupon_error'])

    @patch('orders.views.create_notification')
    def test_order_records_and_cancel_releases(self, _n):
        res = self.client.post('/api/orders/place/', {
            'vendor_id': str(self.vendor.pk), 'client_request_id': str(uuid.uuid4()), 'delivery_address': 'A',
            'delivery_latitude': BUYER[0], 'delivery_longitude': BUYER[1], 'payment_mode': 'cod',
            'items': [{'product_id': str(self.meal.pk), 'quantity': 1}], 'coupon_code': 'TEN'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get()
        r = CouponRedemption.objects.get()
        self.assertEqual((r.order_id, r.channel, r.discount_amount), (order.id, 'online', D('30.00')))
        self.assertEqual(OrderPricingBreakdown.objects.get().restaurant_discount, D('30.00'))
        # Per-customer limit (1): the same coupon is refused now.
        self.assertIn('already used', self.quote(coupon_code='TEN')['coupon_error'])
        order.status = 'cancelled'
        order.save(update_fields=['status'])
        r.refresh_from_db()
        self.assertIsNotNone(r.reversed_at)
        self.assertIsNone(self.quote(coupon_code='TEN')['coupon_error'])   # usable again

    @override_settings(BILLING_V2_ENABLED=False)
    def test_current_billing_refuses_coupons(self):
        from orders.checkout_pricing import calculate_checkout_total
        with self.assertRaises(ValueError):
            calculate_checkout_total(self.vendor, [{'product_id': str(self.meal.pk), 'quantity': 1}], BUYER[0], BUYER[1],
                                     user=self.buyer, coupon_code='TEN')
