"""Business Simulator, part 4: PDF and Excel reports (founder's specification, 20 Dec 2026).

Each report is built once as plain sections (title, columns, rows, notes) from the same functions the pages
use, then written as PDF or Excel. So the page, the PDF and the Excel file always show the same numbers.
Every report says whether it is a forecast or real data, the settings used, warnings, and when it was made.
"""
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response

from .auth import AdminPermission, audit
from .models import SimulatorScenario
from .sim_actual import actuals, day_range, forecast_actual
from .sim_campaign import ONLY_SUPER
from .simulator import LABELS, current, report
from .views import AdminView

MONEY, COUNT, TEXT = 'money', 'count', 'text'
ROWS = [('orders', 'Completed orders', COUNT), ('food', 'Food sold', MONEY), ('revenue', 'UNIVERIN income', MONEY),
        ('promo', 'Discounts, rewards, free delivery', MONEY), ('rider_extra', 'Extra rider incentive', MONEY),
        ('gateway', 'Razorpay charges', MONEY), ('contribution', 'UNIVERIN keeps', MONEY), ('fixed', 'Town costs', MONEY),
        ('profit', 'Profit or loss', MONEY), ('vs_none', 'Change against no campaign', MONEY)]


class Report:
    def __init__(self, title, kind):
        self.title, self.kind, self.sections, self.notes = title, kind, [], []

    def table(self, title, columns, rows, formats):
        """rows: lists of values; formats: one per column (TEXT, MONEY, COUNT)."""
        self.sections.append((title, columns, rows, formats))


def settings_section(r, values):
    r.table('Settings used', ['Setting', 'Value'], [[LABELS[k], values[k]] for k in LABELS], [TEXT, TEXT])


def plan_report():
    row, values, confirmed = current()
    data = report(values)
    r = Report('Order and town profit', 'Forecast')
    for m in ('A', 'B'):
        o = data['example'][m]
        r.table(f'Model {m}: one order, 0–2 km', ['Line', 'Amount'], [[x['label'], x['amount']] for x in o['rows']], [TEXT, MONEY])
    r.table('Town profit at different order levels', ['Orders a day', 'Food sold a month', 'UNIVERIN keeps', 'Town costs', 'Profit or loss', 'Per order'],
            [[q['orders_per_day'], q['food_month'], q['contribution_month'], q['fixed_month'], q['profit_month'], q['profit_per_order']] for q in data['quick']],
            [COUNT, MONEY, MONEY, MONEY, MONEY, MONEY])
    be = data['break_even_orders_per_day']
    r.notes.append(f'Break-even: {be} orders a day.' if be else 'Break-even: never, every order loses money.')
    settings_section(r, values)
    not_sure = [LABELS[k] for k in LABELS if k not in confirmed]
    if not_sure:
        r.notes.append('Not confirmed yet: ' + ', '.join(not_sure) + '.')
    r.notes += data['warnings'] + [f"Settings version {row.id if row else 'starting values'}."]
    return r


def scenario_report(scenarios):
    one = len(scenarios) == 1
    r = Report(scenarios[0].name if one else 'Scenario comparison', 'Forecast')
    if one:
        s = scenarios[0]
        cases = s.result['rows']
        r.table('Without and with the campaign', ['', *[f"{c['label']} (+{c['uplift']}%)" if c['case'] != 'none' else c['label'] for c in cases]],
                [[label, *[c[k] for c in cases]] for k, label, _ in ROWS], [TEXT] + [MONEY] * len(cases))
        res = s.result
        r.notes += [f"Extra orders needed to break even: {res['break_even_uplift'] + '%' if res['break_even_uplift'] is not None else 'never'}.",
                    *([f"Biggest ₹ discount that pays for itself: Rs.{res['max_discount']}."] if res.get('max_discount') is not None else [])]
        r.table('Campaign', ['Setting', 'Value'], [[k.replace('_', ' ').capitalize(), str(v)] for k, v in s.campaign.items()], [TEXT, TEXT])
        settings_section(r, s.values)
        r.notes += res['warnings'] + [f'Saved by {s.created_by} on {timezone.localtime(s.created_at):%d %b %Y}. Status: {s.get_status_display()}.']
    else:
        exp = [s.result['rows'][2] for s in scenarios]
        r.table('Expected case', ['', *[s.name for s in scenarios]],
                [[label, *[e[k] for e in exp]] for k, label, _ in ROWS] +
                [['Extra orders needed to break even', *[(s.result['break_even_uplift'] or 'never') for s in scenarios]]],
                [TEXT] + [MONEY] * len(scenarios))
        for s in scenarios:
            r.notes.append(f'{s.name}: ' + ' '.join(s.result['warnings'][:-1] or ['No warnings.']))
        r.notes.append(scenarios[0].result['warnings'][-1])
    return r


