"""Bills for orders priced by the new billing (Model A / Model B), 13 Dec 2026.

Every amount comes from the order's saved price breakdown, never recalculated.
Until the CA confirms the tax rates (Super Admin enters the CA reference in
Settings → GST), each document says "Provisional".
Older orders keep using invoice_generator.py.
"""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .invoice_generator import UNIVERIN, item_label
from .tax_utils import PLATFORM_STATE, amount_in_words, is_interstate

BLUE, DARK, GRAY = colors.HexColor('#2563eb'), colors.HexColor('#111827'), colors.HexColor('#6b7280')
LIGHT, LINE, AMBER = colors.HexColor('#f3f4f6'), colors.HexColor('#e5e7eb'), colors.HexColor('#b45309')
D0 = Decimal('0.00')
PROVISIONAL_TEXT = ('PROVISIONAL — tax rates are pending confirmation by our Chartered Accountant. '
                    'A final tax invoice will be issued if any amount changes.')


def breakdown_of(order):
    try:
        return order.pricing_breakdown
    except Exception:
        return None


def is_provisional(b):
    cfg = getattr(b, 'config', None)
    return not (cfg is not None and (cfg.legal_reference or '').strip())


def rs(v):
    return f'Rs.{Decimal(v or 0):,.2f}'


def p(text, size=8, color=None, align='LEFT', bold=False):
    return Paragraph(text, ParagraphStyle('s', fontName='Helvetica-Bold' if bold else 'Helvetica', fontSize=size,
                                          textColor=color or DARK, alignment={'LEFT': 0, 'CENTER': 1, 'RIGHT': 2}[align],
                                          leading=size + 3))


def number(order, prefix):
    d = timezone.localtime(order.created_at)
    fy = d.year if d.month >= 4 else d.year - 1
    return f'{prefix}/{str(fy)[2:]}{str(fy + 1)[2:]}/{order.order_number}'


def box(rows, widths, header=True, total=False):
    t = Table(rows, colWidths=widths)
    st = [('BOX', (0, 0), (-1, -1), 0.5, LINE), ('INNERGRID', (0, 0), (-1, -1), 0.5, LINE),
          ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('PADDING', (0, 0), (-1, -1), 4)]
    if header:
        st.append(('BACKGROUND', (0, 0), (-1, 0), LIGHT))
    if total:
        st += [('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#eff6ff')), ('LINEABOVE', (0, -1), (-1, -1), 1, BLUE)]
    t.setStyle(TableStyle(st))
    return t


def head(s, title, no, order_or_date, provisional):
    when = order_or_date if isinstance(order_or_date, str) else timezone.localtime(order_or_date.created_at).strftime('%d %b %Y')
    t = Table([[p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22),
                p(f'<b>{title}</b><br/><font size="8" color="#6b7280">No: {no}<br/>Date: {when}</font>', size=10, align='RIGHT')]],
              colWidths=[90 * mm, 90 * mm])
    t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 0), (-1, 0), 0.5, LINE)]))
    s.append(t)
    s.append(Spacer(1, 3 * mm))
    if provisional:
        banner = Table([[p(f'<b>{PROVISIONAL_TEXT}</b>', size=8, color=AMBER)]], colWidths=[180 * mm])
        banner.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#fff7ed')),
                                    ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor('#fdba74')), ('PADDING', (0, 0), (-1, -1), 6)]))
        s.append(banner)
        s.append(Spacer(1, 3 * mm))


def foot(s, notes):
    s.append(Spacer(1, 3 * mm))
    s.append(HRFlowable(width='100%', thickness=0.5, color=LINE))
    for n in notes + ['This is a computer-generated document and does not need a signature.',
                      f'Questions: {UNIVERIN["email"]} | {UNIVERIN["phone"]}']:
        s.append(p('- ' + n, size=7, color=GRAY))
    s.append(Spacer(1, 2 * mm))
    s.append(p(f'{UNIVERIN["name"]} | GSTIN: {UNIVERIN["gstin"]} | CIN: {UNIVERIN["cin"]}', size=7, color=GRAY, align='CENTER'))
    s.append(p(f'Registered office: {UNIVERIN["registered_address"]}', size=7, color=GRAY, align='CENTER'))
    s.append(p(f'Place of business (GST): {UNIVERIN["address"]}', size=7, color=GRAY, align='CENTER'))


