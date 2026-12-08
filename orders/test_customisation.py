"""Buyer customisation (Dec 2026): seller options, cart lines, checkout price."""
import json
import uuid
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from orders.checkout_pricing import calculate_product_subtotal
from orders.models import Cart, Order
from users.models import User
from vendors.models import Product, ProductVariant, Vendor

CAKE_OPTIONS = [
    {'name': 'Flavour', 'type': 'single', 'required': True,
     'options': [{'name': 'Chocolate', 'price': 0}, {'name': 'Butterscotch', 'price': 0}]},
    {'name': 'Egg choice', 'type': 'single', 'required': True,
     'options': [{'name': 'With egg', 'price': 0}, {'name': 'Eggless', 'price': 50}]},
    {'name': 'Toppings', 'type': 'multi', 'required': False,
     'options': [{'name': 'Choco chips', 'price': 20}, {'name': 'Nuts', 'price': 30}]},
    {'name': 'Message on cake', 'type': 'text', 'required': False, 'max_length': 30},
    {'name': 'Delivery date & time', 'type': 'schedule', 'required': True},
]


def choice(message='Happy Birthday Ammu', egg='Eggless', toppings=()):
    return [
        {'group': 'Flavour', 'choices': ['Chocolate']},
        {'group': 'Egg choice', 'choices': [egg]},
        {'group': 'Toppings', 'choices': list(toppings)},
        {'group': 'Message on cake', 'text': message},
        {'group': 'Delivery date & time', 'text': 'Tue 8 Dec, 6–7 PM'},
    ]


