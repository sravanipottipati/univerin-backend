from django.test import TestCase, override_settings

from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class CatalogManagerTests(TestCase):
    """Founder, 24 Dec 2026: the Catalog Manager sees only the restaurants of their towns and adds menus."""
    def setUp(self):
        def shop(phone, name, town):
            u = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
            return Vendor.objects.create(user=u, shop_name=name, category='restaurant', phone_number='9', address='x', town=town,
                                         bank_account_number='123456789012', bank_ifsc_code='SBIN0001', gstin='37ABCDE1234F1Z5')
        self.mine, self.other = shop('9980000001', 'Rajampet Biryani', 'Rajampet'), shop('9980000002', 'Kodur Meals', 'Kodur')
        buyer = User.objects.create(full_name='B', phone_number='9980000003', user_type='buyer')
        Order.objects.create(buyer=buyer, vendor=self.mine, total_amount=500, status='delivered', delivery_address='x', payment_mode='cod')
        self.c = signed_in('catalog_manager', towns=['Rajampet'])

    def test_only_shop_details_and_menu(self):
        d = self.c.get(API + f'restaurants/{self.mine.pk}/').data
        self.assertEqual(d['shop_name'], 'Rajampet Biryani')
        self.assertTrue(d['can_menu'])
        self.assertFalse(d['can_manage'])
        for hidden in ('last_30_days', 'recent_orders', 'compliance', 'billing_model', 'login_number'):
            self.assertIsNone(d[hidden], hidden)
        self.assertEqual(self.c.get(API + f'restaurants/{self.mine.pk}/menu/').status_code, 200)

    def test_no_business_pages_and_only_their_towns(self):
        for page in ('dashboard/', 'orders/', 'reports/business/', 'settlements/', 'partner-cash/', 'buyers/'):
            self.assertEqual(self.c.get(API + page).status_code, 403, page)
        self.assertEqual(self.c.get(API + f'restaurants/{self.other.pk}/').status_code, 404)
        names = [r['shop_name'] for r in self.c.get(API + 'restaurants/').data['restaurants']]
        self.assertEqual(names, ['Rajampet Biryani'])

    def test_town_admin_still_sees_business(self):
        c = signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        d = c.get(API + f'restaurants/{self.mine.pk}/').data
        self.assertEqual(d['last_30_days']['orders'], 1)
        self.assertTrue(d['compliance']['bank_account'].endswith('9012'))