def gst_rows(label, amount, rate, interstate):
    """One GST amount as IGST, or split into CGST + SGST (amount taken as saved)."""
    amount = Decimal(amount or 0)
    if amount <= 0:
        return []
    if interstate:
        return [[p(f'IGST @ {rate}% on {label}'), p(rs(amount), align='RIGHT')]]
    half = (amount / 2).quantize(Decimal('0.01'))
    r = Decimal(str(rate)) / 2
    return [[p(f'CGST @ {r.normalize():f}% on {label}'), p(rs(half), align='RIGHT')],
            [p(f'SGST @ {r.normalize():f}% on {label}'), p(rs(amount - half), align='RIGHT')]]


def _build(fn):
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=12 * mm, bottomMargin=12 * mm)
    s = []
    fn(s)
    doc.build(s)
    buf.seek(0)
    return buf


# ── Buyer bill ────────────────────────────────────────────────────────────
def buyer_bill(order):
    b = breakdown_of(order)
    rates = (b.detail or {}).get('gst_rates') or {}
    vendor = order.vendor
    inter = is_interstate(PLATFORM_STATE, getattr(vendor, 'state', PLATFORM_STATE) or PLATFORM_STATE)
    prov = is_provisional(b)

    def body(s):
        head(s, 'BILL (PROVISIONAL)' if prov else 'TAX INVOICE', number(order, 'UNV-B'), order, prov)
        parties = [[p('<b>Restaurant</b>'), p('<b>Customer</b>')],
                   [p(f'{escape(vendor.shop_name)}<br/>{escape(vendor.address or "")}, {escape(vendor.town or "")}'
                      + (f'<br/>GSTIN: {vendor.gstin}' if (vendor.gstin or '').strip() else '')
                      + (f'<br/>FSSAI: {vendor.fssai_number}' if getattr(vendor, 'fssai_number', '') else '')),
                    p(f'{escape(order.buyer.full_name or "")}<br/>{escape(order.delivery_address or "")}<br/>Order {order.order_number}')]]
        s.append(box(parties, [90 * mm, 90 * mm]))
        s.append(Spacer(1, 3 * mm))
        rows = [[p('<b>Item</b>'), p('<b>Qty</b>', align='CENTER'), p('<b>Price</b>', align='RIGHT'), p('<b>Amount</b>', align='RIGHT')]]
        for it in order.items.select_related('product', 'variant'):
            rows.append([p(item_label(it)), p(str(it.quantity), align='CENTER'), p(rs(it.price), align='RIGHT'),
                         p(rs(Decimal(it.price) * it.quantity), align='RIGHT')])
        s.append(box(rows, [100 * mm, 20 * mm, 30 * mm, 30 * mm]))
        s.append(Spacer(1, 3 * mm))
        food_rate = rates.get('food', '5')
        t = [[p('Food'), p(rs(b.food_value), align='RIGHT')]]
        if b.restaurant_discount:
            t.append([p('Restaurant discount'), p('- ' + rs(b.restaurant_discount), align='RIGHT')])
        t += gst_rows('food (Section 9(5), paid by UNIVERIN)', b.restaurant_gst, food_rate, inter)
        if b.customer_delivery_fee:
            t.append([p('Delivery fee'), p(rs(b.customer_delivery_fee), align='RIGHT')])
        else:
            t.append([p('Delivery fee (free above the minimum order)'), p(rs(0), align='RIGHT')])
        t += gst_rows('delivery', b.delivery_gst, rates.get('delivery', '5'), inter)
        if not order.multi_checkout_id:      # else it is on the one bill of the whole payment
            t.append([p('Platform fee'), p(rs(b.platform_fee), align='RIGHT')])
        t += gst_rows('platform fee', b.platform_gst, rates.get('platform', '18'), inter)
        if b.univerin_discount:
            t.append([p('UNIVERIN discount'), p('- ' + rs(b.univerin_discount), align='RIGHT')])
        label = 'Total for this restaurant' if order.multi_checkout_id else 'Total paid'
        t.append([p(f'<b>{label}</b>', size=10, color=BLUE), p(f'<b>{rs(b.customer_total)}</b>', size=10, color=BLUE, align='RIGHT')])
        s.append(box(t, [140 * mm, 40 * mm], header=False, total=True))
        s.append(Spacer(1, 2 * mm))
        s.append(p(f'Amount in words: {amount_in_words(b.customer_total)}', size=7, color=GRAY))
        s.append(p(f'Paid by: {"Cash on delivery" if order.payment_mode == "cod" else "Online"}', size=7, color=GRAY))
        notes = ['GST on restaurant food is collected and paid by UNIVERIN as the e-commerce operator (Section 9(5)).']
        if order.multi_checkout_id:
            notes.insert(0, 'This order was paid together with orders from other restaurants. '
                            'The platform fee is charged once and is on the platform fee bill of that payment.')
        foot(s, notes)
    return _build(body)


