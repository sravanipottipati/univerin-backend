from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import Order
from users.models import User
from vendors.models import Vendor


class OnTheWayTests(TestCase):
    def test_only_own_picked_up_orders_with_code(self):
        b = User.objects.create(full_name='B', phone_number='9000011101', user_type='buyer')
        other = User.objects.create(full_name='X', phone_number='9000011102', user_type='buyer')
        r = User.objects.create(full_name='Ravi', phone_number='9000011103', user_type='delivery_partner')
        o = User.objects.create(full_name='O', phone_number='9000011104', user_type='vendor')
        v = Vendor.objects.create(user=o, shop_name='Biryani House', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        mk = lambda buyer, dp_status, status='dispatched', otp='482913': Order.objects.create(
            buyer=buyer, vendor=v, total_amount=100, delivery_address='x', delivery_partner=r, dp_status=dp_status, status=status, delivery_otp=otp)
        mine = mk(b, 'picked_up')
        mk(b, 'accepted', status='preparing', otp=None)          # not picked up yet
        mk(b, 'delivered', status='delivered')                    # done
        mk(other, 'picked_up')                                   # someone else's
        c = APIClient(); c.force_authenticate(b)
        d = c.get('/api/orders/on-the-way/').data['orders']
        self.assertEqual([(x['id'], x['delivery_otp'], x['rider_name']) for x in d], [(str(mine.id), '482913', 'Ravi')])
        self.assertEqual(APIClient().get('/api/orders/on-the-way/').status_code, 401)
