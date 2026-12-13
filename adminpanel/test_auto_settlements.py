"""Automatic daily (T+1) settlements, Model A payouts and the bank payment file (13 Dec 2026)."""
from datetime import datetime, time, timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone

from billing.models import OrderPricingBreakdown, Settlement, SettlementOrder
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog
from .settlements import run_daily
from .test_dashboard import API, signed_in


def local(day, hour):
    return timezone.make_aware(datetime.combine(day, time(hour)))


@override_settings(DEBUG=False, AUTO_SETTLEMENTS_ENABLED=True)
class AutoSettlementTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.day = self.today - timedelta(days=1)
        self.buyer = User.objects.create(full_name='B', phone_number='9950000001', user_type='buyer')
        a_owner = User.objects.create(full_name='A', phone_number='9950000002', user_type='vendor')
        b_owner = User.objects.create(full_name='Bo', phone_number='9950000003', user_type='vendor')
        self.shop_a = Vendor.objects.create(user=a_owner, shop_name='Margin Meals', category='restaurant', phone_number='9',
                                            address='x', town='Kodur', pricing_model='A',
                                            bank_account_number='111122223333', bank_ifsc_code='SBIN0000001', bank_account_name='Margin Meals')
        self.shop_b = Vendor.objects.create(user=b_owner, shop_name='No Bank Biryani', category='restaurant', phone_number='9',
                                            address='x', town='Kodur')
        self.a = self.order(self.shop_a, model='A')
        self.b = self.order(self.shop_b, model='B')

    def order(self, shop, model):
        o = Order.objects.create(buyer=self.buyer, vendor=shop, total_amount=D('269.05'), subtotal=D('236.25'),
                                 status='delivered', delivery_address='x', payment_mode='online', payment_status='paid')
        Order.objects.filter(pk=o.pk).update(delivered_at=local(self.day, 13))
        common = dict(rules_version='t', engine_version='2', restaurant_discount=D('0'), univerin_discount=D('0'),
                      distance_km=D('1.5'), customer_delivery_fee=D('20'), delivery_taxable_value=D('20'),
                      delivery_gst=D('1'), platform_fee=D('10'), platform_gst=D('1.80'), gst_liability=D('14.05'))
        if model == 'A':
            OrderPricingBreakdown.objects.create(
                order=o, pricing_model='A', food_value=D('225'), food_taxable_value=D('225'), restaurant_gst=D('11.25'),
                commission=D('0'), commission_gst=D('0'), delivery_contribution=D('0'), customer_total=D('269.05'),
                partner_compensation=D('38'), restaurant_settlement=D('180'), univerin_revenue=D('37'),
                seller_food_value=D('180'), univerin_margin=D('45'), delivery_allocation=D('18'), remaining_margin=D('27'), **common)
        else:
            OrderPricingBreakdown.objects.create(
                order=o, pricing_model='B', food_value=D('180'), food_taxable_value=D('180'), restaurant_gst=D('9'),
                commission=D('18'), commission_gst=D('3.24'), delivery_contribution=D('18'), customer_total=D('222.70'),
                partner_compensation=D('38'), restaurant_settlement=D('140.76'), univerin_revenue=D('28'),
                seller_food_value=D('180'), **common)
        return o

    def test_daily_run_model_a_and_b_with_holds(self):
        self.assertEqual(run_daily(local(self.today, 5)), [])                 # before 6 AM: wait
        made = run_daily(local(self.today, 7))
        self.assertEqual([s.kind for s in made], ['restaurant'])              # no partner deliveries
        s = made[0]
        self.assertEqual((s.period_from, s.status, s.created_by), (self.day, 'approved', 'Automatic (daily)'))
        self.assertIn('5,000', s.approved_by)
        lines = {l.payee_name: l for l in s.lines.all()}
        a, b = lines['Margin Meals'], lines['No Bank Biryani']
        self.assertEqual((a.gross, a.deductions, a.amount, a.status), (D('180.00'), D('0.00'), D('180.00'), 'pending'))
        self.assertEqual(a.detail.get('model_a_orders'), 1)
        self.assertEqual((b.amount, b.status), (D('140.76'), 'on_hold'))     # Model B; no bank details → held
        self.assertIn('No bank details', b.hold_reason)
        self.assertEqual(SettlementOrder.objects.count(), 2)
        self.assertTrue(AuditLog.objects.filter(action='settlement_created', actor_role='system').exists())
        # Once a day only.
        self.assertEqual(run_daily(local(self.today, 9)), [])
        self.assertEqual(Settlement.objects.count(), 1)

    @override_settings(AUTO_SETTLEMENTS_ENABLED=False)
    def test_switched_off(self):
        self.assertEqual(run_daily(local(self.today, 7)), [])
        self.assertEqual(Settlement.objects.count(), 0)

    def test_bank_file_after_approval(self):
        s = run_daily(local(self.today, 7))[0]
        c = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        r = c.get(API + f'settlements/{s.id}/?download=bank')
        self.assertEqual(r.status_code, 200)
        text = r.content.decode('utf-8-sig')
        self.assertIn('111122223333', text)                                    # full account number for the bank
        self.assertIn('180.00', text)
        self.assertNotIn('No Bank Biryani', text)                              # held lines are left out
        self.assertTrue(AuditLog.objects.filter(action='settlement_bank_file').exists())

    def test_finance_report_counts_model_a_margin_as_revenue(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + f'reports/finance/?from={self.day}&to={self.today}').data['summary']
        self.assertEqual((d['commission'], d['model_a_margin'], d['model_a_delivery_allocation']), ('18.00', '27.00', '18.00'))
        self.assertEqual(d['univerin_revenue'], '65.00')                      # 18 + 27 + 10 + 10


    @override_settings(SETTLEMENT_AUTO_APPROVE_LIMIT=100)
    def test_lines_above_limit_wait_for_a_person(self):
        s = run_daily(local(self.today, 7))[0]
        a = s.lines.get(payee_name='Margin Meals')
        self.assertEqual(a.status, 'on_hold')                               # ₹180 > ₹100
        self.assertIn('Release', a.hold_reason)

    @override_settings(SETTLEMENT_AUTO_APPROVE_LIMIT=0)
    def test_no_auto_approval_when_limit_is_zero(self):
        s = run_daily(local(self.today, 7))[0]
        self.assertEqual(s.status, 'draft')

    def test_finance_report_delivery_funding(self):
        from billing.models import PartnerEarning
        rider = User.objects.create(full_name='Ravi', phone_number='9950000009', user_type='delivery_partner')
        at = local(self.day, 13)
        PartnerEarning.objects.create(order=self.a, partner=rider, base_pay=D('38'), incentive=D('10'), total=D('48'), delivered_at=at)
        PartnerEarning.objects.create(order=self.b, partner=rider, base_pay=D('38'), incentive=D('0'), total=D('38'), delivered_at=at)
        c = signed_in('super_admin', scope_all=True)
        f = c.get(API + f'reports/finance/?from={self.day}&to={self.today}').data['summary']['delivery_funding']
        self.assertEqual(f['customer_delivery_fees'], '40.00')
        self.assertEqual((f['restaurant_delivery_share_model_b'], f['univerin_allocation_model_a']), ('18.00', '18.00'))
        self.assertEqual((f['paid_to_riders'], f['of_which_bonuses'], f['extra_paid_by_univerin']), ('86.00', '10.00', '10.00'))
