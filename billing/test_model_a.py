"""Model A (UNIVERIN margin) and Model B side by side, from the founder's brief of 13 Dec 2026."""
from dataclasses import replace
from decimal import Decimal as D

from django.test import SimpleTestCase

from billing.engine import (
    DELIVERY_VALUE_FEE_PLUS_CONTRIBUTION, FOOD_GST_ON_SELLER_PRICE, MODEL_A, Discounts, LineItem,
    PricingRules, buyer_unit_price, calculate,
)

A = PricingRules(pricing_model=MODEL_A)
B = PricingRules()


def balances(b):
    return (b.restaurant_settlement + b.restaurant_tds + b.partner_compensation
            + b.gst_liability + b.univerin_revenue) == b.customer_total


class ModelAPrices(SimpleTestCase):
    def test_brief_item_example(self):
        # Seller menu ₹200, offer ₹180 → buyer ₹250 / ₹225.
        self.assertEqual(buyer_unit_price(D('200'), A), D('250.00'))
        self.assertEqual(buyer_unit_price(D('180'), A), D('225.00'))
        self.assertEqual(buyer_unit_price(D('180'), B), D('180.00'))     # Model B: seller price

    def test_brief_order_split(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), A)
        self.assertEqual(b.pricing_model, 'A')
        self.assertEqual((b.seller_food_value, b.food_value), (D('180.00'), D('225.00')))
        self.assertEqual(b.univerin_margin, D('45.00'))          # 25%
        self.assertEqual(b.delivery_allocation, D('18.00'))      # 10%
        self.assertEqual(b.remaining_margin, D('27.00'))         # 15%
        self.assertEqual(b.restaurant_settlement, D('180.00'))   # nothing deducted
        self.assertEqual((b.commission, b.commission_gst, b.delivery_contribution), (D('0'), D('0'), D('0')))
        self.assertEqual(b.restaurant_gst, D('11.25'))           # 5% of ₹225 (setting, CA)
        self.assertEqual(b.customer_delivery_fee, D('20.00'))
        self.assertEqual(b.delivery_gst, D('1.00'))              # fee only by default for Model A
        self.assertEqual(b.customer_total, D('269.05'))
        self.assertEqual(b.partner_compensation, D('38.00'))     # ₹20 fee + ₹18 allocation
        self.assertEqual(b.univerin_revenue, D('37.00'))         # ₹27 margin + ₹10 platform fee
        self.assertTrue(balances(b))

    def test_pdf_example_with_fee_plus_allocation(self):
        rules = replace(A, modela_delivery_value_method=DELIVERY_VALUE_FEE_PLUS_CONTRIBUTION)
        b = calculate([LineItem(D('180'), 1)], D('1.5'), rules)
        self.assertEqual((b.delivery_gst, b.customer_total), (D('1.90'), D('269.95')))
        self.assertTrue(balances(b))

    def test_food_gst_on_seller_price_option(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), replace(A, modela_food_gst_on=FOOD_GST_ON_SELLER_PRICE))
        self.assertEqual(b.restaurant_gst, D('9.00'))
        self.assertTrue(balances(b))

    def test_margin_gst_setting_comes_out_of_univerin_share(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), replace(A, modela_margin_gst_rate=D('18')))
        self.assertEqual(b.margin_gst, D('8.10'))
        self.assertEqual(b.customer_total, D('269.05'))          # buyer price does not change
        self.assertEqual(b.univerin_revenue, D('28.90'))
        self.assertEqual(b.restaurant_settlement, D('180.00'))
        self.assertTrue(balances(b))


class ModelBUnchanged(SimpleTestCase):
    def test_brief_example(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), B)
        self.assertEqual(b.pricing_model, 'B')
        self.assertEqual((b.commission, b.commission_gst, b.delivery_contribution), (D('18.00'), D('3.24'), D('18.00')))
        self.assertEqual(b.restaurant_settlement, D('140.76'))
        self.assertEqual(b.customer_total, D('222.70'))
        self.assertTrue(balances(b))


class ModelARules(SimpleTestCase):
    def test_free_delivery_uses_buyer_price(self):
        # ₹290 seller → ₹362.50 buyer: over ₹350, so free delivery; allocation still pays the partner.
        b = calculate([LineItem(D('290'), 1)], D('3'), A)
        self.assertTrue(b.free_delivery)
        self.assertEqual(b.partner_compensation, D('29.00'))
        self.assertTrue(balances(b))

    def test_restaurant_coupon_is_borne_by_restaurant(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), A, Discounts(restaurant_funded=D('22.50')))
        self.assertEqual(b.restaurant_settlement, D('157.50'))
        self.assertEqual(b.remaining_margin, D('27.00'))         # UNIVERIN keeps its margin
        self.assertTrue(balances(b))

    def test_univerin_coupon_never_touches_restaurant(self):
        b = calculate([LineItem(D('180'), 1)], D('1.5'), A, Discounts(univerin_funded=D('30')))
        self.assertEqual(b.restaurant_settlement, D('180.00'))
        self.assertEqual(b.univerin_revenue, D('7.00'))
        self.assertTrue(balances(b))

    def test_boundaries_0_and_30_percent(self):
        for m in ('0', '30'):
            rules = replace(A, margin_rate=D(m), allocation_rate=D('0'))
            b = calculate([LineItem(D('100'), 2)], D('1'), rules)
            self.assertEqual(b.univerin_margin, D('200') * D(m) / 100)
            self.assertTrue(balances(b))

    def test_allocation_cannot_exceed_margin(self):
        with self.assertRaises(ValueError):
            calculate([LineItem(D('100'), 1)], D('1'), replace(A, margin_rate=D('10'), allocation_rate=D('15')))

    def test_rounding_and_quantities(self):
        b = calculate([LineItem(D('99'), 3), LineItem(D('45.50'), 2)], D('5'), A)
        self.assertEqual(b.food_value, D('123.75') * 3 + D('56.88') * 2)
        self.assertEqual(b.restaurant_settlement, D('388.00'))
        self.assertTrue(balances(b))

    def test_unknown_model_refused(self):
        with self.assertRaises(ValueError):
            calculate([LineItem(D('100'), 1)], D('1'), replace(A, pricing_model='C'))