class CustomisationTests(TestCase):
    def setUp(self):
        seller = User.objects.create(full_name='Baker', phone_number='9000000201', user_type='vendor')
        self.buyer = User.objects.create(full_name='Buyer', phone_number='9000000202', user_type='buyer')
        self.vendor = Vendor.objects.create(
            user=seller, shop_name='Sweet Crumbs', category='bakery', phone_number='9000000201',
            address='Main Road', town='Kodur', status='approved', min_order=Decimal('350'),
            bank_account_number='1234567890', bank_ifsc_code='SBIN0001234',
            latitude=Decimal('17.3850'), longitude=Decimal('78.4867'))
        self.cake = Product.objects.create(vendor=self.vendor, name='Chocolate Truffle Cake',
                                           price=Decimal('850'), customisations=CAKE_OPTIONS)
        self.kg = ProductVariant.objects.create(product=self.cake, name='1 kg', price=Decimal('850'))
        self.seller_client = APIClient(); self.seller_client.force_authenticate(seller)
        self.client = APIClient(); self.client.force_authenticate(self.buyer)

    # ── seller side
    def test_seller_saves_options_sent_as_form_text(self):
        res = self.seller_client.post('/api/vendors/products/add/', {
            'name': 'Mango Shake', 'price': '80', 'category': 'Milkshakes', 'subcategory': 'Mango',
            'food_type': 'veg',
            'customisations': json.dumps([{'name': 'Sugar level', 'type': 'single', 'required': True,
                                           'options': [{'name': 'Less'}, {'name': 'Normal'}]}]),
        }, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        saved = Product.objects.get(name='Mango Shake').customisations
        self.assertEqual(saved[0]['options'][0], {'name': 'Less', 'price': '0.00'})

    def test_bad_options_rejected(self):
        res = self.seller_client.post('/api/vendors/products/add/', {
            'name': 'X', 'price': '10', 'category': 'Snacks',
            'customisations': json.dumps([{'name': 'Size', 'type': 'single', 'options': []}]),
        }, format='multipart')
        self.assertEqual(res.status_code, 400)

    # ── cart
    def add(self, selection):
        return self.client.post('/api/orders/cart/add/', {
            'product_id': str(self.cake.id), 'variant_id': str(self.kg.id),
            'vendor_id': str(self.vendor.id), 'quantity': 1, 'price': '1',
            'customisation': selection}, format='json')

    def test_cart_price_includes_extras_and_lines_are_kept_apart(self):
        self.assertEqual(self.add(choice(toppings=['Nuts'])).status_code, 200)
        self.add(choice(toppings=['Nuts']))              # same again -> quantity 2
        self.add(choice(message='Happy Anniversary'))    # different -> new line
        lines = Cart.objects.filter(buyer=self.buyer).order_by('added_at')
        self.assertEqual(lines.count(), 2)
        first = lines[0]
        self.assertEqual((first.quantity, first.price), (2, Decimal('930')))   # 850 + 50 + 30
        cart = self.client.get('/api/orders/cart/').data
        item = next(i for i in cart['items'] if i['quantity'] == 2)
        self.assertEqual(item['vendor_mov'], 350.0)
        self.assertEqual({l['group'] for l in item['customisation']},
                         {'Flavour', 'Egg choice', 'Toppings', 'Message on cake', 'Delivery date & time'})
        self.assertEqual(item['selection'][2], {'group': 'Toppings', 'choices': ['Nuts']})

    def test_no_choices_sent_returns_options_for_the_app(self):
        res = self.add(None)
        self.assertEqual(res.status_code, 400)
        self.assertTrue(res.data['needs_customisation'])
        self.assertEqual(res.data['base_price'], '850.00')
        self.assertEqual(len(res.data['customisations']), 5)

    def test_missing_required_choice_is_refused(self):
        res = self.add([{'group': 'Flavour', 'choices': ['Chocolate']}])
        self.assertEqual(res.status_code, 400)
        self.assertIn('Egg choice', res.data['error'])

    def test_unknown_choice_and_too_long_message_refused(self):
        self.assertEqual(self.add(choice(egg='Vegan')).status_code, 400)
        self.assertEqual(self.add(choice(message='x' * 31)).status_code, 400)

    # ── checkout
    def test_checkout_price_uses_server_option_prices(self):
        subtotal, items = calculate_product_subtotal(self.vendor, [{
            'product_id': str(self.cake.id), 'variant_id': str(self.kg.id), 'quantity': 2,
            'customisation': choice(toppings=['Choco chips', 'Nuts'])}])
        self.assertEqual(items[0]['price'], Decimal('950'))   # 850 + 50 + 20 + 30
        self.assertEqual(subtotal, Decimal('1900.00'))
        self.assertEqual(items[0]['customisation'][1]['value'], 'Eggless')

    def test_checkout_without_required_choice_fails(self):
        with self.assertRaises(ValueError):
            calculate_product_subtotal(self.vendor, [{
                'product_id': str(self.cake.id), 'variant_id': str(self.kg.id), 'quantity': 1}])

    @patch('orders.views.create_notification')
    def test_cod_order_keeps_choices_for_seller(self, _notify):
        res = self.client.post('/api/orders/place/', {
            'vendor_id': str(self.vendor.id), 'client_request_id': str(uuid.uuid4()),
            'delivery_address': 'Home', 'delivery_latitude': 17.385, 'delivery_longitude': 78.4867,
            'payment_mode': 'cod',
            'items': [{'product_id': str(self.cake.id), 'variant_id': str(self.kg.id), 'quantity': 1,
                       'customisation': choice()}],
        }, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        item = Order.objects.get().items.get()
        self.assertEqual(item.price, Decimal('900'))
        groups = {l['group']: l['value'] for l in res.data['order']['items'][0]['customisation']}
        self.assertEqual(groups['Message on cake'], 'Happy Birthday Ammu')
        self.assertEqual(groups['Delivery date & time'], 'Tue 8 Dec, 6–7 PM')

    def test_plain_items_unchanged(self):
        plain = Product.objects.create(vendor=self.vendor, name='Veg Puff', price=Decimal('25'))
        subtotal, items = calculate_product_subtotal(
            self.vendor, [{'product_id': str(plain.id), 'quantity': 2}])
        self.assertEqual((subtotal, items[0]['customisation']), (Decimal('50.00'), []))
