from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from delivery_partner.models import DeliveryPartner
from orders.models import Order, Refund
from users.models import User
from vendors.models import Vendor

from .alerts import scan
from .models import Alert
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class AlertsTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9900000001', user_type='buyer')
        u = User.objects.create(full_name='O', phone_number='9900000002', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Nellore')
        u2 = User.objects.create(full_name='O2', phone_number='9900000003', user_type='vendor')
        self.kshop = Vendor.objects.create(user=u2, shop_name='Tiffins', category='restaurant', phone_number='9', address='x', town='Kavali')
        self.stuck = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('300'), status='preparing',
                                          delivery_address='x', payment_mode='cod')
        Order.objects.filter(pk=self.stuck.pk).update(created_at=timezone.now() - timedelta(minutes=25))

    def test_scan_opens_and_auto_resolves(self):
        scan()
        kinds = set(Alert.objects.filter(status='open').values_list('kind', flat=True))
        self.assertIn('unassigned_order', kinds)
        self.assertIn('insufficient_partners', kinds)
        crit = Alert.objects.get(kind='unassigned_order')
        self.assertEqual(crit.severity, 'critical')
        scan()  # no duplicates
        self.assertEqual(Alert.objects.filter(kind='unassigned_order').count(), 1)
        # Partner comes online and takes the order -> both alerts close by themselves.
        dp_user = User.objects.create(full_name='DP', phone_number='9900000004', user_type='delivery_partner', town='Nellore')
        DeliveryPartner.objects.create(user=dp_user, status='approved', is_online=True)
        Order.objects.filter(pk=self.stuck.pk).update(delivery_partner=dp_user, dp_status='accepted')
        scan()
        self.assertEqual(Alert.objects.get(kind='unassigned_order').status, 'resolved')
        self.assertEqual(Alert.objects.get(kind='insufficient_partners').status, 'resolved')

    def test_town_scope_and_resolve_with_note(self):
        scan()
        kavali = signed_in('town_admin', towns=['Kavali'], email='k@univerin.in')
        kavali_alerts = kavali.get(API + 'alerts/').data['alerts']
        self.assertEqual({a['town'] for a in kavali_alerts}, {'Kavali'})  # only its own town
        self.assertEqual({a['kind'] for a in kavali_alerts}, {'documents'})  # Tiffins has no FSSAI photo
        nellore = signed_in('town_admin', towns=['Nellore'], email='n@univerin.in')
        alerts = nellore.get(API + 'alerts/').data['alerts']
        self.assertTrue(alerts)
        self.assertEqual(alerts[0]['severity'], 'critical')  # most serious first
        aid = alerts[0]['id']
        self.assertEqual(nellore.post(API + f'alerts/{aid}/resolve/', {'note': ''}, format='json',
                                      HTTP_X_ADMIN_CSRF=csrf(nellore)).status_code, 400)
        r = nellore.post(API + f'alerts/{aid}/resolve/', {'note': 'Called Somu, he took it'}, format='json',
                         HTTP_X_ADMIN_CSRF=csrf(nellore))
        self.assertEqual(r.status_code, 200)


@override_settings(DEBUG=False)
class ReportTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9910000001', user_type='buyer')
        self.buyer2 = User.objects.create(full_name='B2', phone_number='9910000005', user_type='buyer')
        u = User.objects.create(full_name='O', phone_number='9910000002', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Nellore')
        for amt, st, b in (('500', 'delivered', self.buyer), ('300', 'delivered', self.buyer), ('200', 'cancelled', self.buyer2)):
            Order.objects.create(buyer=b, vendor=self.shop, total_amount=Decimal(amt), subtotal=Decimal(amt) - 40,
                                 commission_amount=(Decimal(amt) - 40) / 10, platform_fee=Decimal('10'),
                                 status=st, delivery_address='x', payment_mode='cod')

    def test_business(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'reports/business/').data
        s = d['summary']
        self.assertEqual((s['orders'], s['completed'], s['gmv'], s['new_buyers']), (3, 2, '800.00', 2))
        self.assertEqual(s['repeat_buyers'], 1)
        self.assertEqual(d['table'][0]['Town'], 'Nellore')

    def test_finance_keeps_gmv_and_revenue_apart(self):
        c = signed_in('super_admin', scope_all=True)
        s = c.get(API + 'reports/finance/').data['summary']
        self.assertEqual(s['gmv'], '800.00')
        self.assertEqual(s['commission'], '72.00')            # (460 + 260) x 10%
        self.assertEqual(s['univerin_revenue'], '92.00')      # + 2 x ₹10 platform fee
        self.assertNotEqual(s['gmv'], s['univerin_revenue'])

    def test_permissions_and_csv(self):
        support = signed_in('support', scope_all=True, email='s@univerin.in')
        self.assertEqual(support.get(API + 'reports/finance/').status_code, 403)  # no finance.view
        analyst = signed_in('analytics_viewer', scope_all=True, email='a@univerin.in')
        self.assertEqual(analyst.get(API + 'reports/business/').status_code, 200)
        self.assertEqual(analyst.get(API + 'reports/finance/').status_code, 403)
        self.assertEqual(analyst.get(API + 'reports/business/?download=csv').status_code, 403)
        boss = signed_in('super_admin', scope_all=True, email='b@univerin.in')
        r = boss.get(API + 'reports/restaurants/?download=csv')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r['Content-Type'])
        self.assertIn('Biryani', r.content.decode('utf-8-sig'))

    def test_bad_dates(self):
        boss = signed_in('super_admin', scope_all=True)
        self.assertEqual(boss.get(API + 'reports/business/?from=2026-12-10&to=2026-12-01').status_code, 400)