def actual_report(town, start, end):
    a = actuals(town, start, end)
    r = Report(f"Real numbers, {town or 'all towns'}", 'Real data')
    r.table(f'{a["from"]} to {a["to"]} ({a["days"]} days)', ['Line', 'Amount'], [
        ['Delivered orders', a['orders']], ['Buyers paid', a['buyer_paid']], ['To restaurants', a['to_restaurants']],
        ['To riders', a['to_riders']], ['GST to the government', a['gst']], ['UNIVERIN income', a['income']],
        ['Discounts and rewards', a['promo']], ['Razorpay charges (estimate)', a['gateway']], ['Rider bonuses and incentives', a['rider_extra']],
        ['Refunds', a['refunds']], ['UNIVERIN keeps', a['contribution']], ['Town costs', a['fixed']], ['Profit or loss', a['profit']]],
        [TEXT, MONEY])
    r.notes += [f"Break-even: {a['break_even_per_day']} orders a day." if a['break_even_per_day'] else 'Break-even: not reached with these numbers.',
                *a['notes'], 'Restaurant money, rider money and GST are not UNIVERIN income.']
    return r


def forecast_report(s):
    d = forecast_actual(s)
    r = Report(f'Forecast vs actual: {s.name}', 'Forecast and real data')
    if d['state'] == 'not_started':
        r.notes.append(f"Offer {d['offer']['code']} has not started yet.")
        return r
    r.table(f"Day {d['days']} of {d['planned_days']}", ['', 'Forecast', 'Actual', 'Change', 'Change %'],
            [[x['label'], x['forecast'], x['actual'], x['change'], x['change_pct'] or ''] for x in d['rows']], [TEXT, MONEY, MONEY, MONEY, TEXT])
    labels = {'more_profit': 'More profit', 'loss': 'Loss', 'break_even': 'About break-even', 'not_enough_data': 'Not enough data yet'}
    r.notes += [f"Result: {labels[d['result']]}.", f"Extra orders against the {d['days']} days before: {d['order_growth']}.",
                *([f"Offer cost per extra order: Rs.{d['cost_per_extra_order']}."] if d['cost_per_extra_order'] else []), *d['notes']]
    return r


