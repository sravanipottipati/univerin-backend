"""Multi-shop cart, step 1: the price check for many shops and the parent record."""
import json
import math
import uuid
from datetime import timedelta
from decimal import Decimal as D

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from billing.multi_shop import price_shops
from offers.models import UniverinOffer
from orders.models import MultiShopCheckout, Order, RazorpayCheckout
from users.models import User
from vendors.models import Product, Vendor

LAT, LNG = 17.3850, 78.4867
KM = 360 / (2 * math.pi * 6371)      # one km north, in degrees
URL = '/api/billing/multi-quote/'
ON = dict(BILLING_V2_ENABLED=True, MULTI_SHOP_CART_ENABLED=True, MULTI_SHOP_TEST_PHONES=(), MULTI_SHOP_MAX_SHOPS=3)
OFF = dict(BILLING_V2_TEST_PHONES=(), MULTI_SHOP_TEST_PHONES=())


@override_settings(**ON)
class MultiShopTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000601', user_type='buyer')
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)
        self.phone = 9000000610
        # The founder's example, all Model B.
        self.restaurant = self.shop('Restaurant', 1.5, '180')
        self.bakery = self.shop('Bakery', 3, '120')
        self.juice = self.shop('Juice', 5, '80')
        self.three = [self.restaurant, self.bakery, self.juice]

    def shop(self, name, km, price, model='B'):
        self.phone += 1
        owner = User.objects.create(full_name=name, phone_number=str(self.phone), user_type='vendor')
        v = Vendor.objects.create(
            user=owner, shop_name=name, category='restaurant', phone_number='9', address='x', town='T', status='approved',
            bank_account_number='1234567890', bank_ifsc_code='TEST0001234', latitude=LAT + km * KM, longitude=LNG,
            pricing_model=model)
        v.item = Product.objects.create(vendor=v, name=name + ' item', price=D(price), gst_percentage=D('5'),
                                        gst_pricing_mode='exclusive')
        return v

    def entry(self, shop, **extra):
        return {'vendor_id': str(shop.pk), 'items': [{'product_id': str(shop.item.pk), 'quantity': 1}], **extra}

    def post(self, entries):
        return self.client.post(URL, {'shops': entries, 'delivery_latitude': LAT, 'delivery_longitude': LNG}, format='json')

    def quote(self, shops):
        r = self.post([self.entry(s) for s in shops])
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def set_price(self, shop, price):
        Product.objects.filter(pk=shop.item.pk).update(price=D(price))

    # ── The founder's numbers ────────────────────────────────────────────────
    def test_founders_example_is_507_20(self):
        d = self.quote(self.three)
        self.assertTrue(d['ok'])
        self.assertEqual([s['shop_total'] for s in d['shops']], ['210.90', '158.10', '126.40'])
        bills = [s['bill'] for s in d['shops']]
        self.assertEqual([b['customer_delivery_fee'] for b in bills], ['20.00', '30.00', '40.00'])
        self.assertEqual([b['restaurant_gst'] for b in bills], ['9.00', '6.00', '4.00'])
        self.assertEqual([b['delivery_gst'] for b in bills], ['1.90', '2.10', '2.40'])
        self.assertEqual([b['free_delivery'] for b in bills], [False] * 3)     # the combined 380 is never used
        self.assertEqual((d['platform_fee'], d['platform_gst']), ('10.00', '1.80'))
        self.assertEqual((d['total'], d['amount_paise']), ('507.20', 50720))

    def test_free_delivery_is_checked_for_each_shop(self):
        self.set_price(self.restaurant, '350.00')
        self.set_price(self.bakery, '349.99')
        bills = [s['bill'] for s in self.quote(self.three)['shops']]
        self.assertEqual([b['free_delivery'] for b in bills], [True, False, False])

    def test_exact_distance_limits_take_the_lower_fee(self):
        shops = [self.shop(f'S{km}', km, '100') for km in (2, 4, 6)]
        self.assertEqual([s['bill']['customer_delivery_fee'] for s in self.quote(shops)['shops']],
                         ['20.00', '30.00', '40.00'])

    def test_each_shop_part_is_its_single_shop_bill_without_the_platform_fee(self):
        shops = [self.restaurant, self.shop('A shop', 3, '200', model='A')]
        d = self.quote(shops)
        for shop, part in zip(shops, d['shops']):
            single = self.client.post('/api/billing/quote/', {
                **self.entry(shop), 'delivery_latitude': LAT, 'delivery_longitude': LNG}, format='json').data
            self.assertEqual(D(part['shop_total']), D(single['breakdown']['customer_total']) - D('11.80'))

    def test_models_and_money_add_up(self):
        shops = [self.restaurant, self.shop('A shop', 3, '200', model='A')]
        priced = price_shops([self.entry(s) for s in shops], LAT, LNG, self.buyer)
        b, a = [p['checkout']['billing'] for p in priced['parts']]
        self.assertEqual((b['pricing_model'], a['pricing_model']), ('B', 'A'))
        self.assertEqual(D(b['restaurant_settlement']), D('140.76'))     # 180 - 18 - 3.24 - 18
        self.assertEqual(D(a['restaurant_settlement']), D('200.00'))     # its own price in full
        for x in (a, b):     # the buyer's money = shop + partner + UNIVERIN + GST
            self.assertEqual(D(x['customer_total']), D(x['restaurant_settlement']) + D(x['partner_compensation'])
                             + D(x['univerin_revenue']) + D(x['gst_liability']) + D(x['restaurant_tds']))
            self.assertEqual((x['platform_fee'], x['platform_gst']), ('0.00', '0.00'))

    # ── Problems are shown with their shop ───────────────────────────────────
    def test_a_problem_names_its_shop_and_gives_no_total(self):
        cases = [
            ('closed', lambda: Vendor.objects.filter(pk=self.bakery.pk).update(is_open=False)),
            ('not_accepting', lambda: Vendor.objects.filter(pk=self.bakery.pk).update(bank_account_number='')),
            ('too_far', lambda: Vendor.objects.filter(pk=self.bakery.pk).update(latitude=LAT + 6.2 * KM)),
            ('items', lambda: Product.objects.filter(pk=self.bakery.item.pk).update(is_available=False)),
            ('not_found', lambda: Vendor.objects.filter(pk=self.bakery.pk).update(status='pending')),
        ]
        for problem, change in cases:
            with self.subTest(problem), transaction.atomic():
                change()
                d = self.quote(self.three)
                self.assertFalse(d['ok'])
                self.assertEqual([s['problem'] for s in d['shops']], [None, problem, None])
                self.assertTrue(d['shops'][1]['error'])
                self.assertEqual((d['total'], d['amount_paise']), (None, None))
                transaction.set_rollback(True)

    def test_wrong_requests(self):
        one = self.entry(self.restaurant)
        four = [self.entry(s) for s in self.three + [self.shop('Fourth', 1, '90')]]
        for bad in (None, 'x', [], ['x', 'y'], [one], [one, one], four):
            self.assertEqual(self.post(bad).status_code, 400, bad)
        d = self.post([one, {'vendor_id': 'not-an-id', 'items': []}]).data
        self.assertEqual(d['shops'][1]['problem'], 'not_found')
        d = self.post([one, {**self.entry(self.bakery), 'items': [{'product_id': 'bad', 'quantity': 1}]}]).data
        self.assertEqual(d['shops'][1]['problem'], 'items')
        with override_settings(MULTI_SHOP_MAX_SHOPS=4):      # only a setting
            self.assertTrue(self.post(four).data['ok'])

    # ── Offers ───────────────────────────────────────────────────────────────
    def univerin_offer(self, **kw):
        now = timezone.now()
        return UniverinOffer.objects.create(**{**dict(
            name='Offer', code='UNI50', discount_type='flat', discount_value=D('50'), budget=D('1000'),
            starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5)), **kw})

    def test_one_use_offer_is_not_given_to_two_shops(self):
        self.univerin_offer()
        d = self.quote(self.three)
        self.assertEqual([s['bill']['univerin_discount'] for s in d['shops']], ['50.00', '0.00', '0.00'])
        self.assertEqual(d['total'], '457.20')
        d = self.post([self.entry(s, coupon_code='UNI50') for s in self.three]).data
        self.assertIsNone(d['shops'][0]['coupon_error'])
        self.assertIn('another shop', d['shops'][1]['coupon_error'])

    def test_offer_budget_is_shared_by_the_shops(self):
        self.univerin_offer(per_buyer_limit=5, budget=D('100'))
        d = self.quote(self.three)
        self.assertEqual([s['bill']['univerin_discount'] for s in d['shops']], ['50.00', '50.00', '0.00'])

    # ── The switch, and nothing changes for buyers ───────────────────────────
    def test_switch(self):
        body = [self.entry(s) for s in self.three]
        cases = [
            (dict(OFF, BILLING_V2_ENABLED=False, MULTI_SHOP_CART_ENABLED=False), False),
            (dict(OFF, BILLING_V2_ENABLED=True, MULTI_SHOP_CART_ENABLED=False), False),
            (dict(OFF, BILLING_V2_ENABLED=False, MULTI_SHOP_CART_ENABLED=True), False),     # needs the new billing
            (dict(OFF, BILLING_V2_ENABLED=True, MULTI_SHOP_CART_ENABLED=False, MULTI_SHOP_TEST_PHONES=('9000000601',)), True),
            (dict(OFF, BILLING_V2_ENABLED=True, MULTI_SHOP_CART_ENABLED=False, MULTI_SHOP_TEST_PHONES=('9000000699',)), False),
        ]
        for settings, on in cases:
            with self.subTest(settings), override_settings(**settings):
                data = self.post(body).data
                self.assertEqual(data['enabled'], on)
                if not on:
                    self.assertEqual(data, {'enabled': False})

    def test_login_is_needed(self):
        self.assertIn(APIClient().post(URL, {}, format='json').status_code, (401, 403))

    def test_price_check_saves_nothing_and_hides_shop_money(self):
        text = json.dumps(self.quote(self.three), default=str)
        for model in (MultiShopCheckout, Order, RazorpayCheckout):
            self.assertFalse(model.objects.exists())
        for word in ('commission', 'settlement', 'contribution', 'margin'):
            self.assertNotIn(word, text)

    # ── The parent record ────────────────────────────────────────────────────
    def parent(self, **kw):
        return MultiShopCheckout.objects.create(**{**dict(
            buyer=self.buyer, client_request_id=uuid.uuid4(), delivery_address='A', delivery_latitude=LAT,
            delivery_longitude=LNG, amount_paise=50720, platform_fee=D('10'), platform_gst=D('1.80'), snapshot={}), **kw})

    def test_one_order_per_shop_in_a_parent(self):
        parent = self.parent()
        make = lambda shop, p: Order.objects.create(buyer=self.buyer, vendor=shop, total_amount=1, delivery_address='A',
                                                    multi_checkout=p)
        for s in self.three:
            make(s, parent)
        self.assertEqual(parent.orders.count(), 3)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make(self.bakery, parent)
        make(self.bakery, None), make(self.bakery, None)      # normal orders have no such limit

    def test_repeated_request_cannot_make_a_second_parent(self):
        first = self.parent()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.parent(client_request_id=first.client_request_id)
