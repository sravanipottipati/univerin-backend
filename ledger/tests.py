"""Phase 1 Part B ledger (founder's finance document, 1 Jan 2027)."""
from dataclasses import replace
from decimal import Decimal as D

from django.db.models import Sum
from django.test import TestCase, override_settings
from django.utils import timezone

from billing.checkout import save_for_order
from billing.config import rules_from_config
from billing.engine import LineItem, MODEL_A, calculate
from ledger.engine import post_order, post_settlement_paid, reverse
from ledger.models import JournalEntry, JournalLine
from orders.models import Order
from users.models import User
from vendors.models import Vendor

ON = dict(LEDGER_ENABLED=True, DOC_PRICING=True)


def balance(code, **f):
    s = JournalLine.objects.filter(account__code=code, **f).aggregate(d=Sum('debit'), c=Sum('credit'))
    return (s['c'] or D('0')) - (s['d'] or D('0'))


@override_settings(**ON)
class LedgerTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000801', user_type='buyer')
        self.rider = User.objects.create(full_name='R', phone_number='9000000802', user_type='delivery_partner')
        u = User.objects.create(full_name='V', phone_number='9000000803', user_type='vendor')
        self.v = Vendor.objects.create(user=u, shop_name='Thanush', category='cafe', phone_number='9', address='x',
                                       town='Rajampet', status='approved')

    def order(self, food, km, model='B', mode='online'):
        rules = rules_from_config(None)
        if model == 'A':
            rules = replace(rules, pricing_model=MODEL_A)
        b = calculate([LineItem(D(str(food)), 1)], D(str(km)), rules)
        o = Order.objects.create(buyer=self.buyer, vendor=self.v, total_amount=b.customer_total, delivery_address='x',
                                 status='delivered', dp_status='delivered', delivery_partner=self.rider,
                                 payment_mode=mode, delivered_at=timezone.now())
        save_for_order(o, b.as_dict())
        return Order.objects.select_related('pricing_breakdown').get(pk=o.pk), b

    def test_model_b_small_order_balances_and_owes_the_right_people(self):
        o, b = self.order(150, 3)
        e = post_order(o)
        d = e.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(d['d'], d['c'])
        self.assertEqual(balance('2100'), b.restaurant_settlement)            # restaurant payable
        self.assertEqual(balance('2200'), D('30.00'))                          # rider MAX(15, 30, 25)
        self.assertEqual(balance('4100'), b.commission)                        # UNIVERIN commission
        self.assertEqual(post_order(o).pk, e.pk)                               # never twice
        self.assertEqual(JournalEntry.objects.count(), 1)

    def test_model_a_free_delivery_subsidy_and_markup(self):
        o, b = self.order(250, 4, model='A')                                   # buyer 300 >= 199: free
        post_order(o)
        self.assertEqual(balance('2100'), D('250.00'))                         # restaurant gets its own price
        self.assertEqual(-balance('5100'), D('25.00'))                         # 10% allocation is UNIVERIN's cost
        self.assertEqual(-balance('5110'), D('15.00'))                         # subsidy up to the Rs 40 target
        self.assertEqual(balance('2200'), D('40.00'))
        self.assertEqual(balance('4100'), D('50.00'))                          # 20% markup

    def test_cod_sits_with_the_rider_and_reversal(self):
        o, b = self.order(150, 3, mode='cod')
        e = post_order(o)
        self.assertEqual(-balance('1210'), b.customer_total)
        r = reverse(e, 'Test correction')
        self.assertEqual(r.reversal_of_id, e.pk)
        self.assertEqual(balance('2200'), D('0.00'))
        with self.assertRaises(Exception):
            e.delete()

    def test_payout_lowers_the_payable(self):
        from billing.models import Settlement, SettlementLine
        o, b = self.order(150, 3)
        post_order(o)
        s = Settlement.objects.create(kind='restaurant', period_from=timezone.localdate(), period_to=timezone.localdate())
        line = SettlementLine.objects.create(settlement=s, vendor=self.v, payee_name='Thanush', amount=b.restaurant_settlement,
                                             status='paid', payment_ref='UTR123', paid_at=timezone.now())
        post_settlement_paid(line)
        self.assertEqual(balance('2100'), D('0.00'))

    @override_settings(LEDGER_ENABLED=False)
    def test_switch_off_posts_nothing(self):
        from ledger.engine import safe
        o, _ = self.order(150, 3)
        self.assertIsNone(safe(post_order, o))
        self.assertEqual(JournalEntry.objects.count(), 0)


