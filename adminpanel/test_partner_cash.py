from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import PartnerEarning
from orders.models import Notification, Order
from users.models import User
from vendors.models import Vendor

from .alerts import find_problems
from .models import AuditLog
from .partner_cash import partner_rows, run_daily_reminders
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class PartnerCashTests(TestCase):
    def setUp(self):
        buyer = User.objects.create(full_name='B', phone_number='9950000001', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9950000002', user_type='vendor')
        self.dp = User.objects.create(full_name='Ravi', phone_number='9950000003', user_type='delivery_partner', town='Kodur')
        self.shop = Vendor.objects.create(user=owner, shop_name='Kodur Meals', category='restaurant', phone_number='9', address='x',
                                          town='Kodur', bank_account_number='123456789012', bank_ifsc_code='SBIN0001')
        self.two_days = timezone.now() - timedelta(days=2)
        self.orders = []
        for mode, total in (('cod', '1500'), ('cod', '900'), ('online', '300')):
            o = Order.objects.create(buyer=buyer, vendor=self.shop, total_amount=Decimal(total), subtotal=Decimal(total),
                                     delivery_fee=Decimal('25'), status='delivered', dp_status='delivered', delivery_address='x',
                                     payment_mode=mode, delivery_partner=self.dp)
            Order.objects.filter(pk=o.pk).update(delivered_at=self.two_days)
            self.orders.append(o)
        PartnerEarning.objects.create(order=self.orders[2], partner=self.dp, town='Kodur', base_pay=Decimal('30'),
                                      incentive=Decimal('0'), total=Decimal('30'), delivered_at=self.two_days)

    def admin(self, role='super_admin', **kw):
        c = signed_in(role, scope_all=True, **kw) if 'towns' not in kw else signed_in(role, **kw)
        return c, {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}

    def test_cash_held_matches_the_partner_app(self):
        c, h = self.admin()
        d = c.get(API + 'partner-cash/').data
        row = d['rows'][0]
        self.assertEqual((d['limit'], d['total'], d['over']), ('2000.00', '2400.00', 1))
        self.assertEqual((row['name'], row['cash'], row['orders'], row['days'], row['over_limit']), ('Ravi', '2400.00', 2, 2, True))
        app = APIClient(); app.force_authenticate(self.dp)
        from billing.earnings import partner_balance
        self.assertEqual(partner_balance(self.dp)['cash_in_hand'], row['cash'])
        self.assertIn('Ravi', c.get(API + 'partner-cash/?download=csv').content.decode())

    def test_paid_settlement_clears_the_cash(self):
        c, h = self.admin()
        day = timezone.localdate() - timedelta(days=2)
        r = c.post(API + 'settlements/', {'kind': 'partner', 'from': str(day), 'to': str(day)}, format='json', **h)
        sid, line = r.data['settlement']['id'], r.data['settlement']['lines'][0]
        self.assertEqual(line['amount'], '-2320.00')                       # pay 25+25+30 = 80, cash 2400 → owes 2320
        self.assertEqual(len(c.get(API + 'partner-cash/').data['rows']), 1)  # still held until paid
        c.post(API + f'settlements/{sid}/approve/', format='json', **h)
        self.assertEqual(c.post(API + f"settlements/{sid}/lines/{line['id']}/paid/", {'reference': 'CASH-OFFICE-1'}, format='json', **h).status_code, 200)
        self.assertEqual(c.get(API + 'partner-cash/').data['rows'], [])

    def test_limit_alert_and_reminders(self):
        c, h = self.admin()
        self.assertIn(f'partner_cash:{self.dp.pk}', find_problems())
        self.assertEqual(c.post(API + 'partner-cash/limit/', {'amount': '50'}, format='json', **h).status_code, 400)
        self.assertEqual(c.post(API + 'partner-cash/limit/', {'amount': '3000'}, format='json', **h).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='partner_cash_limit_changed').exists())
        self.assertNotIn(f'partner_cash:{self.dp.pk}', find_problems())
        self.assertEqual(c.post(API + f'partner-cash/{self.dp.pk}/remind/', format='json', **h).status_code, 200)
        self.assertEqual(Notification.objects.filter(user=self.dp).count(), 1)
        ten = timezone.localtime().replace(hour=11)
        self.assertEqual(run_daily_reminders(ten), 0)                     # switch off
        with self.settings(PARTNER_CASH_REMINDERS_ENABLED=True):
            self.assertEqual(run_daily_reminders(ten), 1)
            self.assertEqual(run_daily_reminders(ten), 0)                 # once a day
        self.assertEqual(Notification.objects.filter(user=self.dp).count(), 2)

    def test_town_admins_see_only_their_towns(self):
        c, h = self.admin('town_admin', towns=['Rajampet'])
        self.assertEqual(c.get(API + 'partner-cash/').data['rows'], [])
        self.assertEqual(c.post(API + 'partner-cash/limit/', {'amount': '3000'}, format='json', **h).status_code, 403)
        self.assertEqual(len(partner_rows({'kodur'})), 1)
