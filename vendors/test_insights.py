from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from offers.models import CouponClaim, CouponRedemption, RestaurantCoupon
from orders.models import Order, OrderItem, Review
from users.models import User
from vendors.models import Product, Vendor


class InsightsTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(full_name='O', phone_number='9860000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        self.biryani = Product.objects.create(vendor=self.shop, name='Biryani', price=D('200'))
        self.tea = Product.objects.create(vendor=self.shop, name='Tea', price=D('20'))
        self.b1 = User.objects.create(full_name='B1', phone_number='9860000002', user_type='buyer')
        self.b2 = User.objects.create(full_name='B2', phone_number='9860000003', user_type='buyer')

    def order(self, buyer, items, status='delivered', ago=1, mode='cod'):
        o = Order.objects.create(buyer=buyer, vendor=self.shop, total_amount=D('1'), delivery_address='x',
                                 payment_mode=mode, status=status,
                                 subtotal=sum(p.price * q for p, q in items))
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(days=ago))
        for p, q in items:
            OrderItem.objects.create(order=o, product=p, quantity=q, price=p.price)
        return o

    def test_insights(self):
        self.order(self.b1, [(self.biryani, 2), (self.tea, 1)])
        self.order(self.b1, [(self.tea, 3)])
        o3 = self.order(self.b2, [(self.biryani, 1)])
        self.order(self.b2, [(self.tea, 1)], status='rejected')
        self.order(self.b2, [(self.tea, 9)], mode='online')          # unpaid online: not counted
        self.order(self.b1, [(self.biryani, 1)], ago=40)              # previous period
        Review.objects.create(order=o3, buyer=self.b2, vendor=self.shop, rating=4, tags=['Fresh Products'])
        now = timezone.now()
        c = RestaurantCoupon.objects.create(vendor=self.shop, name='Ten', code='TENX', discount_type='percent',
                                            discount_value=D('10'), channel='both', starts_at=now, ends_at=now + timedelta(days=3), status='active')
        cl = CouponClaim.objects.create(coupon=c, buyer=self.b2, token='t1', short_code='s1')
        CouponRedemption.objects.create(claim=cl, coupon=c, vendor=self.shop, buyer=self.b2, channel='online', order=o3,
                                        bill_amount=D('200'), discount_amount=D('20'), restaurant_funded=D('20'),
                                        univerin_funded=D('0'), redeemed_by=self.b2, request_id='r1')

        api = APIClient(); api.force_authenticate(self.owner)
        d = api.get('/api/vendors/insights/?days=30').data
        self.assertEqual((d['orders'], d['sales'], d['missed']), (3, '680.00', 1))
        self.assertEqual(d['orders_change'], 200)
        self.assertEqual([(b['name'], b['qty'], b['sales']) for b in d['best_sellers']], [('Tea', 4, '80.00'), ('Biryani', 3, '600.00')])
        self.assertEqual(sum(d['hours']), 3)
        self.assertEqual(d['customers'], {'total': 2, 'new': 1, 'returning': 1})
        self.assertEqual((d['coupons'][0]['uses'], d['coupons'][0]['online'], d['coupons'][0]['discount']), (1, 1, '20.00'))
        self.assertEqual((d['rating']['average'], d['rating']['liked'][0]['tag']), (4.0, 'Fresh Products'))

        buyer = APIClient(); buyer.force_authenticate(self.b1)
        self.assertEqual(buyer.get('/api/vendors/insights/').status_code, 403)


class ComboProductTests(TestCase):
    def test_combo_saved_and_shown(self):
        owner = User.objects.create(full_name='O', phone_number='9861000001', user_type='vendor')
        shop = Vendor.objects.create(user=owner, shop_name='Empire', category='restaurant', phone_number='9', address='x',
                                     town='Kodur', status='approved', extra_categories=['bakery'])
        c = APIClient(); c.force_authenticate(owner)
        r = c.post('/api/vendors/products/add/', {
            'name': 'Mini Majesty Combo', 'price': '399', 'category': 'Combos', 'subcategory': 'Chicken combos',
            'food_type': 'non_veg', 'combo_items': '[{"name": "Leg Piece", "qty": 2}, {"name": "Wings", "qty": 3}, {"name": "  ", "qty": 1}]'},
            format='multipart')
        self.assertEqual(r.status_code, 201, r.data)
        p = Product.objects.get(name='Mini Majesty Combo')
        self.assertEqual(p.combo_items, [{'name': 'Leg Piece', 'qty': 2}, {'name': 'Wings', 'qty': 3}])
        menu = APIClient().get(f'/api/vendors/{shop.id}/products/').data['products'][0]
        self.assertEqual(len(menu['combo_items']), 2)
        bad = c.post('/api/vendors/products/add/', {'name': 'X', 'price': '10', 'combo_items': '[{"name": "A", "qty": 500}]'}, format='multipart')
        self.assertEqual(bad.status_code, 400)