@override_settings(**ON)
class GstTests(LedgerTests):
    def test_tax_lines_credit_note_and_locked_month(self):
        from ledger.engine import credit_note
        from ledger.models import TaxLine, TaxPeriod
        o, b = self.order(300, 3)                          # Model B: restaurant 5%, delivery, platform, commission
        post_order(o)
        food = TaxLine.objects.get(order=o, kind='restaurant')
        self.assertEqual(food.section, '9(5)')
        self.assertEqual(food.cgst + food.sgst, b.restaurant_gst)
        self.assertEqual(food.taxable_value, b.food_taxable_value)
        self.assertTrue(TaxLine.objects.filter(order=o, kind='commission', section='forward').exists())
        e = credit_note(o, b.customer_total, 'refund:1')
        d = e.lines.aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(d['d'], d['c'])
        self.assertEqual(balance('2400'), D('0.00'))        # all food GST given back
        self.assertEqual(credit_note(o, b.customer_total, 'refund:1').pk, e.pk)
        month = timezone.localdate().strftime('%Y-%m')
        TaxPeriod.objects.create(month=month, locked=True)
        o2, _ = self.order(150, 3)
        e2 = post_order(o2)
        self.assertNotEqual(e2.date.strftime('%Y-%m'), month)   # moved to the next open month
        self.assertIn('filed', e2.description)


@override_settings(**ON)
class ReconTests(LedgerTests):
    def test_razorpay_report_fixes_fee_and_settles(self):
        from ledger import recon
        from ledger.models import GatewayRow
        o, b = self.order(300, 3)
        Order.objects.filter(pk=o.pk).update(razorpay_payment_id='pay_ABC', payment_status='paid')
        o.refresh_from_db()
        post_order(o)
        csv_text = ('entity_id,type,amount,fee,tax,settlement_id,settlement_utr,settled_at\n'
                    f'pay_ABC,payment,{b.customer_total},7.00,1.26,setl_1,UTR999,2027-01-02\n')
        r = recon.import_gateway(csv_text)
        self.assertEqual((r['added'], r['matched']), (1, 1))
        self.assertEqual(recon.import_gateway(csv_text)['already_there'], 1)        # never twice
        self.assertEqual(-balance('5300'), D('7.00'))                                 # actual fee, not the estimate
        self.assertEqual(-balance('1400'), D('1.26'))
        self.assertEqual(balance('1200'), D('0.00'))                                  # receivable cleared by the settlement
        self.assertEqual(-balance('1110'), b.customer_total - D('8.26'))
        self.assertTrue(GatewayRow.objects.get(entity_id='pay_ABC').matched)

    def test_bank_statement_matches_settlement_utr(self):
        from ledger import recon
        from ledger.models import BankRow, GatewayRow
        GatewayRow.objects.create(key='pay_X:payment', entity_id='pay_X', kind='payment', amount=D('100'), utr='UTR555')
        text = 'Date,Narration,Ref No,Withdrawal,Deposit\n02/01/2027,NEFT RAZORPAY UTR555,UTR555,,91.74\n03/01/2027,ATM,,500,\n'
        r = recon.import_bank(text)
        self.assertEqual(r['added'], 2)
        self.assertIn('Razorpay settlement', BankRow.objects.get(reference='UTR555').matched_to)
        self.assertEqual(BankRow.objects.filter(matched_to='').count(), 1)
