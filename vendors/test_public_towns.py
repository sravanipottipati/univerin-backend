from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from adminpanel.models import Town
from users.models import User
from vendors.models import Vendor


class PublicTownsTests(TestCase):
    def test_live_towns_with_open_counts(self):
        cache.clear()
        Town.objects.create(name='Rajampet', status='live')
        Town.objects.create(name='Kodur', status='planned')
        for i, on in enumerate((True, False)):
            u = User.objects.create(full_name='S', phone_number=f'900000097{i}', user_type='vendor')
            Vendor.objects.create(user=u, shop_name=f'S{i}', category='restaurant', phone_number='9', address='x', town='Rajampet', status='approved', is_open=on)
        rows = APIClient().get('/api/vendors/towns/').data['towns']
        self.assertEqual([(r['name'], r['slug'], r['shops'], r['open_now']) for r in rows], [('Rajampet', 'rajampet', 2, 1)])
