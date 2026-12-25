"""Order again: past orders on Home and one tap to the cart."""
from decimal import Decimal as D

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, ProductVariant, Vendor

from .models import Cart, Order, OrderItem


class OrderAgainTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000701', user_type='buyer')
        self.shop = self.make_shop('9000000702', 'Tiffins')
        self.idli, self.dosa = self.dish('Idli', 40), self.dish('Dosa', 60)
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def make_shop(self, phone, name, **kw):
        u = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=u, shop_name=name, category='restaurant', phone_number='9', address='x', town='Rajampet',
                                     status='approved', is_open=True, **kw)

    def dish(self, name, price, shop=None, **kw):
        return Product.objects.create(vendor=shop or self.shop, name=name, price=D(price), **kw)

    def order(self, *items, shop=None, status='delivered', buyer=None):
        o = Order.objects.create(buyer=buyer or self.buyer, vendor=shop or self.shop, total_amount=D('100'), delivery_address='x', status=status)
        for product, qty, *more in items:
            OrderItem.objects.create(order=o, product=product, quantity=qty, price=product.price, **(more[0] if more else {}))
        return o

    def again(self):
        return self.c.get('/api/orders/again/').data['orders']

    def add(self, o):
        return self.c.post(f'/api/orders/again/{o.id}/')

    def cart(self):
        return {(c.product.name, c.variant and c.variant.name): (c.quantity, c.price) for c in Cart.objects.filter(buyer=self.buyer)}

    def test_list_is_latest_first_without_repeats_or_bad_orders(self):
        self.order((self.idli, 2))
        self.order((self.idli, 1))                                     # the same food again: shown once
        self.order((self.dosa, 1), status='cancelled')
        self.order((self.dosa, 1), buyer=self.shop.user)
        last = self.order((self.idli, 2), (self.dosa, 1))
        rows = self.again()
        self.assertEqual([len(r['items']) for r in rows], [2, 1])
        self.assertEqual((rows[0]['order_id'], rows[0]['food_total'], rows[0]['is_open']), (str(last.id), '140.00', True))
        self.assertEqual(rows[1]['items'][0]['quantity'], 1)
        for _ in range(8):
            self.order((self.dish(f'D{_}', 10), 1))
        self.assertEqual(len(self.again()), 5)

    def test_add_uses_todays_price_and_quantity_and_never_doubles(self):
        o = self.order((self.idli, 2), (self.dosa, 1))
        Product.objects.filter(pk=self.idli.pk).update(price=D('45'))
        other = self.dish('Tea', 10)
        Cart.objects.create(buyer=self.buyer, product=other, vendor=self.shop, quantity=1, price=D('10'))
        Cart.objects.create(buyer=self.buyer, product=self.dosa, vendor=self.shop, quantity=3, price=D('60'))
        self.assertEqual(self.add(o).data['added'], 2)
        self.assertEqual(self.add(o).status_code, 200)
        self.assertEqual(self.cart(), {('Tea', None): (1, D('10')), ('Dosa', None): (3, D('60')), ('Idli', None): (2, D('45'))})

    def test_what_is_gone_is_left_out_and_named(self):
        small = ProductVariant.objects.create(product=self.dosa, name='Small', price=D('30'), stock_quantity=1)
        o = self.order((self.idli, 1), (self.dosa, 2, {'variant': small}))
        r = self.add(o)
        self.assertEqual((r.data['added'], r.data['left_out']), (1, ['Dosa (Small)']))
        self.assertEqual(self.again()[0]['left_out'], 1)
        Product.objects.filter(pk=self.idli.pk).update(is_available=False)
        self.assertEqual((self.again(), self.add(o).status_code), ([], 400))

    def test_options_are_kept_but_a_message_or_date_is_not_repeated(self):
        sugar = [{'name': 'Sugar', 'type': 'single', 'required': True, 'options': [{'name': 'Less', 'price': '5'}]}]
        tea = self.dish('Tea', 10, customisations=sugar)
        cake = self.dish('Cake', 500, customisations=[{'name': 'Delivery date & time', 'type': 'schedule', 'required': True}])
        o = self.order((tea, 1, {'customisation': [{'group': 'Sugar', 'value': 'Less', 'choices': ['Less'], 'price': '5'}]}),
                       (cake, 1, {'customisation': [{'group': 'Delivery date & time', 'value': 'Old', 'text': 'Old', 'price': '0'}]}))
        self.assertEqual(self.add(o).data['left_out'], ['Cake'])
        row = Cart.objects.get()
        self.assertEqual((row.price, row.customisation[0]['value'], bool(row.custom_key)), (D('15'), 'Less', True))

    def test_closed_shop_and_other_peoples_orders(self):
        o = self.order((self.idli, 1))
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=False)
        self.assertFalse(self.again()[0]['is_open'])
        self.assertEqual(self.add(o).data['reason'], 'closed')
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=True, is_visible=False)
        self.assertEqual((self.again(), self.add(o).status_code), ([], 404))
        stranger = APIClient(); stranger.force_authenticate(self.shop.user)
        self.assertEqual(stranger.post(f'/api/orders/again/{o.id}/').status_code, 404)
        self.assertEqual(APIClient().get('/api/orders/again/').status_code, 401)

    @override_settings(BILLING_V2_ENABLED=True)
    def test_model_a_price_is_the_menu_price(self):
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='A')
        o = self.order((self.idli, 2))
        self.assertEqual(D(self.again()[0]['food_total']), D('100'))     # 40 + 25% = 50 each
        self.add(o)
        self.assertEqual(self.cart(), {('Idli', None): (2, D('50'))})

    def test_few_queries(self):
        for n in range(4):
            self.order((self.dish(f'X{n}', 10), 1), (self.idli, 1))
        with self.assertNumQueries(4):
            self.again()

    @override_settings(BILLING_V2_ENABLED=True)
    def test_item_with_options_has_the_checkout_price_in_the_cart(self):
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='A')
        tea = self.dish('Tea', 100, customisations=[{'name': 'Sugar', 'type': 'single', 'required': True, 'options': [{'name': 'Less', 'price': '20'}]}])
        body = {'product_id': str(tea.pk), 'vendor_id': str(self.shop.pk), 'quantity': 1, 'price': '100'}
        ask = self.c.post('/api/orders/cart/add/', body, format='json').data
        self.assertEqual((D(ask['base_price']), ask['customisations'][0]['options'][0]['price']), (D('125'), 25.0))
        self.c.post('/api/orders/cart/add/', {**body, 'customisation': [{'group': 'Sugar', 'choices': ['Less']}]}, format='json')
        self.assertEqual(Cart.objects.get().price, D('150'))               # (100 + 20) + 25%
        tea.refresh_from_db()
        self.assertEqual(tea.customisations[0]['options'][0]['price'], '20')


