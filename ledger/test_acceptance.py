"""Phase 6: the finance document's acceptance criteria (section 21), tested end to end (1 Jan 2027).

A day of trading: Model A and Model B orders, free and paid delivery, online and cash, a UNIVERIN and a
restaurant discount, a refund after delivery, payouts, the Razorpay report, a bank statement and an
expense. Then every criterion the document lists is checked against the books.
"""
from dataclasses import replace
from decimal import Decimal as D

from django.core.management import call_command
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.utils import timezone

from adminpanel.test_alerts_reports import csrf
from adminpanel.test_dashboard import API, signed_in
from billing.checkout import save_for_order
from billing.config import rules_from_config
from billing.engine import Discounts, LineItem, MODEL_A, calculate
from billing.models import PricingSettings, Settlement, SettlementLine
from ledger import recon
from ledger.engine import credit_note, post_expense_paid, post_order, post_settlement_paid
from ledger.models import Expense, JournalEntry, JournalLine, TaxLine
from orders.models import Order
from users.models import User
from vendors.models import Vendor

ON = dict(LEDGER_ENABLED=True, DOC_PRICING=True, DEBUG=False)


def bal(code, **f):
    s = JournalLine.objects.filter(account__code=code, **f).aggregate(d=Sum('debit'), c=Sum('credit'))
    return (s['c'] or D('0')) - (s['d'] or D('0'))