# ── Writers ───────────────────────────────────────────────────────────────
def num(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def to_xlsx(r):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = 'Report'
    blue, head = Font(bold=True, color='0A2472', size=14), PatternFill('solid', fgColor='EAF1FE')
    ws.append(['UNIVERIN Business Simulator'])
    ws['A1'].font = blue
    ws.append([r.title])
    ws.append([f'{r.kind}, not a guarantee. Made {timezone.localtime():%d %b %Y, %I:%M %p}.' if 'Forecast' in r.kind
               else f'{r.kind}. Made {timezone.localtime():%d %b %Y, %I:%M %p}.'])
    for title, columns, rows, formats in r.sections:
        ws.append([])
        ws.append([title])
        ws.cell(ws.max_row, 1).font = Font(bold=True, size=12)
        ws.append(columns)
        for c in ws[ws.max_row]:
            c.font, c.fill = Font(bold=True), head
        for row in rows:
            out = []
            for v, f in zip(row, formats):
                n = num(v) if f in (MONEY, COUNT) else None
                out.append(float(n) if n is not None else v)
            ws.append(out)
            for c, f in zip(ws[ws.max_row], formats):
                if f == MONEY:
                    c.number_format = '#,##0.00'
                    c.alignment = Alignment(horizontal='right')
    ws.append([])
    ws.append(['Notes'])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    for n in r.notes:
        ws.append([n])
    ws.column_dimensions['A'].width = 46
    for col in 'BCDEFG':
        ws.column_dimensions[col].width = 20
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_pdf(r):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape
    dark, blue, line = colors.HexColor('#0B1F4D'), colors.HexColor('#0A2472'), colors.HexColor('#CBD3E3')
    st = lambda size=9, bold=False, color=dark, align=0: ParagraphStyle('s', fontName='Helvetica-Bold' if bold else 'Helvetica',
                                                                         fontSize=size, leading=size + 3, textColor=color, alignment=align)
    rupee = lambda s: str(s).replace('₹', 'Rs.')
    p = lambda t, **k: Paragraph(escape(rupee(t)), st(**k))

    def show(v, f):
        n = num(v) if f in (MONEY, COUNT) else None
        if n is None:
            return str(v)
        return f'{n:,.2f}' if f == MONEY else f'{n:,.0f}' if n == n.to_integral() else f'{n:,.1f}'

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=r.title, author='UNIVERIN')
    s = [p('UNIVERIN Business Simulator', size=15, bold=True, color=blue), Spacer(1, 3), p(r.title, size=12, bold=True),
         p(f'{r.kind}{", not a guarantee" if "Forecast" in r.kind else ""}. Made {timezone.localtime():%d %b %Y, %I:%M %p}. '
           'Simulation only: nothing in this report changes real orders, offers or payments.', size=8, color=colors.HexColor('#5B6785')),
         Spacer(1, 8)]
    width = doc.width
    for title, columns, rows, formats in r.sections:
        s += [p(title, size=10, bold=True), Spacer(1, 3)]
        first = width * (0.42 if len(columns) > 2 else 0.65)
        widths = [first] + [(width - first) / (len(columns) - 1)] * (len(columns) - 1)
        data = [[p(c, size=8, bold=True, align=0 if i == 0 else 2) for i, c in enumerate(columns)]]
        data += [[p(show(v, f), size=8, align=0 if f == TEXT else 2) for v, f in zip(row, formats)] for row in rows]
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#EAF1FE')), ('LINEBELOW', (0, 0), (-1, -1), 0.4, line),
                               ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
        s += [t, Spacer(1, 10)]
    if r.notes:
        s += [p('Notes', size=10, bold=True), Spacer(1, 3)] + [p('• ' + n, size=8) for n in r.notes]
    doc.build(s)
    return buf.getvalue()


class ExportView(AdminView):
    """GET ?kind=plan|scenario|actual|forecast&format=pdf|xlsx (&ids=1,2 &id=1 &town= &from= &to=)."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        if not request.user.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        q, kind, fmt = request.query_params, request.query_params.get('kind'), request.query_params.get('file')
        if fmt not in ('pdf', 'xlsx'):
            return Response({'error': 'Choose PDF or Excel.'}, status=400)
        if kind == 'plan':
            r = plan_report()
        elif kind == 'actual':
            start, end = day_range(request)
            r = actual_report((q.get('town') or '').strip(), start, end)
        elif kind in ('scenario', 'forecast'):
            ids = [int(i) for i in (q.get('ids') or q.get('id') or '').split(',') if i.isdigit()][:4]
            found = {s.id: s for s in SimulatorScenario.objects.select_related('offer').filter(id__in=ids)}
            scenarios = [found[i] for i in ids if i in found]
            if not scenarios:
                return Response({'error': 'Not found'}, status=404)
            if kind == 'forecast':
                if scenarios[0].offer is None:
                    return Response({'error': 'Send this scenario to UNIVERIN offers first.'}, status=400)
                r = forecast_report(scenarios[0])
            else:
                r = scenario_report(scenarios)
        else:
            return Response({'error': 'Unknown report.'}, status=400)
        body = to_pdf(r) if fmt == 'pdf' else to_xlsx(r)
        audit(request, 'simulator_report', entity='simulator', after={'kind': kind, 'format': fmt, 'title': r.title})
        name = f"univerin-{kind}-{timezone.localdate():%Y-%m-%d}.{fmt}"
        ctype = 'application/pdf' if fmt == 'pdf' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        resp = HttpResponse(body, content_type=ctype)
        resp['Content-Disposition'] = f'attachment; filename="{name}"'
        return resp
