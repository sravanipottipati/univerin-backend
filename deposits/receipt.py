"""Digital receipt for a deposit or top-up payment (document section 3.3)."""
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone


def receipt_pdf(line):
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    acc, u = line.account, line.account.partner
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A5, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                            title=f'UNIVERIN deposit receipt {line.reference}')
    st = getSampleStyleSheet()
    rows = [['Receipt number', line.reference], ['Date', timezone.localtime(line.created_at).strftime('%d %b %Y, %I:%M %p')],
            ['Received from', u.full_name or ''], ['Mobile', u.phone_number or ''], ['Town', acc.town or '-'],
            ['For', 'Refundable security deposit' if line.kind == 'collection' else 'Security deposit top-up'],
            ['Amount', f'Rs {line.amount:,.2f}'], ['Paid by', 'Online (Razorpay)'], ['Payment ID', line.gateway_payment_id or '-'],
            ['Deposit balance after this', f'Rs {line.balance_after:,.2f}']]
    t = Table(rows, colWidths=[45 * mm, 75 * mm])
    t.setStyle(TableStyle([('FONTSIZE', (0, 0), (-1, -1), 9), ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
                           ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))
    doc.build([Paragraph('<b>UNIVERIN</b> · Deposit receipt', st['Title']), Paragraph('Univerin Private Limited', st['Normal']),
               Spacer(1, 8), t, Spacer(1, 10),
               Paragraph('This is a refundable security deposit. It is not a fee and not income of UNIVERIN. It is kept in your '
                         'deposit account and refunded after you close your account and everything is settled. '
                         'Questions: +91 90008 69619 · support@univerin.in', st['Normal'])])
    return buf.getvalue()


def receipt_response(line):
    resp = HttpResponse(receipt_pdf(line), content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="UNIVERIN deposit receipt {line.reference}.pdf"'
    return resp