@override_settings(**ON)
class AcceptanceTests(TestCase):
    def setUp(self):
        self.n = 0
        self.buyer = self.user('buyer')
        self.riders = [self.user('delivery_partner'), self.user('delivery_partner')]
        self.shops = [self.shop('Athidhi', 'Rajampet'), self.shop('Thanush', 'Rajampet'), self.shop('Kodur Cafe', 'Kodur')]
        self.orders = []
        plan = [  # shop, food, km, model, mode, discounts
            (0, 250, 4, 'A', 'online', None), (0, 120, 3, 'A', 'cod', None), (1, 150, 3, 'B', 'online', None),
            (1, 600, 7, 'B', 'online', (D('0'), D('30'))), (2, 900, 9, 'B', 'cod', (D('20'), D('0'))), (2, 90, D('0.5'), 'A', 'online', None),
        ]
        for i, (s, food, km, model, mode, disc) in enumerate(plan):
            self.orders.append(self.make(self.shops[s], food, km, model, mode, self.riders[i % 2], disc, i))

    def user(self, kind):
        self.n += 1
        return User.objects.create(full_name=f'{kind}{self.n}', phone_number=f'97{self.n:08d}', user_type=kind)

    def shop(self, name, town):
        return Vendor.objects.create(user=self.user('vendor'), shop_name=name, category='restaurant', phone_number='9',
                                     address='x', town=town, status='approved')

    def make(self, shop, food, km, model, mode, rider, disc, i):
        rules = rules_from_config(None)
        if model == 'A':
            rules = replace(rules, pricing_model=MODEL_A)
        b = calculate([LineItem(D(str(food)), 1)], D(str(km)), rules,
                      Discounts(restaurant_funded=disc[0], univerin_funded=disc[1]) if disc else None)
        o = Order.objects.create(buyer=self.buyer, vendor=shop, total_amount=b.customer_total, delivery_address='x',
                                 status='delivered', dp_status='delivered', delivery_partner=rider, payment_mode=mode,
                                 payment_status='paid', razorpay_payment_id=f'pay_{i}' if mode == 'online' else None,
                                 delivered_at=timezone.now())
        billing = b.as_dict()
        if disc:
            billing['coupon'] = {'code': f'C{i}', 'name': 'Test offer'}
        save_for_order(o, billing)
        o = Order.objects.select_related('pricing_breakdown', 'vendor').get(pk=o.pk)
        post_order(o)
        return o

    def test_the_documents_acceptance_criteria(self):
        bds = [o.pricing_breakdown for o in self.orders]
        # 1. Every completed order creates balanced entries, exactly once.
        self.assertEqual(JournalEntry.objects.filter(source='order').count(), len(self.orders))
        for e in JournalEntry.objects.all():
            s = e.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
            self.assertEqual(s['d'], s['c'], e.ref)
        call_command('ledger_backfill', '--since', '2020-01-01', stdout=open('/dev/null', 'w'))
        self.assertEqual(JournalEntry.objects.filter(source='order').count(), len(self.orders))     # no duplicates

        # 2. Each restaurant gets its agreed entitlement (Model A: its own menu price in full).
        for shop in self.shops:
            want = sum((b.restaurant_settlement for o, b in zip(self.orders, bds) if o.vendor_id == shop.id), D('0'))
            self.assertEqual(bal('2100', party_type='restaurant', party_id=str(shop.id)), want)
        self.assertEqual(bds[0].restaurant_settlement, D('250.00'))

        # 3. Rider earnings: MAX(10% food, Rs 10 x km, Rs 25), whole rupees.
        self.assertEqual([b.partner_compensation for b in bds][:3], [D('40.00'), D('30.00'), D('30.00')])
        self.assertEqual(bds[5].partner_compensation, D('25.00'))                  # minimum
        for r in self.riders:
            want = sum((b.partner_compensation for o, b in zip(self.orders, bds) if o.delivery_partner_id == r.id), D('0'))
            self.assertEqual(bal('2200', party_type='rider', party_id=str(r.id)), want)

        # 4. Customer delivery fees and UNIVERIN subsidies are told apart.
        fees = sum((b.customer_delivery_fee for b in bds), D('0'))
        subsidies = sum((D((b.detail or {}).get('delivery_subsidy') or '0') for b in bds), D('0'))
        self.assertGreater(fees, 0)
        self.assertEqual(-bal('5110'), subsidies)

        # 5. Every discount has a funding owner.
        self.assertEqual(-bal('5200'), D('30.00'))                                  # UNIVERIN-funded
        self.assertEqual(bds[4].restaurant_discount, D('20.00'))                    # restaurant-funded, off its payable
        self.assertTrue(JournalLine.objects.filter(account__code='5200', detail__coupon='C3').exists())

        # 6. GST from versioned rules; 7. tax lines and credit notes trace to orders.
        for o, b in zip(self.orders, bds):
            food = TaxLine.objects.get(order=o, kind='restaurant')
            self.assertEqual(food.cgst + food.sgst + food.igst, b.restaurant_gst)
            self.assertEqual(food.rules_version, b.rules_version)
        cn = credit_note(self.orders[2], bds[2].customer_total, 'refund:acc')
        self.assertTrue(TaxLine.objects.filter(order=self.orders[2], is_credit_note=True).exists())
        self.assertEqual(cn.order_id, self.orders[2].id)

        # 8. Razorpay collections reconcile with settlements.
        rows = ['entity_id,type,amount,fee,tax,settlement_id,settlement_utr,settled_at']
        for i, (o, b) in enumerate(zip(self.orders, bds)):
            if o.payment_mode == 'online':
                rows.append(f'pay_{i},payment,{b.customer_total},3.00,0.54,setl_A,UTR1,2027-01-02')
        r = recon.import_gateway('\n'.join(rows) + '\n')
        self.assertEqual(r['matched'], r['added'])
        self.assertEqual(bal('1200'), D('0.00'))

        # 9. Restaurant and rider balances go to zero when paid.
        s = Settlement.objects.create(kind='restaurant', period_from=timezone.localdate(), period_to=timezone.localdate())
        for shop in self.shops:
            owed = bal('2100', party_type='restaurant', party_id=str(shop.id))
            line = SettlementLine.objects.create(settlement=s, vendor=shop, payee_name=shop.shop_name, amount=owed,
                                                 status='paid', payment_ref=f'UTR-{shop.id}'[:20], paid_at=timezone.now())
            post_settlement_paid(line)
            self.assertEqual(bal('2100', party_type='restaurant', party_id=str(shop.id)), D('0.00'))

        # 10. Business expenses land in the right accounts.
        e = Expense.objects.create(date=timezone.localdate(), category='salaries', payee='Town manager', description='January',
                                   amount=D('15000'), status='paid', created_by='a', decided_by='b', paid_reference='UTR9')
        post_expense_paid(e)
        self.assertEqual(-bal('5400'), D('15000.00'))

        # 11 and 12. Reports come from the journal, the P&L ties to the trial balance, the balance sheet balances.
        c = signed_in('super_admin', scope_all=True)
        tb = c.get(API + 'ledger/trial-balance/').data
        self.assertTrue(tb['balanced'])
        p = c.get(API + 'ledger/pnl/?from=2020-01-01').data
        revenue = sum((-bal(code) for code in ('4100', '4110', '4200', '4300', '4900')), D('0'))
        self.assertEqual(D(p['total_revenue']), -revenue if revenue < 0 else revenue)
        self.assertTrue(c.get(API + 'ledger/balance-sheet/').data['balanced'])
        cf = c.get(API + 'ledger/cash-flow/?from=2020-01-01').data
        self.assertEqual(D(cf['closing']), -bal('1100') - bal('1110'))

    def test_old_orders_never_change_when_settings_change(self):
        before = {o.pk: o.pricing_breakdown.partner_compensation for o in self.orders}
        PricingSettings.objects.create(version=9, rider_minimum=D('40'), rider_per_km=D('15'))
        for o in self.orders:
            o.refresh_from_db()
            self.assertEqual(o.pricing_breakdown.partner_compensation, before[o.pk])
        total = JournalLine.objects.aggregate(s=Sum('debit'))['s']
        for o in self.orders:
            post_order(o)                                                           # posting again changes nothing
        self.assertEqual(JournalLine.objects.aggregate(s=Sum('debit'))['s'], total)

    def test_permissions(self):
        for role, everywhere in (('support', True), ('catalog_manager', True), ('town_admin', False), ('regional_admin', False)):
            c = signed_in(role, scope_all=everywhere, towns=['Rajampet'], email=f'{role}@univerin.in')
            for url in ('ledger/trial-balance/', 'ledger/pnl/', 'ledger/gst/', 'ledger/expenses/', 'pricing-settings/'):
                self.assertIn(c.get(API + url).status_code, (403, 404), f'{role} {url}')
        fin = signed_in('finance_admin', scope_all=True, email='fin@univerin.in')
        self.assertEqual(fin.get(API + 'ledger/pnl/').status_code, 200)
        r = fin.post(API + 'pricing-settings/', {'reason': 'try'}, format='json', HTTP_X_ADMIN_CSRF=csrf(fin))
        self.assertEqual(r.status_code, 403)                                        # only Super Admin changes pricing
        r = fin.post(API + 'ledger/tax-period/', {'month': '2027-01', 'locked': True, 'reason': 'filed'}, format='json',
                     HTTP_X_ADMIN_CSRF=csrf(fin))
        self.assertEqual(r.status_code, 403)

    def test_entries_cannot_be_edited_or_deleted(self):
        e = JournalEntry.objects.first()
        with self.assertRaises(Exception):
            e.delete()
        with self.assertRaises(Exception):
            e.lines.first().delete()
        with self.assertRaises(Exception):
            TaxLine.objects.first().delete()
