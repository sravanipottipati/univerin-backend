"""Multi-shop cart, step 3a: the admin order page, reports and bills. Also the payment/failed fix."""
import io
import zipfile
from decimal import Decimal as D

import openpyxl
from django.test import TestCase, override_settings
from django.utils import timezone
from reportlab import rl_config

from adminpanel.test_dashboard import API, signed_in
from invoices.test_v2 import text
from orders.models import MultiShopCheckout, Order, Refund
from orders.refund_service import transition_order_with_refund
from orders.test_multi_shop_payment import Setup
from users.models import User
from vendors.models import Vendor


@override_settings(DEBUG=False)
class MultiShopAdminTests(Setup, TestCase):
    def setUp(self):
        super().setUp()
        old = rl_config.pageCompression
        rl_config.pageCompression = 0      # so the test can read the PDF text
        self.addCleanup(setattr, rl_config, 'pageCompression', old)
        Vendor.objects.filter(pk=self.shops[2].pk).update(town='Kavali')
        Vendor.objects.exclude(pk=self.shops[2].pk).update(town='Nellore')
        self.orders = self.paid()
        self.admin = signed_in('super_admin', scope_all=True)

    def report(self, kind, **params):
        return self.admin.get(API + f'reports/{kind}/', params).data

    # ── admin order page ─────────────────────────────────────────────────────
    def test_order_page_shows_the_whole_payment(self):
        bakery = self.orders[1]
        transition_order_with_refund(bakery.pk, target_status='rejected')
        self.send_refunds()
        d = self.admin.get(API + f'orders/{self.orders[0].pk}/').data['multi_shop']
        self.assertEqual((d['status'], d['total'], d['platform_fee'], d['platform_gst']), ('active', '507.20', '10.00', '1.80'))
        self.assertEqual({o['shop']: o['total'] for o in d['orders']},
                         {'Restaurant': '210.90', 'Bakery': '158.10', 'Juice': '126.40'})
        self.assertEqual([o['refund'] for o in d['orders'] if o['refund']], [{'stage': 'paid', 'amount': '158.10'}])
        self.assertEqual((d['hidden_orders'], d['platform_fee_returned']), (0, False))
        self.assertTrue(all(o['multi_shop'] for o in self.admin.get(API + 'orders/').data['orders']))

    def test_town_admin_does_not_see_orders_of_other_towns(self):
        c = signed_in('town_admin', towns=['Kavali'], email='t@univerin.in')
        d = c.get(API + f'orders/{self.orders[2].pk}/').data['multi_shop']
        self.assertEqual(([o['shop'] for o in d['orders']], d['hidden_orders']), (['Juice'], 2))

    def test_normal_order_has_no_multi_shop_part(self):
        o = Order.objects.create(buyer=self.buyer, vendor=self.shops[0], total_amount=1, delivery_address='A')
        self.assertIsNone(self.admin.get(API + f'orders/{o.pk}/').data['multi_shop'])

    # ── reports ──────────────────────────────────────────────────────────────
    def test_platform_fee_is_counted_once(self):
        self.assertEqual(self.report('business')['summary']['gmv'], '507.20')
        s = self.report('finance')['summary']
        self.assertEqual((s['gmv'], s['platform_fees'], s['commission']), ('507.20', '10.00', '38.00'))
        self.assertEqual(s['univerin_revenue'], '48.00')
        self.assertEqual(self.admin.get(API + 'dashboard/').data['kpis']['sales']['value'], '507.20')
        # Town by town the parts still add up to the whole.
        self.assertEqual(sum(D(r['GMV (₹)']) for r in self.report('finance')['table']), D('507.20'))
        parts = [D(self.report('finance', town=t)['summary']['platform_fees']) for t in ('Nellore', 'Kavali')]
        self.assertEqual(sorted(parts), [D('0.00'), D('10.00')])

    def test_dashboard_trend_has_the_fee(self):
        d = self.admin.get(API + 'dashboard/').data
        self.assertEqual(sum(D(t['sales']) for t in d['trend']), D('507.20'))

    def test_fee_stays_when_one_shop_cancels_and_goes_when_all_do(self):
        for left, o in zip(('296.30', '138.20', '0.00'), self.orders):
            transition_order_with_refund(o.pk, target_status='cancelled')
            s = self.report('finance')['summary']
            self.assertEqual(s['gmv'], left)
        self.assertEqual(s['platform_fees'], '0.00')

    # ── bills ────────────────────────────────────────────────────────────────
    def test_bills(self):
        bill = text(self.client.get(f'/api/invoices/buyer/{self.orders[0].pk}/'))
        self.assertIn('Rs.210.90', bill)
        self.assertIn('platform fee bill', bill)
        self.assertNotIn('Rs.0.00', bill)
        whole = text(self.client.get(f'/api/invoices/multi/{self.parent.pk}/'))
        for part in ('Rs.10.00', 'Rs.11.80', 'Rs.210.90', 'Rs.158.10', 'Rs.126.40', 'Rs.507.20', 'PROVISIONAL'):
            self.assertIn(part, whole)
        seller = self.login(self.shops[0].user)
        self.assertEqual(seller.get(f'/api/invoices/multi/{self.parent.pk}/').status_code, 404)

    def test_gst_downloads_include_the_platform_fee(self):
        Order.objects.update(status='delivered')
        boss = self.login(User.objects.create(full_name='S', phone_number='9000000798', user_type='buyer', is_staff=True,
                                              is_admin=True))
        now = timezone.localdate()
        month = {'month': now.month, 'year': now.year}
        r = boss.get('/api/invoices/export/platform-zip/', month)
        self.assertEqual(r.status_code, 200)
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        self.assertEqual((len(names), sum(n.startswith('platform_fee_') for n in names)), (4, 1))
        sheet = openpyxl.load_workbook(io.BytesIO(boss.get('/api/invoices/export/admin/', month).content)).worksheets[0]
        gst = [c for row in sheet.iter_rows(values_only=True) for c in row if c == 'Rs.0.90']
        self.assertEqual(len(gst), 2)      # CGST and SGST of the one platform fee

    def test_credit_note_has_no_platform_fee_of_its_own(self):
        transition_order_with_refund(self.orders[1].pk, target_status='cancelled')
        note = text(self.client.get(f'/api/invoices/credit-note/{self.orders[1].pk}/', {'type': 'PLATFORM_TO_BUYER'}))
        self.assertNotIn('Rs.10.00', note)

    # ── payment/failed ───────────────────────────────────────────────────────
    def test_paid_order_can_never_become_cash(self):
        o = self.orders[0]
        url = '/api/orders/payment/failed/'
        self.assertEqual(self.client.post(url, {'order_id': str(o.pk)}, format='json').status_code, 200)
        o.refresh_from_db()
        self.assertEqual(o.payment_mode, 'online')
        transition_order_with_refund(o.pk, target_status='cancelled')
        self.assertTrue(Refund.objects.filter(order=o, processing_state='reserved').exists())
        unpaid = Order.objects.create(buyer=self.buyer, vendor=self.shops[0], total_amount=1, delivery_address='A',
                                      payment_mode='online')
        self.client.post(url, {'order_id': str(unpaid.pk)}, format='json')
        unpaid.refresh_from_db()
        self.assertEqual(unpaid.payment_mode, 'cod')      # as before
