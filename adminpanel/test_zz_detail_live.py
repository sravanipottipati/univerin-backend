"""The restaurant page works with the launch switches on (29 Dec 2026: crashed with the new billing on)."""
from django.test import TestCase, override_settings

from users.models import User
from vendors.models import Vendor
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False, BILLING_V2_ENABLED=True, FREE_DELIVERY_RIDER_PAY_ENABLED=True)
class RestaurantPageWithNewBilling(TestCase):
    def test_detail_opens(self):
        u = User.objects.create(full_name='O', phone_number='9100077777', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        r = signed_in('super_admin', scope_all=True).get(API + f'restaurants/{v.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r.data['min_order'], r'^\d+\.\d\d$')
