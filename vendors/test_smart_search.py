"""Smart search (25 Dec 2026)."""
from decimal import Decimal as D

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor
from vendors.smart_search import score


class ScoreTests(TestCase):
    def test_spellings_and_telugu(self):
        for q in ('biryani', 'biriyani', 'briyani', 'బిర్యానీ', 'Chiken biriyani', 'kodi biryani', 'చికెన్ బిర్యానీ'):
            self.assertGreaterEqual(score(q, 'Chicken Biryani'), 0.8, q)
        self.assertGreaterEqual(score('chiken 65', 'Chicken 65'), 0.8)
        self.assertGreaterEqual(score('panner', 'Paneer Butter Masala'), 0.8)

    def test_no_wrong_matches(self):
        self.assertEqual(score('tea', 'Pea Pulao'), 0)
        self.assertEqual(score('mutton biryani', 'Chicken Biryani'), 0)
        self.assertEqual(score('cake', 'Coke'), 0)
        self.assertEqual(score('', 'Chicken Biryani'), 0)


class SearchViewTests(TestCase):
    def setUp(self):
        u = User.objects.create(full_name='S', phone_number='9000000501', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='Biryani House', category='restaurant', phone_number='9', address='x',
                                          town='Rajampet', status='approved')
        Product.objects.create(vendor=self.shop, name='Chicken Biryani', price=D('200'))
        Product.objects.create(vendor=self.shop, name='Biryani Rice Special', price=D('150'))
        Product.objects.create(vendor=self.shop, name='Pea Pulao', price=D('120'))
        self.c = APIClient()

    def names(self, q, **extra):
        return [p['name'] for p in self.c.get('/api/vendors/search/', {'q': q, 'town': 'Rajampet', **extra}).data['products']]

    @override_settings(SMART_SEARCH_ENABLED=False)
    def test_off_is_exactly_as_before(self):
        self.assertEqual(self.names('biriyani'), [])
        self.assertEqual(sorted(self.names('biryani')), ['Biryani Rice Special', 'Chicken Biryani'])

    @override_settings(SMART_SEARCH_ENABLED=True)
    def test_on_finds_spellings_and_telugu_exact_first(self):
        self.assertEqual(sorted(self.names('biriyani')), ['Biryani Rice Special', 'Chicken Biryani'])
        self.assertEqual(self.names('చికెన్ బిర్యానీ'), ['Chicken Biryani'])
        self.assertEqual(self.names('kodi')[:1], ['Chicken Biryani'])
        self.assertEqual(self.names('tea'), [])
        self.assertEqual(self.names('biriyani', max_price='160'), ['Biryani Rice Special'])
        shops = self.c.get('/api/vendors/search/', {'q': 'biriyani house', 'town': 'Rajampet'}).data['shops']
        self.assertEqual([s['shop_name'] for s in shops], ['Biryani House'])

    @override_settings(SMART_SEARCH_ENABLED=False, SMART_SEARCH_TEST_PHONES=('9000000599',))
    def test_test_number_only(self):
        buyer = User.objects.create(full_name='B', phone_number='9000000599', user_type='buyer')
        self.assertEqual(self.names('biriyani'), [])
        self.c.force_authenticate(buyer)
        self.assertEqual(len(self.names('biriyani')), 2)