def multi_checkout_bill(checkout):
    """The platform fee bill of a multi-shop payment, with the payment shown shop by shop.

    Each restaurant order keeps its own bill (buyer_bill); together they are the whole payment.
    """
    orders = list(checkout.orders.select_related('vendor', 'pricing_breakdown__config').order_by('created_at', 'id'))
    first = orders[0]
    b = breakdown_of(first)
    rates = (b.detail or {}).get('gst_rates') or {}
    inter = is_interstate(PLATFORM_STATE, getattr(first.vendor, 'state', PLATFORM_STATE) or PLATFORM_STATE)
    prov = is_provisional(b)
    fee_total = checkout.platform_fee + checkout.platform_gst

    def body(s):
        head(s, 'PLATFORM FEE BILL (PROVISIONAL)' if prov else 'PLATFORM FEE TAX INVOICE', number(first, 'UNV-PF'), first, prov)
        s.append(box([[p('<b>From</b>'), p('<b>Customer</b>')],
                      [p(f'{UNIVERIN["name"]}<br/>GSTIN: {UNIVERIN["gstin"]}'),
                       p(f'{escape(checkout.buyer.full_name or "")}<br/>{escape(checkout.delivery_address)}')]], [90 * mm, 90 * mm]))
        s.append(Spacer(1, 3 * mm))
        t = [[p('Platform fee (once for the whole payment)'), p(rs(checkout.platform_fee), align='RIGHT')]]
        t += gst_rows('platform fee', checkout.platform_gst, rates.get('platform', '18'), inter)
        t.append([p('<b>Platform fee total</b>', size=10, color=BLUE), p(f'<b>{rs(fee_total)}</b>', size=10, color=BLUE, align='RIGHT')])
        s.append(box(t, [140 * mm, 40 * mm], header=False, total=True))
        if checkout.platform_fee_returned:
            s.append(Spacer(1, 2 * mm))
            s.append(p(f'All the orders were cancelled, so {rs(fee_total)} is returned to you with the last refund.', size=8, color=AMBER))
        s.append(Spacer(1, 5 * mm))
        s.append(p('<b>Your payment, shop by shop</b> (for information; each restaurant order has its own bill)', size=9))
        s.append(Spacer(1, 2 * mm))
        rows = [[p('<b>Restaurant</b>'), p('<b>Order</b>'), p('<b>Amount</b>', align='RIGHT')]]
        for o in orders:
            rows.append([p(escape(o.vendor.shop_name) + (f' ({o.get_status_display().lower()})' if o.status in ('cancelled', 'rejected') else '')),
                         p(o.order_number), p(rs(o.total_amount), align='RIGHT')])
        rows.append([p('Platform fee and GST'), p(''), p(rs(fee_total), align='RIGHT')])
        rows.append([p('<b>Total paid online</b>'), p(''), p(f'<b>{rs(Decimal(checkout.amount_paise) / 100)}</b>', align='RIGHT')])
        s.append(box(rows, [90 * mm, 50 * mm, 40 * mm], total=True))
        foot(s, ['Refunds for cancelled orders are shown on each order in the app.'])
    return _build(body)