# ── Through the real quote / order flow and the admin limits ─────────────
import uuid
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient


@override_settings(BILLING_V2_ENABLED=True)
class ModelACheckoutTests(TestCase):
    def setUp(self):
        from users.models import User
        from vendors.models import Product, Vendor
        self.buyer = User.objects.create(full_name='B', phone_number='9870000001', user_type='buyer')
        seller = User.objects.create(full_name='S', phone_number='9870000002', user_type='vendor')
        self.vendor = Vendor.objects.create(
            user=seller, shop_name='Margin Shop', category='restaurant', phone_number='9', address='x', town='Town',
            status='approved', bank_account_number='1234567890', bank_ifsc_code='TEST0001234',
            latitude=D('17.3850'), longitude=D('78.4867'), pricing_model='A')
        self.dish = Product.objects.create(vendor=self.vendor, name='Biryani', price=D('180.00'), mrp=D('200.00'),
                                           gst_percentage=D('5'), gst_pricing_mode='exclusive')
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def body(self):
        return {'vendor_id': str(self.vendor.pk), 'items': [{'product_id': str(self.dish.pk), 'quantity': 1}],
                'delivery_latitude': 17.392, 'delivery_longitude': 78.4867}

    def test_quote_and_order_save_model_a(self):
        q = self.c.post('/api/billing/quote/', self.body(), format='json').data
        b = q['breakdown']
        self.assertEqual((b['pricing_model'], b['food_value'], b['restaurant_settlement']), ('A', '225.00', '180.00'))
        self.assertEqual((b['univerin_margin'], b['delivery_allocation'], b['remaining_margin']), ('45.00', '18.00', '27.00'))
        with patch('orders.views.create_notification'):
            r = self.c.post('/api/orders/place/', {**self.body(), 'client_request_id': str(uuid.uuid4()),
                                                   'delivery_address': 'A', 'payment_mode': 'cod'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        from billing.models import OrderPricingBreakdown
        from orders.models import OrderItem
        saved = OrderPricingBreakdown.objects.get()
        self.assertEqual((saved.pricing_model, saved.seller_food_value, saved.remaining_margin), ('A', D('180.00'), D('27.00')))
        self.assertEqual(OrderItem.objects.get().price, D('225.00'))     # the buyer's price on the bill
        # Changing the restaurant's model later never changes this order.
        self.vendor.pricing_model = 'B'; self.vendor.save()
        saved.refresh_from_db()
        self.assertEqual(saved.restaurant_settlement, D('180.00'))


@override_settings(DEBUG=False)
class ModelALimitTests(TestCase):
    def setUp(self):
        from adminpanel.test_dashboard import signed_in
        self.boss = signed_in('super_admin', scope_all=True, email='boss@univerin.in')
        self.reg = signed_in('regional_admin', scope_all=True, email='reg@univerin.in')

    def propose(self, c, **body):
        from adminpanel.test_dashboard import API
        csrf = c.get(API + 'auth/me/').data['csrf']
        body.setdefault('change_reason', 'Model A agreement')
        body.setdefault('level', 'global')
        return c.post(API + 'commercial/rules/', body, format='json', HTTP_X_ADMIN_CSRF=csrf)

    def test_limits(self):
        self.assertEqual(self.propose(self.boss, type='margin_rate', value='30').status_code, 201)
        self.assertEqual(self.propose(self.boss, type='margin_rate', value='0').status_code, 400)    # below the 10% allocation
        self.assertEqual(self.propose(self.boss, type='margin_rate', value='10').status_code, 201)
        self.assertEqual(self.propose(self.boss, type='margin_rate', value='30.5').status_code, 400)
        self.assertEqual(self.propose(self.boss, type='commission_rate', value='31').status_code, 400)
        self.assertEqual(self.propose(self.boss, type='allocation_rate', value='26').status_code, 400)   # > 25% margin
        self.assertEqual(self.propose(self.reg, type='allocation_rate', value='5').status_code, 403)     # Super Admin only
        self.assertEqual(self.propose(self.boss, type='allocation_rate', value='12').status_code, 201)
