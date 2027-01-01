"""Monthly status, Gold Champion and festival milestones (Rewards Guide, 28 Dec 2026)."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings

from orders.models import Order, Review
from users.models import User
from vendors.models import Vendor

from .models import IncentiveRule, PartnerEarning, PartnerReward
from .monthly import close_festival_day, close_month, month_progress, run_daily, status_for

IST = ZoneInfo('Asia/Kolkata')


class MonthlyTests(TestCase):
    def setUp(self):
        u = User.objects.create(full_name='S', phone_number='9000002001', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='M', category='restaurant', phone_number='9', address='x', town='Rajampet', status='approved')
        self.buyer = User.objects.create(full_name='B', phone_number='9000002002', user_type='buyer')
        self.n = 0

    def rider(self, phone, town='Rajampet'):
        return User.objects.create(full_name=f'R{phone[-2:]}', phone_number=phone, user_type='delivery_partner', town=town)

    def deliver(self, rider, count, when, town='Rajampet', detail=None, rating=None):
        for _ in range(count):
            self.n += 1
            o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('100'), delivery_address='x', status='delivered',
                                     dp_status='delivered', delivery_partner=rider)
            PartnerEarning.objects.create(order=o, partner=rider, town=town, base_pay=D('30'), total=D('30'), delivered_at=when,
                                          incentive_detail=detail or [])
            if rating:
                r = Review.objects.create(order=o, buyer=self.buyer, vendor=self.shop, delivery_partner=rider, dp_rating=rating)
                Review.objects.filter(pk=r.pk).update(created_at=when)     # the rating belongs to that month

    def test_status_tiers(self):
        self.assertEqual(status_for(39), ('bronze', 0))
        self.assertEqual(status_for(40), ('silver', D('300')))
        self.assertEqual(status_for(100), ('gold', D('750')))

    def test_month_silver_gold_champion_and_quality_hold(self):
        when = datetime(2026, 12, 10, 13, 0, tzinfo=IST)
        silver, gold, gold2, poor = self.rider('9000002011'), self.rider('9000002012'), self.rider('9000002013'), self.rider('9000002014')
        self.deliver(silver, 45, when)
        self.deliver(gold, 120, when, rating=5)
        self.deliver(gold2, 105, when)
        self.deliver(poor, 110, when, rating=2)
        self.deliver(self.rider('9000002015'), 10, when)                     # bronze: nothing
        close_month(2026, 12)
        got = {(r.partner_id, r.kind): r for r in PartnerReward.objects.all()}
        self.assertEqual(got[(silver.pk, 'monthly')].amount, D('300'))
        self.assertEqual(got[(gold.pk, 'monthly')].amount, D('750'))
        self.assertEqual((got[(poor.pk, 'monthly')].status, got[(poor.pk, 'monthly')].reason_code), ('held', 'quality'))
        self.assertEqual(got[(gold.pk, 'champion')].amount, D('500'))
        self.assertEqual(PartnerReward.objects.filter(kind='champion').count(), 1)
        self.assertEqual(len(close_month(2026, 12)), 0)                         # safe to run again

    def test_festival_milestone_counts_only_festival_deliveries(self):
        day = datetime(2026, 12, 25, 10, 0, tzinfo=IST)
        rule = IncentiveRule.objects.create(kind='festival', name='Christmas', amount=D('20'), starts_at=day - timedelta(hours=10),
                                            ends_at=day + timedelta(days=1), milestones=[{'min': 8, 'amount': '100'}, {'min': 12, 'amount': '200'}])
        a, b = self.rider('9000002021'), self.rider('9000002022')
        fest = [{'kind': 'festival', 'rule_id': rule.id, 'amount': '20'}]
        self.deliver(a, 13, day, detail=fest)
        self.deliver(b, 7, day, detail=fest)
        self.deliver(b, 5, day)                                              # outside the festival rule
        close_festival_day(day.date())
        self.assertEqual([(r.partner_id, r.amount) for r in PartnerReward.objects.filter(kind='festival')], [(a.pk, D('200'))])

    @override_settings(MONTHLY_REWARDS_ENABLED=True)
    def test_run_daily_closes_last_month_once(self):
        r = self.rider('9000002031')
        self.deliver(r, 40, datetime(2026, 11, 20, 12, 0, tzinfo=IST))
        jan1 = datetime(2026, 12, 1, 1, 0, tzinfo=IST)
        self.assertEqual(len(run_daily(now=jan1)), 1)
        self.assertEqual(run_daily(now=jan1 + timedelta(hours=3)), [])
        p = month_progress(r)
        self.assertEqual((p['status'], p['next']['status']), ('bronze', 'silver'))

    @override_settings(MONTHLY_REWARDS_ENABLED=False)
    def test_off_makes_no_monthly(self):
        r = self.rider('9000002041')
        self.deliver(r, 50, datetime(2026, 11, 20, 12, 0, tzinfo=IST))
        run_daily(now=datetime(2026, 12, 1, 1, 0, tzinfo=IST))
        self.assertFalse(PartnerReward.objects.filter(kind='monthly').exists())


class TellSellersTests(TestCase):
    def test_once_per_seller(self):
        from io import StringIO
        from django.core.management import call_command
        from orders.models import Notification
        u = User.objects.create(full_name='S', phone_number='9000002901', user_type='vendor')
        Vendor.objects.create(user=u, shop_name='T', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        out = StringIO(); call_command('tell_sellers_new_billing', stdout=out)
        self.assertIn('1 seller(s) would get', out.getvalue())
        self.assertFalse(Notification.objects.exists())
        call_command('tell_sellers_new_billing', '--send', stdout=StringIO())
        call_command('tell_sellers_new_billing', '--send', stdout=StringIO())
        self.assertEqual(Notification.objects.filter(user=u, type='agreement').count(), 1)


    def test_worker_sends_once_in_the_daytime_when_billing_is_on(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from orders.models import Notification
        from billing.management.commands.tell_sellers_new_billing import send_once
        u = User.objects.create(full_name='S', phone_number='9000002902', user_type='vendor')
        Vendor.objects.create(user=u, shop_name='T2', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        night, day = datetime(2026, 12, 29, 4, 0, tzinfo=ZoneInfo('Asia/Kolkata')), datetime(2026, 12, 29, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        with self.settings(BILLING_V2_ENABLED=False):
            self.assertEqual(send_once(day), 0)
        with self.settings(BILLING_V2_ENABLED=True):
            self.assertEqual(send_once(night), 0)
            self.assertEqual(send_once(day), 1)
            self.assertEqual(send_once(day), 0)
        self.assertEqual(Notification.objects.filter(user=u).count(), 1)
