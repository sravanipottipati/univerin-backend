"""Business Simulator, part 4: reports show the same numbers as the pages."""
from io import BytesIO

from django.test import TestCase, override_settings
from openpyxl import load_workbook

from .models import AuditLog, SimulatorScenario
from .sim_export import plan_report, to_pdf, to_xlsx
from .simulator import DEFAULTS, report
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class ExportTests(TestCase):
    def setUp(self):
        self.boss = signed_in('super_admin', scope_all=True)
        self.boss.credentials(HTTP_X_ADMIN_CSRF=self.boss.get(API + 'auth/me/').data['csrf'])

    def get(self, query):
        return self.boss.get(API + 'simulator/export/?' + query)

    def cells(self, body):
        ws = load_workbook(BytesIO(body)).active
        return [[c for c in row if c is not None] for row in ws.iter_rows(values_only=True)]

    def test_excel_has_the_page_numbers(self):
        page = report(dict(DEFAULTS))
        r = self.get('kind=plan&file=xlsx')
        self.assertEqual(r.status_code, 200)
        rows = self.cells(r.content)
        keeps = [row for row in rows if row and row[0] == 'UNIVERIN keeps (contribution)']
        self.assertEqual([str(row[1]) for row in keeps][:1], [str(float(page['example']['A']['contribution']))])
        town50 = next(row for row in rows if row and row[0] == 50)
        self.assertEqual(town50[4], float(page['quick'][2]['profit_month']))
        self.assertTrue(any('Forecast' in str(row[0]) for row in rows[:4]))

    def test_pdf_and_every_kind(self):
        self.assertTrue(self.get('kind=plan&file=pdf').content.startswith(b'%PDF'))
        self.assertTrue(self.get('kind=actual&file=pdf&town=Rajampet').content.startswith(b'%PDF'))
        a = self.boss.post(API + 'simulator/scenarios/', {'name': '₹20 off', 'kind': 'offer', 'campaign': {'discount_value': '20'}}, format='json').data['scenario']['id']
        b = self.boss.post(API + 'simulator/scenarios/', {'name': '₹10 rider', 'kind': 'rider', 'campaign': {'rider_extra': '10'}}, format='json').data['scenario']['id']
        for q in (f'kind=scenario&ids={a}', f'kind=scenario&ids={a},{b}'):
            self.assertTrue(self.get(q + '&file=pdf').content.startswith(b'%PDF'), q)
            self.assertEqual(self.get(q + '&file=xlsx').status_code, 200, q)
        rows = self.cells(self.get(f'kind=scenario&ids={a},{b}&file=xlsx').content)
        self.assertIn(['₹20 off', '₹10 rider'], rows)
        exp = SimulatorScenario.objects.get(id=a).result['rows'][2]
        profit = next(row for row in rows if row and row[0] == 'Profit or loss')
        self.assertEqual(profit[1], float(exp['profit']))
        self.assertEqual(self.get(f'kind=forecast&id={a}&file=pdf').status_code, 400)       # not sent to offers yet
        self.assertEqual(self.get('kind=plan&file=doc').status_code, 400)
        self.assertEqual(AuditLog.objects.filter(action='simulator_report').count(), 7)

    def test_writers_handle_rupee_and_empty_values(self):
        r = plan_report()
        r.notes.append('Costs ₹25,000.')
        self.assertTrue(to_pdf(r).startswith(b'%PDF'))
        self.assertTrue(len(to_xlsx(r)) > 1000)

    def test_only_super_admin(self):
        staff = signed_in('finance_admin', scope_all=True, email='f@univerin.in')
        self.assertEqual(staff.get(API + 'simulator/export/?kind=plan&file=pdf').status_code, 403)