# ── Restaurant: per-order statement (commission invoice for Model B, payout advice for Model A) ──
def restaurant_order_statement(order):
    b = breakdown_of(order)
    vendor = order.vendor
    inter = is_interstate(PLATFORM_STATE, getattr(vendor, 'state', PLATFORM_STATE) or PLATFORM_STATE)
    prov = is_provisional(b)
    model_a = b.pricing_model == 'A'

    def body(s):
        if model_a:
            head(s, 'PAYOUT ADVICE — MODEL A', number(order, 'UNV-PA'), order, prov)
        else:
            head(s, 'COMMISSION INVOICE (PROVISIONAL)' if prov else 'COMMISSION TAX INVOICE', number(order, 'UNV-CM'), order, prov)
        s.append(box([[p('<b>From</b>'), p('<b>To (restaurant)</b>')],
                      [p(f'{UNIVERIN["name"]}<br/>GSTIN: {UNIVERIN["gstin"]}'),
                       p(f'{escape(vendor.shop_name)}<br/>GSTIN: {vendor.gstin or "Not registered"}<br/>Order {order.order_number}')]],
                     [90 * mm, 90 * mm]))
        s.append(Spacer(1, 3 * mm))
        if model_a:
            t = [[p('Your price for this order (seller price)'), p(rs(b.seller_food_value), align='RIGHT')]]
            if b.restaurant_discount:
                t.append([p('Your coupon discount'), p('- ' + rs(b.restaurant_discount), align='RIGHT')])
            if b.restaurant_tds:
                t.append([p('TDS'), p('- ' + rs(b.restaurant_tds), align='RIGHT')])
            t.append([p('<b>You receive</b>', size=10, color=BLUE), p(f'<b>{rs(b.restaurant_settlement)}</b>', size=10, color=BLUE, align='RIGHT')])
            s.append(box(t, [140 * mm, 40 * mm], header=False, total=True))
            notes = ['Model A: you are paid your own price in full. UNIVERIN adds its margin to the price customers see; '
                     'no commission or delivery share is deducted from you.',
                     f'Customers paid {rs(b.food_value)} for the food (your price + UNIVERIN margin).']
        else:
            rate = (b.detail or {}).get('gst_rates', {})
            t = [[p('Food value (after your coupons)'), p(rs(b.food_taxable_value), align='RIGHT')],
                 [p('<b>Commission</b>'), p(rs(b.commission), align='RIGHT')]]
            t += gst_rows('commission', b.commission_gst, '18', inter)
            t.append([p('<b>Commission invoice total</b>', color=BLUE), p(f'<b>{rs(b.commission + b.commission_gst)}</b>', color=BLUE, align='RIGHT')])
            s.append(box(t, [140 * mm, 40 * mm], header=False))
            s.append(Spacer(1, 3 * mm))
            pay = [[p('Food value'), p(rs(b.food_taxable_value), align='RIGHT')],
                   [p('Commission + GST'), p('- ' + rs(b.commission + b.commission_gst), align='RIGHT')],
                   [p('Your delivery share (agreed deduction, not commission)'), p('- ' + rs(b.delivery_contribution), align='RIGHT')]]
            if b.restaurant_tds:
                pay.append([p('TDS'), p('- ' + rs(b.restaurant_tds), align='RIGHT')])
            pay.append([p('<b>You receive</b>', size=10, color=BLUE), p(f'<b>{rs(b.restaurant_settlement)}</b>', size=10, color=BLUE, align='RIGHT')])
            s.append(box(pay, [140 * mm, 40 * mm], header=False, total=True))
            notes = ['Model B: commission and GST on commission are UNIVERIN charges (SAC 998599).',
                     'The delivery share is a separate agreed deduction that pays for delivery; it is not commission.']
        foot(s, notes + ['Deducted amounts are adjusted in your settlement.'])
    return _build(body)


