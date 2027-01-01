"""Admin -> Ledger pages (Phase 1 Part B, 1 Jan 2027)."""
from django.test import override_settings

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
