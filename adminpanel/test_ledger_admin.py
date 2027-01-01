"""Admin -> Ledger pages (Phase 1 Part B, 1 Jan 2027)."""
from decimal import Decimal as D

from django.test import override_settings

from ledger.tests import balance

from ledger.engine import post_order
from ledger.tests import LedgerTests
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False, LEDGER_ENABLED=True, DOC_PRICING=True)
class LedgerAdminTests(LedgerTests):
    def test_trial_balance_and_statements(self):
        o, b = self.order(150, 3)
        post_order(o)
        c = signed_in('super_admin', scope_all=True)
        tb = c.get(API + 'ledger/trial-balance/').data
        self.assertTrue(tb['balanced'])
        r = c.get(API + f'ledger/statement/?type=rider&id={self.rider.id}').data
        self.assertEqual(r['closing'], '30.00')
        r = c.get(API + f'ledger/statement/?type=restaurant&id={self.v.id}').data
        self.assertEqual(r['closing'], str(b.restaurant_settlement))
        self.assertEqual(c.get(API + 'ledger/parties/?type=restaurant&q=than').data['parties'][0]['name'], 'Thanush')

    def test_gst_report_csv_and_lock(self):
        from .test_alerts_reports import csrf
        o, b = self.order(300, 3)
        post_order(o)
        c = signed_in('super_admin', scope_all=True)
        r = c.get(API + 'ledger/gst/').data
        self.assertEqual(r['section_9_5'], str(b.restaurant_gst + b.delivery_gst))
        self.assertGreater(len(r['rows']), 1)
        csv_text = c.get(API + 'ledger/gst/?export=csv').content.decode()
        self.assertIn('Section', csv_text.splitlines()[0])
        self.assertEqual(c.post(API + 'ledger/tax-period/', {'month': r['month'], 'locked': True, 'reason': 'GSTR filed'},
                                format='json', HTTP_X_ADMIN_CSRF=csrf(c)).status_code, 200)
        self.assertTrue(c.get(API + 'ledger/gst/').data['locked'])

    def test_reconciliation_upload_and_summary(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .test_alerts_reports import csrf
        c = signed_in('super_admin', scope_all=True)
        f = SimpleUploadedFile('bank.csv', b'Date,Narration,Ref No,Withdrawal,Deposit\n02/01/2027,TEST,R1,,10\n', content_type='text/csv')
        r = c.post(API + 'ledger/reconciliation/', {'kind': 'bank', 'file': f}, HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 200, r.data)
        d = c.get(API + 'ledger/reconciliation/?month=2027-01').data
        self.assertEqual(d['bank']['rows'], 1)
        self.assertEqual(d['settlement_cycle'], 'T+1')

    def test_expense_maker_checker_and_ledger(self):
        from ledger.models import JournalEntry
        from .test_alerts_reports import csrf
        maker = signed_in('super_admin', scope_all=True, email='maker@univerin.in')
        checker = signed_in('super_admin', scope_all=True, email='checker@univerin.in')
        r = maker.post(API + 'ledger/expenses/', {'date': '2027-01-01', 'category': 'technology', 'payee': 'Railway',
                                                 'description': 'Hosting January', 'amount': '1000', 'gst': '180',
                                                 'payee_gstin': '29ABCDE1234F1Z5', 'itc_eligible': 'true'},
                       HTTP_X_ADMIN_CSRF=csrf(maker))
        self.assertEqual(r.status_code, 201, r.data)
        eid = r.data['expense']['id']
        act = lambda c, a, note='': c.post(API + f'ledger/expenses/{eid}/{a}/', {'note': note}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(act(maker, 'approve').status_code, 403)             # not your own
        self.assertEqual(act(checker, 'paid', 'UTR1').status_code, 400)      # approve first
        self.assertEqual(act(checker, 'approve').status_code, 200)
        self.assertEqual(act(checker, 'paid', 'UTR12345').status_code, 200)
        e = JournalEntry.objects.get(ref=f'expense:{eid}:paid')
        self.assertEqual(-balance('5420'), D('1000.00'))
        self.assertEqual(-balance('1400'), D('180.00'))
        self.assertEqual(checker.get(API + 'ledger/expenses/?month=2027-01').data['total'], '1180.00')

    def test_discount_report(self):
        c = signed_in('super_admin', scope_all=True)
        r = c.get(API + 'ledger/discounts/').data
        self.assertIn('offers', r)

    def test_pnl_balance_sheet_cash_flow_dashboard(self):
        o, b = self.order(250, 4, model='A')          # free delivery: markup 50, allocation 25, subsidy 15
        post_order(o)
        c = signed_in('super_admin', scope_all=True)
        p = c.get(API + 'ledger/pnl/').data
        self.assertEqual(D(p['contribution']), D(p['total_revenue']) - D(p['total_order_costs']))
        self.assertTrue(any(t['town'] == 'Rajampet' for t in p['towns']))
        bs = c.get(API + 'ledger/balance-sheet/').data
        self.assertTrue(bs['balanced'], bs)
        cf = c.get(API + 'ledger/cash-flow/').data
        self.assertEqual(cf['closing'], '0.00')
        d = c.get(API + 'ledger/dashboard/').data
        self.assertEqual(d['cards']['rider_allocation'], '25.00')
        self.assertEqual(d['riders'][0]['total'], '40.00')
        self.assertIn('Section', c.get(API + 'ledger/pnl/?export=csv').content.decode())
        with override_settings(ACCOUNTING_POLICY='principal'):
            self.assertEqual(c.get(API + 'ledger/pnl/').data['policy'], 'principal')
