from django.test import TestCase, override_settings

from users.models import User
from vendors.models import Product, Vendor


@override_settings(DEBUG=False)
class Compressed(TestCase):
    def test_shop_list_is_gzipped_when_the_phone_accepts_it(self):
        u = User.objects.create(full_name='O', phone_number='9100012345', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='Rajampet',
                                  status='approved', latitude=14.19, longitude=79.16, is_open=True, is_visible=True)
        for i in range(40):
            Product.objects.create(vendor=v, name=f'Dish {i}', price=100, gst_percentage=5, category='Meals')
        r = self.client.get('/api/vendors/nearby/?latitude=14.19&longitude=79.16&town=Rajampet', HTTP_ACCEPT_ENCODING='gzip')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get('Content-Encoding'), 'gzip')
        plain = self.client.get('/api/vendors/nearby/?latitude=14.19&longitude=79.16&town=Rajampet')
        self.assertIsNone(plain.get('Content-Encoding'))          # old clients without gzip still work
