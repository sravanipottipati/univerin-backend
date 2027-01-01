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
