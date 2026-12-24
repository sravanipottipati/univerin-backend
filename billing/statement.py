"""Payment statement for one settlement line, as a PDF (founder, 24 Dec 2026).

What a restaurant or delivery partner was paid (or owes) for a period, and why: every order with its
amounts, the deductions, the total and the bank reference. Built only from what the settlement saved,
so it always matches the payment. Draft settlements have no statement: they can still change.
"""
from decimal import Decimal
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Settlement, SettlementLine, PartnerEarning

D0 = Decimal('0.00')
LABELS = {
    'commission': 'Commission', 'commission_gst': 'GST on commission', 'contribution': 'Delivery share',
    'tds': 'TDS', 'delivery_pay': 'Delivery pay', 'incentives': 'Incentives', 'daily_bonus': 'Daily bonus',
    'cod_cash_collected': 'Cash collected from cash-on-delivery orders',
}
STATUS = {'pending': 'Not paid yet', 'paid': 'Paid', 'on_hold': 'On hold'}


def rs(v):
    v = Decimal(str(v or 0))
    return f"{'-' if v < 0 else ''}Rs {abs(v):,.2f}"


def order_rows(line):
    """(date, order number, payment, first amount, second amount) per order."""
    from orders.models import Order
    from .earnings import seller_earning, with_money
    ids = list(line.order_links.values_list('order_id', flat=True))
    orders = with_money(Order.objects.filter(pk__in=ids)).order_by('created_at')
    rows = []
    if line.vendor_id:
        for o in orders:
            e = seller_earning(o)
            rows.append([timezone.localtime(o.created_at).strftime('%d %b %Y'), o.order_number,
                         'Cash' if o.payment_mode == 'cod' else 'Online', rs(e['food']), rs(e['you_get'])])
    else:
        pay = {p.order_id: p.total for p in PartnerEarning.objects.filter(order__in=ids)}
        for o in orders:
            rows.append([timezone.localtime(o.created_at).strftime('%d %b %Y'), o.order_number,
                         'Cash' if o.payment_mode == 'cod' else 'Online', rs(pay.get(o.pk, o.delivery_fee or D0)),
                         rs(o.total_amount if o.payment_mode == 'cod' else 0)])
    return rows


def statement_pdf(line):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    s = line.settlement
    restaurant = bool(line.vendor_id)
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f'UNIVERIN payment statement {line.id}')
    st = getSampleStyleSheet()
    grid = TableStyle([('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#C9D2E3')),
                       ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#EEF2F9')), ('FONTSIZE', (0, 0), (-1, -1), 9),
                       ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'), ('ALIGN', (3, 0), (-1, -1), 'RIGHT'),
                       ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')])
    out = [Paragraph('<b>UNIVERIN</b> · Payment statement', st['Title']),
           Paragraph('Univerin Private Limited', st['Normal']), Spacer(1, 6)]
    if s.status != 'approved':
        out += [Paragraph('<font color="#B91C1C"><b>DRAFT: this settlement is not approved yet, so these figures can still change.</b></font>',
                          st['Normal']), Spacer(1, 6)]
    who = [['Paid to', line.payee_name], ['For', 'Restaurant' if restaurant else 'Delivery partner'],
           ['Town', line.town or '-'], ['Orders from', f'{s.period_from:%d %b %Y} to {s.period_to:%d %b %Y}'],
           ['Statement number', f'UNI-ST-{line.id}'], ['Status', STATUS.get(line.status, line.status)]]
    if line.status == 'paid':
        who += [['Paid on', timezone.localtime(line.paid_at).strftime('%d %b %Y') if line.paid_at else '-'],
                ['Bank reference (UTR)', line.payment_ref or '-']]
    if line.status == 'on_hold' and line.hold_reason:
        who.append(['Why on hold', line.hold_reason])
    t = Table(who, colWidths=[45 * mm, 130 * mm])
    t.setStyle(TableStyle([('FONTSIZE', (0, 0), (-1, -1), 10), ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
                           ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
    out += [t, Spacer(1, 10), Paragraph('<b>Summary</b>', st['Heading3'])]

    detail = line.detail or {}
    if restaurant:
        rows = [['Food value of delivered orders', rs(line.gross)]]
        rows += [[f'Less: {LABELS[k]}', rs(-Decimal(str(detail[k])))] for k in ('commission', 'commission_gst', 'contribution', 'tds')
                 if k in detail and Decimal(str(detail[k])) != 0]
        if detail.get('model_a_orders'):
            rows.append([f"Model A orders (full menu price, no commission): {detail['model_a_orders']}", ''])
    else:
        rows = [[LABELS[k], rs(detail[k])] for k in ('delivery_pay', 'incentives', 'daily_bonus') if k in detail]
        rows.append([f"Less: {LABELS['cod_cash_collected']}", rs(-Decimal(str(detail.get('cod_cash_collected', line.deductions))))])
    amount = Decimal(str(line.amount))
    rows.append(['UNIVERIN pays you' if amount >= 0 else 'You owe UNIVERIN', rs(abs(amount))])
    t = Table(rows, colWidths=[125 * mm, 50 * mm])
    t.setStyle(TableStyle([('FONTSIZE', (0, 0), (-1, -1), 10), ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
                           ('LINEABOVE', (0, -1), (-1, -1), 0.8, colors.black), ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold')]))
    out += [t, Spacer(1, 10), Paragraph(f'<b>Orders ({line.orders})</b>', st['Heading3'])]

    head = ['Date', 'Order', 'Payment', 'Food value', 'You get'] if restaurant else ['Date', 'Order', 'Payment', 'Your pay', 'Cash collected']
    body = order_rows(line)
    t = Table([head] + (body or [['-', 'No orders', '', '', '']]), colWidths=[25 * mm, 55 * mm, 25 * mm, 35 * mm, 35 * mm], repeatRows=1)
    t.setStyle(grid)
    out += [t, Spacer(1, 12),
            Paragraph('This statement is made by UNIVERIN from the delivered orders in this period. '
                      'Questions: call +91 90008 69619 or write to support@univerin.in, with the statement number.', st['Normal'])]
    doc.build(out)
    return buf.getvalue()


def pdf_response(line):
    resp = HttpResponse(statement_pdf(line), content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="UNIVERIN statement {line.id} {line.settlement.period_from}.pdf"'
    return resp


def own_line(line_id, **who):
    return (SettlementLine.objects.select_related('settlement')
            .filter(id=line_id, settlement__status='approved', **who).first())


class SellerStatementView(APIView):
    """The restaurant's own statement (seller app and seller web)."""
    permission_classes = [IsAuthenticated]

    def get(self, request, line_id):
        vendor = getattr(request.user, 'vendor', None)
        line = own_line(line_id, vendor=vendor) if vendor else None
        if line is None:
            return Response({'error': 'Statement not found.'}, status=404)
        return pdf_response(line)


class PartnerStatementView(APIView):
    """The delivery partner's own statement."""
    permission_classes = [IsAuthenticated]

    def get(self, request, line_id):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Statement not found.'}, status=404)
        line = own_line(line_id, partner=request.user)
        if line is None:
            return Response({'error': 'Statement not found.'}, status=404)
        return pdf_response(line)
