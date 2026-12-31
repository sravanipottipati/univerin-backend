"""Home list with ready-made menus (30 Dec 2026): same answer as before, changes show at once."""
from decimal import Decimal as D

from django.core.cache import caches
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.conf import settings as dj

MEMORY = {**dj.CACHES, 'menus': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'test-menus'}}
from rest_framework.test import APIRequestFactory

from users.models import User
from vendors.models import Product, ProductVariant, Vendor
from vendors.serializers import VendorSerializer

URL = '/api/vendors/nearby/?lat=14.19&lng=79.16&town=Rajampet'


@override_settings(DEBUG=False, CACHES=MEMORY)
class MenuCacheTests(TestCase):
    def setUp(self):
        caches['menus'].clear()
        self.shops = []
        for n in range(3):
            u = User.objects.create(full_name=f'O{n}', phone_number=f'910004000{n}', user_type='vendor')
            v = Vendor.objects.create(user=u, shop_name=f'S{n}', category='restaurant', phone_number='9', address='x',
                                      town='Rajampet', status='approved', latitude=14.19 + n / 1000, longitude=79.16,
                                      is_open=True, is_visible=True, delivery_radius=10)
            for i in range(5):
                p = Product.objects.create(vendor=v, name=f'D{n}{i}', price=D('100'), gst_percentage=D('5'), category='Meals')
            ProductVariant.objects.create(product=p, name='Large', price=D('150'))
            self.shops.append(v)

    def test_same_answer_as_the_old_serializer(self):
        got = self.client.get(URL).json()['shops']
        req = APIRequestFactory().get(URL)
        from rest_framework.request import Request
        old = VendorSerializer(sorted(self.shops, key=lambda s: s.latitude), many=True, context={'request': Request(req)}).data
        import json
        self.assertEqual(json.loads(json.dumps(got, default=str)), json.loads(json.dumps(old, default=str)))

    def test_second_visit_uses_ready_menus_and_changes_show(self):
        self.client.get(URL)
        with CaptureQueriesContext(connection) as q:
            self.client.get(URL)
        self.assertLess(len(q), 8)
        p = self.shops[0].products.first()
        p.is_available = False
        p.save()
        rows = {s['id']: s for s in self.client.get(URL).json()['shops']}
        dish = next(d for d in rows[str(self.shops[0].pk)]['products'] if d['id'] == str(p.pk))
        self.assertFalse(dish['is_available'])
        v = ProductVariant.objects.filter(product__vendor=self.shops[2]).first()
        v.price = D('199'); v.save()
        rows = {s['id']: s for s in self.client.get(URL).json()['shops']}
        prices = [x['price'] for d in rows[str(self.shops[2].pk)]['products'] for x in d['variants']]
        self.assertIn('199.00', prices)


    def test_lite_list_has_cards_only(self):
        full = {r['id']: r for r in self.client.get(URL).json()['shops']}
        lite = self.client.get(URL + '&lite=1').json()['shops']
        self.assertEqual(len(lite), 3)
        for r in lite:
            self.assertNotIn('products', r)
            self.assertEqual(r['dish_count'], 5)
            self.assertTrue(r['has_veg'])
            self.assertEqual(r['tags'], ['Meals'])
            self.assertEqual({k: v for k, v in full[r['id']].items() if k != 'products'},
                             {k: v for k, v in r.items() if k not in ('has_veg', 'pure_veg', 'tags', 'dish_count')})


@override_settings(DEBUG=False, CACHES=MEMORY)
class SearchCacheTests(TestCase):
    def setUp(self):
        caches['menus'].clear()
        u = User.objects.create(full_name='O', phone_number='9100060001', user_type='vendor')
        self.owner = u
        self.v = Vendor.objects.create(user=u, shop_name='Biryani House', category='restaurant', phone_number='9', address='x',
                                       town='Rajampet', status='approved', latitude=14.19, longitude=79.16, is_open=True, is_visible=True)
        Product.objects.create(vendor=self.v, name='Chicken Biryani', price=D('180'), gst_percentage=D('5'), category='Biryani')

    def test_same_answer_kept_ready_and_sellers_fresh(self):
        url = '/api/vendors/search/?q=biryani&town=Rajampet'
        first = self.client.get(url).json()
        with CaptureQueriesContext(connection) as q:
            again = self.client.get(url).json()
        self.assertEqual(first, again)
        self.assertLess(len(q), 4)
        from rest_framework.test import APIClient
        c = APIClient(); c.force_authenticate(self.owner)
        with CaptureQueriesContext(connection) as q2:
            self.assertEqual(c.get(url).status_code, 200)
        self.assertGreater(len(q2), 3)                      # a seller's search is built fresh