class OrderAgainLinesTests(TestCase):
    """Website order again (25 Dec 2026): lines for the browser cart; the server cart is untouched."""
    setUp, make_shop, dish, order = OrderAgainTests.setUp, OrderAgainTests.make_shop, OrderAgainTests.dish, OrderAgainTests.order
    def lines(self, o):
        return self.c.get(f'/api/orders/again/{o.id}/lines/')

    def test_lines_for_the_browser_cart(self):
        sugar = [{'name': 'Sugar', 'type': 'single', 'required': True, 'options': [{'name': 'Less', 'price': '5'}]}]
        tea = self.dish('Tea', 10, customisations=sugar)
        small = ProductVariant.objects.create(product=self.dosa, name='Small', price=D('30'), stock_quantity=9)
        o = self.order((self.idli, 2), (tea, 1, {'customisation': [{'group': 'Sugar', 'value': 'Less', 'choices': ['Less'], 'price': '5'}]}),
                       (self.dosa, 1, {'variant': small}))
        r = self.lines(o)
        self.assertEqual(r.status_code, 200, r.data)
        got = {l['name']: l for l in r.data['lines']}
        self.assertEqual((got['Idli']['quantity'], got['Idli']['unit']), (2, '40.00'))
        self.assertEqual((got['Tea']['unit'], got['Tea']['selection']), ('15.00', [{'group': 'Sugar', 'choices': ['Less']}]))
        self.assertEqual((got['Dosa']['variant_id'], got['Dosa']['variant_name']), (str(small.id), 'Small'))
        self.assertEqual(r.data['shop']['id'], str(self.shop.id))
        self.assertFalse(Cart.objects.exists())

    def test_lines_closed_gone_and_strangers(self):
        o = self.order((self.idli, 1))
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=False)
        self.assertEqual(self.lines(o).data['reason'], 'closed')
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=True)
        Product.objects.filter(pk=self.idli.pk).update(is_available=False)
        self.assertEqual(self.lines(o).status_code, 400)
        stranger = APIClient(); stranger.force_authenticate(self.shop.user)
        self.assertEqual(stranger.get(f'/api/orders/again/{o.id}/lines/').status_code, 404)
