"""Admin-editable food categories (Dec 2026)."""
from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User
from vendors.models import FoodCategory


class FoodCategoryTests(TestCase):
    def setUp(self):
        self.admin = APIClient()
        self.admin.force_authenticate(User.objects.create_user(
            phone_number='9000000301', full_name='Admin', user_type='admin', is_admin=True))
        self.seller = APIClient()
        self.seller.force_authenticate(User.objects.create_user(
            phone_number='9000000302', full_name='Seller', user_type='vendor'))

    def names(self, business_type='restaurant'):
        res = APIClient().get('/api/vendors/food-categories/', {'type': business_type})
        self.assertEqual(res.status_code, 200)
        return {c['name']: [s['name'] for s in c['subcategories']] for c in res.data['categories']}

    def test_master_is_seeded_from_sirs_document(self):
        counts = {t: FoodCategory.objects.filter(business_type=t).count()
                  for t in ('restaurant', 'bakery', 'cafe', 'juice_shop')}
        self.assertEqual(counts, {'restaurant': 12, 'bakery': 10, 'cafe': 11, 'juice_shop': 10})
        self.assertIn('Chicken Biryani', self.names()['Biryani & Rice'])

    def test_admin_adds_category_and_subcategory_and_sellers_see_it(self):
        res = self.admin.post('/api/vendors/food-categories/admin/categories/',
                              {'business_type': 'restaurant', 'name': ' Haleem  Specials '}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        sub = self.admin.post('/api/vendors/food-categories/admin/subcategories/',
                              {'category': res.data['id'], 'name': 'Mutton Haleem'}, format='json')
        self.assertEqual(sub.status_code, 201, sub.data)
        self.assertEqual(self.names()['Haleem Specials'], ['Mutton Haleem'])

    def test_hidden_items_disappear_for_sellers_but_admin_still_sees_them(self):
        cat = FoodCategory.objects.get(business_type='bakery', name='Chocolates')
        self.admin.patch(f'/api/vendors/food-categories/admin/categories/{cat.id}/', {'is_active': False}, format='json')
        self.assertNotIn('Chocolates', self.names('bakery'))
        all_res = self.admin.get('/api/vendors/food-categories/', {'type': 'bakery', 'all': '1'})
        self.assertIn('Chocolates', [c['name'] for c in all_res.data['categories']])

    def test_rename_delete_and_duplicates(self):
        cat = FoodCategory.objects.get(business_type='cafe', name='Pasta')
        dup = self.admin.patch(f'/api/vendors/food-categories/admin/categories/{cat.id}/', {'name': 'pizza'}, format='json')
        self.assertEqual(dup.status_code, 400)
        self.admin.patch(f'/api/vendors/food-categories/admin/categories/{cat.id}/', {'name': 'Pasta & Noodles'}, format='json')
        self.assertIn('Pasta & Noodles', self.names('cafe'))
        sub_id = cat.subcategories.first().id
        self.assertEqual(self.admin.delete(f'/api/vendors/food-categories/admin/subcategories/{sub_id}/').status_code, 200)
        self.assertEqual(self.admin.delete(f'/api/vendors/food-categories/admin/categories/{cat.id}/').status_code, 200)
        self.assertNotIn('Pasta & Noodles', self.names('cafe'))

    def test_only_admin_can_change(self):
        res = self.seller.post('/api/vendors/food-categories/admin/categories/',
                               {'business_type': 'restaurant', 'name': 'X'}, format='json')
        self.assertEqual(res.status_code, 403)
        res = APIClient().get('/api/vendors/food-categories/', {'type': 'restaurant', 'all': '1'})
        self.assertTrue(all(c['is_active'] for c in res.data['categories']))