# ── Restaurant: statement for a period (all models, older orders included) ──
def restaurant_statement(vendor, d0, d1):
    from adminpanel.reports import order_money
    from orders.models import Order
    tz = timezone.get_current_timezone()
    from datetime import datetime, time
    from django.db.models.functions import Coalesce
    start = datetime.combine(d0, time.min, tz)
    end = datetime.combine(d1 + timedelta(days=1), time.min, tz)
    orders = (Order.objects.filter(vendor=vendor, status='delivered')
              .annotate(done_at=Coalesce('delivered_at', 'updated_at')).filter(done_at__gte=start, done_at__lt=end)
              .select_related('pricing_breakdown__config').order_by('done_at'))

    def body(s):
        prov = any(is_provisional(breakdown_of(o)) for o in orders if breakdown_of(o))
        head(s, 'SETTLEMENT STATEMENT', f'UNV-SS/{vendor.pk.hex[:6].upper()}/{d0:%d%m%y}', f'{d0:%d %b %Y} to {d1:%d %b %Y}', prov)
        rows = [[p('<b>Order</b>'), p('<b>Model</b>', align='CENTER'), p('<b>Food</b>', align='RIGHT'),
                 p('<b>Commission + GST</b>', align='RIGHT'), p('<b>Delivery share</b>', align='RIGHT'),
                 p('<b>Other</b>', align='RIGHT'), p('<b>You receive</b>', align='RIGHT')]]
        tot = {k: D0 for k in ('food', 'comm', 'share', 'other', 'pay')}
        for o in orders:
            b, m = breakdown_of(o), order_money(o)
            if b is not None and b.pricing_model == 'A':
                food, comm, share = b.seller_food_value - b.restaurant_discount, D0, D0
            elif b is not None:
                food, comm, share = b.food_taxable_value, b.commission + b.commission_gst, b.delivery_contribution
            else:
                food, comm, share = m['food'], m['food'] - m['restaurant_payable'] - (o.tcs_amount or D0), D0
            pay = m['restaurant_payable']
            other = food - comm - share - pay
            for k, v in (('food', food), ('comm', comm), ('share', share), ('other', other), ('pay', pay)):
                tot[k] += v
            rows.append([p(f'{o.order_number}<br/><font color="#6b7280">{timezone.localtime(o.done_at):%d %b}</font>'),
                         p(m.get('model', 'B') if b is not None else 'Old', align='CENTER'), p(rs(food), align='RIGHT'),
                         p(rs(comm), align='RIGHT'), p(rs(share), align='RIGHT'), p(rs(other), align='RIGHT'), p(rs(pay), align='RIGHT')])
        rows.append([p('<b>Total</b>'), p(''), p(f'<b>{rs(tot["food"])}</b>', align='RIGHT'), p(f'<b>{rs(tot["comm"])}</b>', align='RIGHT'),
                     p(f'<b>{rs(tot["share"])}</b>', align='RIGHT'), p(f'<b>{rs(tot["other"])}</b>', align='RIGHT'),
                     p(f'<b>{rs(tot["pay"])}</b>', align='RIGHT', color=BLUE)])
        s.append(p(f'<b>{escape(vendor.shop_name)}</b> · {orders.count()} delivered orders', size=10))
        s.append(Spacer(1, 2 * mm))
        s.append(box(rows, [32 * mm, 16 * mm, 26 * mm, 28 * mm, 26 * mm, 22 * mm, 30 * mm], total=True))
        foot(s, ['Model A: you receive your own price; nothing is deducted for delivery.',
                 'Model B: commission + GST and your delivery share are deducted. "Other" is TDS/TCS where it applies.',
                 'Payouts follow the daily settlement (T+1) to the bank account in your shop details.'])
    return _build(body)
