from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from orders.models import Order, Review
from users.models import User
from vendors.models import Vendor


class RatingTests(TestCase):
    def setUp(self):
        owner = User.objects.create(full_name='O', phone_number='9850000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur')
        self.buyer = User.objects.create(full_name='B', phone_number='9850000002', user_type='buyer')
        self.dpu = User.objects.create(full_name='Ravi Kumar', phone_number='9850000003', user_type='delivery_partner', town='Kodur')
        self.dp = DeliveryPartner.objects.create(user=self.dpu, status='approved')
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def order(self, dp=True):
        return Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('100'), delivery_address='x',
                                    payment_mode='cod', status='delivered', dp_status='delivered',
                                    delivery_partner=self.dpu if dp else None)

    def test_review_with_partner_rating_and_tags(self):
        o = self.order()
        self.assertEqual(self.c.get(f'/api/orders/{o.id}/review/').data['partner_name'], 'Ravi')
        bad = self.c.post(f'/api/orders/{o.id}/review/', {'rating': 100}, format='json')
        self.assertEqual(bad.status_code, 400)
        r = self.c.post(f'/api/orders/{o.id}/review/', {'rating': 4, 'tags': ['Fresh Products'], 'dp_rating': 2,
                                                        'dp_tags': ['Late'], 'comment': 'Came 30 min late'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        rv = Review.objects.get()
        self.assertEqual((rv.tags, rv.dp_rating, rv.dp_tags, rv.delivery_partner_id), (['Fresh Products'], 2, ['Late'], self.dpu.id))

    def test_partner_rating_needs_a_partner(self):
        o = self.order(dp=False)
        r = self.c.post(f'/api/orders/{o.id}/review/', {'rating': 5, 'dp_rating': 5}, format='json')
        self.assertEqual(r.status_code, 400)

    @override_settings(DEBUG=False)
    def test_admin_sees_rating_and_low_rating_alert(self):
        from adminpanel.alerts import scan
        from adminpanel.models import Alert
        from adminpanel.test_dashboard import API, signed_in
        for _ in range(5):
            o = self.order()
            Review.objects.create(order=o, buyer=self.buyer, vendor=self.shop, rating=4, delivery_partner=self.dpu,
                                  dp_rating=2, dp_tags=['Late'])
        boss = signed_in('super_admin', scope_all=True)
        d = boss.get(f'/api/admin-panel/partners/{self.dp.id}/').data['rating']
        self.assertEqual((d['average'], d['count'], d['top_tags'][0]['tag']), (2.0, 5, 'Late'))
        lst = boss.get('/api/admin-panel/partners/').data['partners'][0]
        self.assertEqual((lst['rating'], lst['ratings']), (2.0, 5))
        scan()
        self.assertTrue(Alert.objects.filter(kind='partner_rating').exists())
        dpc = APIClient(); dpc.force_authenticate(self.dpu)
        self.assertEqual(dpc.get('/api/dp/earnings/').data['rating']['average'], 2.0)
