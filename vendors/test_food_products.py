"""Add Food Item (Dec 2026): category master names, food type, cuisine and
the regular/offer price rule."""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor


class FoodProductTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(phone_number='9000000020', full_name='Cook', user_type='vendor')
        self.vendor = Vendor.objects.create(
            user=user, shop_name='Test Biryani House', category='restaurant',
            phone_number='9000000020', address='Main Road', town='Kodur')
        self.client = APIClient()
        self.client.force_authenticate(user)

    def add(self, **extra):
        data = {'name': 'Chicken Dum Biryani', 'price': '90', 'mrp': '100',
                'category': 'Biryani & Rice', 'subcategory': 'Chicken Biryani',
                'food_type': 'non_veg', 'cuisine': 'Andhra', 'is_available': 'true'}
        data.update(extra)
        return self.client.post('/api/vendors/products/add/', data, format='multipart')

    def test_food_item_saved_with_master_category_food_type_and_cuisine(self):
        res = self.add()
        self.assertEqual(res.status_code, 201, res.data)
        p = Product.objects.get(vendor=self.vendor)
        self.assertEqual((p.category, p.subcategory, p.food_type, p.cuisine),
                         ('Biryani & Rice', 'Chicken Biryani', 'non_veg', 'Andhra'))
        self.assertFalse(p.is_veg)
        self.assertEqual(res.data['product']['food_type'], 'non_veg')

    def test_seller_can_use_their_own_category(self):
        res = self.add(category='Haleem Specials', subcategory='Mutton Haleem')
        self.assertEqual(res.status_code, 201, res.data)

    def test_egg_is_not_veg_and_vegan_is_veg(self):
        self.add(name='Egg Puff', food_type='egg')
        self.add(name='Fruit Bowl', food_type='vegan')
        self.assertFalse(Product.objects.get(name='Egg Puff').is_veg)
        self.assertTrue(Product.objects.get(name='Fruit Bowl').is_veg)

    def test_offer_price_above_regular_is_rejected(self):
        res = self.add(price='120', mrp='100')
        self.assertEqual(res.status_code, 400)
        self.assertIn('price', res.data)

    def test_variant_offer_rule_and_base_price(self):
        pid = self.add(price='100', mrp='').data['product']['id']
        url = f'/api/vendors/products/{pid}/variants/'
        bad = self.client.post(url, {'name': 'Half', 'price': '150', 'mrp': '100'}, format='json')
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(url, {'name': 'Half', 'price': '90', 'mrp': '100', 'is_available': True}, format='json')
        self.assertEqual(ok.status_code, 201, ok.data)
        self.client.post(url, {'name': 'Full', 'price': '200', 'is_available': True}, format='json')
        self.assertEqual(Product.objects.get(id=pid).price, Decimal('90'))

    def test_search_finds_items_by_menu_section_and_cuisine(self):
        self.vendor.status = 'approved'; self.vendor.save()
        self.add(name='Special Pot Rice', category='Biryani & Rice', subcategory='Special Rice', cuisine='Andhra')
        self.add(name='Masala Dosa', category='Breakfast & Tiffins', subcategory='Dosa', cuisine='South Indian', food_type='veg')
        names = lambda q: {p['name'] for p in APIClient().get('/api/vendors/search/', {'q': q}).data['products']}
        self.assertIn('Special Pot Rice', names('Biryani'))
        self.assertIn('Masala Dosa', names('South Indian'))
        self.assertNotIn('Masala Dosa', names('Biryani'))
