from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Vendor

URL = '/api/vendors/myshop/'


class EditProfileTests(TestCase):
    """What a seller gives at registration must show, and save, in Edit profile."""

    def setUp(self):
        self.user = User.objects.create(full_name='Ravi', phone_number='9950000002', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.user, shop_name='Shop', category='restaurant', phone_number='9',
                                          address='x', town='Hosur', state='Tamil Nadu', estimated_delivery_time=45)
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def test_shows_registered_details(self):
        d = self.c.get(URL).data
        self.assertEqual((d['state'], d['estimated_delivery_time'], d['owner_name']), ('Tamil Nadu', 45, 'Ravi'))

    def test_saves_changes(self):
        r = self.c.patch(URL, {'state': 'Karnataka', 'estimated_delivery_time': 60, 'owner_name': ' Ravi Kumar '}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['vendor']['owner_name'], 'Ravi Kumar')
        self.shop.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual((self.shop.state, self.shop.estimated_delivery_time, self.user.full_name), ('Karnataka', 60, 'Ravi Kumar'))

    def test_old_app_cannot_reset_delivery_time(self):
        r = self.c.patch(URL, {'delivery_time': '30 mins'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.shop.refresh_from_db()
        self.assertEqual(self.shop.estimated_delivery_time, 45)

    def test_rejects_bad_values(self):
        for bad in ({'estimated_delivery_time': 0}, {'estimated_delivery_time': 'soon'}, {'owner_name': '  '}):
            self.assertEqual(self.c.patch(URL, bad, format='json').status_code, 400, bad)
