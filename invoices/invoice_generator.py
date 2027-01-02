from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import os

# Register Helvetica replacement with rupee support
_FONT_REGISTERED = False
def _register_font():
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return
    # Use NotoSans if available, else fallback to Rs.
    font_paths = [
        '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
        '/Library/Fonts/Arial Unicode.ttf',
        '/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf',
    ]
    for fp in font_paths:
        if os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont('UniFont', fp))
                _FONT_REGISTERED = True
                return
            except:
                pass
_register_font()
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from io import BytesIO
from datetime import datetime
from decimal import Decimal

# From the Certificate of Incorporation and the GST registration certificate (founder, 1 Jan 2027).
UNIVERIN = {
    'name':    'Univerin Private Limited',
    # Principal place of business in the GST certificate: the operational address on bills.
    'address': '4/11, Door No 3-34, Sankarapuram, Mangalampalli Road, near Ramalayam Temple, Govindampalli, '
               'Obulavaripalle, Annamayya District, Andhra Pradesh - 516105',
    # Registered office as per the Registrar of Companies (Certificate of Incorporation).
    'registered_address': '5-31, Bommana Palli, Gundagallu, Madanapalle, Chittoor District, Andhra Pradesh - 517432',
    'cin':     'U47910AP2025PTC120207',
    'gstin':   '37AADCU8846J1ZP',
    'pan':     'AADCU8846J',
    'tan':     'HYDU04484E',
    'email':   'contact@univerin.in',
    'phone':   '9000869619',
}

BLUE  = colors.HexColor('#2563eb')
DARK  = colors.HexColor('#111827')
GRAY  = colors.HexColor('#6b7280')
LIGHT = colors.HexColor('#f3f4f6')
WHITE = colors.white

def item_label(item):
    """Invoice line text: product (variant) plus the buyer's customisation."""
    from xml.sax.saxutils import escape
    name = item.product.name
    variant = getattr(item, 'variant', None)
    if variant is not None:
        name = f"{name} ({variant.name})"
    text = escape(name)
    extras = []
    for line in (getattr(item, 'customisation', None) or []):
        value = f"{line.get('group', '')}: {line.get('value', '')}"
        try:
            price = float(line.get('price') or 0)
        except (TypeError, ValueError):
            price = 0
        if price > 0:
            value += f" (+Rs.{price:.0f})"
        extras.append(escape(value))
    if extras:
        text += '<br/><font size="6.5" color="#555555">' + '; '.join(extras) + '</font>'
    return text


def _p(text, font='Helvetica', size=8, color=None, align='LEFT', bold=False):
    fn = 'Helvetica-Bold' if bold else font
    al = {'LEFT':0,'CENTER':1,'RIGHT':2}.get(align,0)
    c  = color or DARK
    return Paragraph(text, ParagraphStyle('s', fontName=fn, fontSize=size, textColor=c, alignment=al, leading=size+3))

def inv_num(order, prefix='INV'):
    y = datetime.now().year
    return f'{prefix}/{y}-{str(y+1)[-2:]}/{str(order.id)[:6].upper()}'

def header_table(order, title, extra=''):
    inv = inv_num(order, title)
    dt  = order.created_at.strftime('%d %b %Y')
    left  = _p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22)
    right = _p(f'<b>TAX INVOICE</b><br/><font size="8" color="#6b7280">No: {inv}</font><br/><font size="8" color="#6b7280">Date: {dt}</font><br/><font size="8" color="#6b7280">Order: {str(order.id)[:12].upper()}</font>{extra}', size=10, align='RIGHT')
    t = Table([[left, right]], colWidths=[90*mm, 90*mm])
    t.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LINEBELOW',(0,0),(-1,0),0.5,colors.HexColor('#e5e7eb'))]))
    return t


def _calculate_order_item_invoice_tax(item, vendor_state, buyer_state):
    """Calculate invoice values using purchase-time GST snapshots when available."""
    from .tax_utils import calculate_product_invoice_tax

    rate = item.gst_rate_at_purchase
    mode = item.gst_pricing_mode_at_purchase

    if rate is None or mode is None:
        # Legacy orders were created using GST-exclusive pricing.
        # Their original tax rate may not be recoverable.
        rate = item.product.gst_percentage or 0
        mode = "exclusive"

    return calculate_product_invoice_tax(
        price=item.price,
        quantity=item.quantity,
        gst_rate=rate,
        pricing_mode=mode,
        supplier_state=vendor_state,
        buyer_state=buyer_state,
    )


def generate_buyer_invoice(order):
    """Doc 1 — Combined Buyer Invoice (Wrapper with Section A + Section B)"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from decimal import Decimal
    from .tax_utils import calc_gst, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")
    GREEN = colors.HexColor("#16a34a")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []

    buyer        = order.buyer
    vendor       = order.vendor
    bn           = getattr(buyer, 'full_name', None) or buyer.phone_number
    sg           = getattr(vendor, 'gstin', None) or ""
    has_gst      = bool(sg and sg.strip())
    sf           = getattr(vendor, 'fssai_number', None) or "N/A"
    sg           = sg or "N/A"
    vendor_state = getattr(vendor, 'state', PLATFORM_STATE) or PLATFORM_STATE
    buyer_state  = PLATFORM_STATE
    try:
        addr = buyer.addresses.filter(is_default=True).first() or buyer.addresses.first()
        if addr and addr.state:
            buyer_state = addr.state
    except:
        pass

    vendor_sc   = get_state_code(vendor_state)
    buyer_sc    = get_state_code(buyer_state)
    platform_sc = get_state_code(PLATFORM_STATE)
    dt          = order.created_at.strftime("%d %b %Y")
    pm          = "COD — Paid" if order.payment_mode == "cod" else "Online — Paid"
    today_d = __import__('datetime').date.today()
    fy          = f"{str(today_d.year)[2:]}{str(today_d.year+1)[2:]}" if today_d.month >= 4 else f"{str(today_d.year-1)[2:]}{str(today_d.year)[2:]}"

    # Wrapper invoice number
    wrapper_no  = InvoiceSequence.next_number("UNV-BI", fy)

    # Section A invoice numbers
    seller_code = vendor.shop_name[:3].upper()
    sec_a_no    = InvoiceSequence.next_number(f"{seller_code}-SI", fy)
    sec_b_no    = InvoiceSequence.next_number("UNV-PF", fy)

    # ── Header ──────────────────────────────────────────────────
    left  = p('<b><font color="#2563eb" size="20">Univerin</font></b>', size=20)
    right = p(f'<b>ORDER SUMMARY & TAX INVOICES</b><br/><font size="8" color="#6b7280">Order #: {order.order_number}</font><br/><font size="8" color="#6b7280">Date: {dt}</font><br/><font size="8" color="#6b7280">Payment: {pm}</font><br/><font size="8" color="#6b7280">Ref: {wrapper_no}</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),1,BLUE)]))
    s.append(ht)
    s.append(Spacer(1,3*mm))

    # Billed to
    pd = [[
        p("<b>Billed to:</b>",bold=True),
        p(f"{bn} | Ph: {buyer.phone_number}<br/>{order.delivery_address or 'N/A'} | State: {buyer_state} ({buyer_sc})")
    ]]
    bt = Table(pd, colWidths=[25*mm, 155*mm])
    bt.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),4),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(bt)
    s.append(Spacer(1,5*mm))

    # ══════════════════════════════════════════════════════════
    # SECTION A — TAX INVOICE FROM SELLER
    # ══════════════════════════════════════════════════════════
    sec_a_title = "[ SECTION A — TAX INVOICE FROM SELLER ]" if has_gst else "[ SECTION A — ORDER RECEIPT FROM SELLER ]"
    s.append(p(sec_a_title, bold=True, size=9, color=BLUE))
    s.append(Spacer(1,2*mm))

    sec_a_interstate = is_interstate(vendor_state, buyer_state)
    sec_a_info = [
        [p(f"Issued by: {vendor.shop_name}",bold=True), p(f"GSTIN: {sg}" if has_gst else "",align="RIGHT")],
        [p(f"Invoice #: {sec_a_no} | Date: {dt}"), p(f"Place of supply: {buyer_state} ({buyer_sc}) | Reverse charge: No",align="RIGHT")],
    ]
    sit = Table(sec_a_info, colWidths=[90*mm,90*mm])
    sit.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4),("BOX",(0,0),(-1,-1),0.5,BLUE)]))
    s.append(sit)
    s.append(Spacer(1,2*mm))

    # Seller items table
    if not has_gst:
        hdr = [p("<b>Item</b>",bold=True),p("<b>Qty</b>",bold=True,align="CENTER"),p("<b>Rate</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        cw = [100*mm,20*mm,25*mm,25*mm]
    elif sec_a_interstate:
        hdr = [p("<b>Item</b>",bold=True),p("<b>HSN</b>",bold=True,align="CENTER"),p("<b>Qty</b>",bold=True,align="CENTER"),p("<b>Rate</b>",bold=True,align="RIGHT"),p("<b>Taxable</b>",bold=True,align="RIGHT"),p("<b>GST%</b>",bold=True,align="CENTER",size=7),p("<b>IGST</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        cw = [45*mm,16*mm,12*mm,22*mm,22*mm,12*mm,20*mm,22*mm]
    else:
        hdr = [p("<b>Item</b>",bold=True),p("<b>HSN</b>",bold=True,align="CENTER"),p("<b>Qty</b>",bold=True,align="CENTER"),p("<b>Rate</b>",bold=True,align="RIGHT"),p("<b>Taxable</b>",bold=True,align="RIGHT"),p("<b>GST%</b>",bold=True,align="CENTER",size=7),p("<b>CGST</b>",bold=True,align="RIGHT"),p("<b>SGST</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        cw = [39*mm,13*mm,11*mm,19*mm,19*mm,15*mm,16*mm,16*mm,18*mm]

    rows = [hdr]
    sec_a_taxable = Decimal("0")
    sec_a_cgst    = Decimal("0")
    sec_a_sgst    = Decimal("0")
    sec_a_igst    = Decimal("0")

    for item in order.items.all():
        pr      = Decimal(str(item.price))
        tax = _calculate_order_item_invoice_tax(
            item, vendor_state, buyer_state
        )
        taxable = tax['taxable']
        gst_pct = Decimal(str(
            item.gst_rate_at_purchase if item.gst_rate_at_purchase is not None
            else item.product.gst_percentage or 0
        ))
        hsn     = getattr(item.product, 'hsn_code', None) or "—"
        cgst, sgst, igst = tax['cgst'], tax['sgst'], tax['igst']
        total_line = tax['total']
        sec_a_taxable += taxable
        sec_a_cgst    += cgst
        sec_a_sgst    += sgst
        sec_a_igst    += igst
        if not has_gst:
            rows.append([p(item_label(item)),p(str(item.quantity),align="CENTER"),p(f"Rs.{pr:.2f}",align="RIGHT"),p(f"Rs.{taxable:.2f}",align="RIGHT")])
        elif sec_a_interstate:
            rows.append([p(item_label(item)),p(hsn,align="CENTER"),p(str(item.quantity),align="CENTER"),p(f"Rs.{pr:.2f}",align="RIGHT"),p(f"Rs.{taxable:.2f}",align="RIGHT"),p(f"{gst_pct:.0f}%",align="CENTER"),p(f"Rs.{igst:.2f}",align="RIGHT"),p(f"Rs.{total_line:.2f}",align="RIGHT")])
        else:
            rows.append([p(item_label(item)),p(hsn,align="CENTER"),p(str(item.quantity),align="CENTER"),p(f"Rs.{pr:.2f}",align="RIGHT"),p(f"Rs.{taxable:.2f}",align="RIGHT"),p(f"{gst_pct:.0f}%",align="CENTER"),p(f"Rs.{cgst:.2f}",align="RIGHT"),p(f"Rs.{sgst:.2f}",align="RIGHT"),p(f"Rs.{total_line:.2f}",align="RIGHT")])

    it = Table(rows, colWidths=cw)
    it.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
    s.append(it)

    sec_a_total = sec_a_taxable + sec_a_cgst + sec_a_sgst + sec_a_igst
    if not has_gst:
        sec_a_total = sec_a_taxable + sec_a_cgst + sec_a_sgst + sec_a_igst
        sec_a_summary = [[p("<b>Section A Total</b>",bold=True,color=BLUE), p(f"<b>Rs.{sec_a_total:.2f}</b>",bold=True,color=BLUE,align="RIGHT")]]
    else:
        sec_a_summary = [[p("Taxable"), p(f"Rs.{sec_a_taxable:.2f}",align="RIGHT")]]
        if sec_a_interstate:
            sec_a_summary.append([p("IGST"), p(f"Rs.{sec_a_igst:.2f}",align="RIGHT")])
        else:
            sec_a_summary.append([p("CGST"), p(f"Rs.{sec_a_cgst:.2f}",align="RIGHT")])
            sec_a_summary.append([p("SGST"), p(f"Rs.{sec_a_sgst:.2f}",align="RIGHT")])
        sec_a_summary.append([p("<b>Section A Total</b>",bold=True,color=BLUE), p(f"<b>Rs.{sec_a_total:.2f}</b>",bold=True,color=BLUE,align="RIGHT")])
    sat = Table(sec_a_summary, colWidths=[140*mm,40*mm])
    sat.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),3)]))
    s.append(sat)
    s.append(Spacer(1,5*mm))

    # ══════════════════════════════════════════════════════════
    # SECTION B — TAX INVOICE FROM UNIVERIN (Platform)
    # ══════════════════════════════════════════════════════════
    s.append(p("[ SECTION B — TAX INVOICE FROM UNIVERIN (Platform service) ]", bold=True, size=9, color=BLUE))
    s.append(Spacer(1,2*mm))

    sec_b_interstate = is_interstate(PLATFORM_STATE, buyer_state)
    sec_b_info = [
        [p("Issued by: Univerin Private Limited",bold=True), p(f"GSTIN: {PLATFORM_GSTIN}",align="RIGHT")],
        [p(f"Invoice #: {sec_b_no} | Date: {dt}"), p(f"Place of supply: {buyer_state} ({buyer_sc}) | Reverse charge: No",align="RIGHT")],
    ]
    sbit = Table(sec_b_info, colWidths=[90*mm,90*mm])
    sbit.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4),("BOX",(0,0),(-1,-1),0.5,GREEN)]))
    s.append(sbit)
    s.append(Spacer(1,2*mm))

    pf  = Decimal(str(order.platform_fee or 10))
    df  = Decimal(str(order.delivery_fee or 0))
    pf_cgst, pf_sgst, pf_igst = calc_gst(pf, 18, PLATFORM_STATE, buyer_state)
    stored_delivery_gst = getattr(order, "gst_on_delivery", None)

    if stored_delivery_gst is not None:
        delivery_tax = Decimal(str(stored_delivery_gst))

        if sec_b_interstate:
            df_cgst = Decimal("0.00")
            df_sgst = Decimal("0.00")
            df_igst = delivery_tax
        else:
            df_cgst = (delivery_tax / Decimal("2")).quantize(Decimal("0.01"))
            df_sgst = delivery_tax - df_cgst
            df_igst = Decimal("0.00")
    else:
        df_cgst, df_sgst, df_igst = calc_gst(
            df, 18, PLATFORM_STATE, buyer_state
        )

    pf_total = pf + pf_cgst + pf_sgst + pf_igst
    df_total = df + df_cgst + df_sgst + df_igst
    sec_b_total = pf_total + df_total

    if sec_b_interstate:
        hdr_b = [p("<b>Description</b>",bold=True),p("<b>SAC</b>",bold=True,align="CENTER"),p("<b>Base</b>",bold=True,align="RIGHT"),p("<b>GST 18%</b>",bold=True,align="RIGHT"),p("<b>IGST</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        rows_b = [hdr_b]
        if pf > 0:
            rows_b.append([p("Platform fee — Marketplace facilitation"),p("998599",align="CENTER"),p(f"Rs.{pf:.2f}",align="RIGHT"),p("18%",align="RIGHT"),p(f"Rs.{pf_igst:.2f}",align="RIGHT"),p(f"Rs.{pf_total:.2f}",align="RIGHT")])
        if df > 0:
            rows_b.append([p("Delivery fee — Logistics service"),p("996813",align="CENTER"),p(f"Rs.{df:.2f}",align="RIGHT"),p("18%",align="RIGHT"),p(f"Rs.{df_igst:.2f}",align="RIGHT"),p(f"Rs.{df_total:.2f}",align="RIGHT")])
        bt2 = Table(rows_b, colWidths=[60*mm,18*mm,25*mm,20*mm,25*mm,25*mm])
    else:
        hdr_b = [p("<b>Description</b>",bold=True),p("<b>SAC</b>",bold=True,align="CENTER"),p("<b>Base</b>",bold=True,align="RIGHT"),p("<b>CGST 9%</b>",bold=True,align="RIGHT"),p("<b>SGST 9%</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        rows_b = [hdr_b]
        if pf > 0:
            rows_b.append([p("Platform fee — Marketplace facilitation"),p("998599",align="CENTER"),p(f"Rs.{pf:.2f}",align="RIGHT"),p(f"Rs.{pf_cgst:.2f}",align="RIGHT"),p(f"Rs.{pf_sgst:.2f}",align="RIGHT"),p(f"Rs.{pf_total:.2f}",align="RIGHT")])
        if df > 0:
            rows_b.append([p("Delivery fee — Logistics service"),p("996813",align="CENTER"),p(f"Rs.{df:.2f}",align="RIGHT"),p(f"Rs.{df_cgst:.2f}",align="RIGHT"),p(f"Rs.{df_sgst:.2f}",align="RIGHT"),p(f"Rs.{df_total:.2f}",align="RIGHT")])
        bt2 = Table(rows_b, colWidths=[60*mm,18*mm,25*mm,22*mm,22*mm,26*mm])

    bt2.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
    s.append(bt2)

    sec_b_summary = [[p("<b>Section B Total</b>",bold=True,color=BLUE), p(f"<b>Rs.{sec_b_total:.2f}</b>",bold=True,color=BLUE,align="RIGHT")]]
    sbt2 = Table(sec_b_summary, colWidths=[140*mm,40*mm])
    sbt2.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("BACKGROUND",(0,0),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),3)]))
    s.append(sbt2)
    s.append(Spacer(1,5*mm))

    # ══════════════════════════════════════════════════════════
    # GRAND TOTAL
    # ══════════════════════════════════════════════════════════
    calculated_total = sec_a_total + sec_b_total
    actual_total = getattr(order, "total_amount", None)
    gt = Decimal(str(actual_total)) if actual_total is not None else calculated_total
    rounding_adjustment = gt - calculated_total

    td = [
        [p("Section A — Seller goods total"), p(f"Rs.{sec_a_total:.2f}",align="RIGHT")],
        [p("Section B — Platform charges total"), p(f"Rs.{sec_b_total:.2f}",align="RIGHT")],
    ]

    if rounding_adjustment != Decimal("0.00"):
        td.append([
            p("Rounding adjustment"),
            p(f"Rs.{rounding_adjustment:+.2f}",align="RIGHT"),
        ])

    td.append([
        p("<b>Grand total paid</b>",bold=True,size=11,color=DARK),
        p(f"<b>Rs.{gt:.2f}</b>",bold=True,size=11,align="RIGHT"),
    ])
    tt = Table(td, colWidths=[140*mm,40*mm])
    tt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1.5,DARK),("BACKGROUND",(0,-1),(-1,-1),LIGHT),("PADDING",(0,0),(-1,-1),5)]))
    s.append(tt)
    s.append(Spacer(1,2*mm))
    s.append(p(f"Amount in words: {amount_in_words(gt)}", color=GRAY, size=7))
    s.append(Spacer(1,5*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    for n in [
        "This is a presentation wrapper over two separate tax invoices (Section A from seller, Section B from Univerin).",
        "Goods are supplied by the respective seller. Univerin is a marketplace facilitator only.",
        "Platform and delivery services are provided by Univerin Private Limited (GSTIN: 37AADCU8846J1ZP).",
        "This is a computer-generated document and does not require a physical signature.",
        "For support: contact@univerin.in | Ph: 9000869619"
    ]:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p(f"Univerin Private Limited | GSTIN: {PLATFORM_GSTIN} | contact@univerin.in | 9000869619", color=GRAY, align="CENTER", size=7))
    s.append(p("Thank you for shopping with Univerin!", bold=True, color=DARK, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf

# Names of the four food shop types, as shown on invoices and statements.
SHOP_TYPE_LABELS = {'restaurant': 'Restaurant', 'bakery': 'Bakery', 'cafe': 'Cafe', 'juice_shop': 'Juice Shop'}


def generate_commission_invoice(order):
    """Doc 4 — Commission Invoice (Platform to Seller) with CGST/SGST or IGST"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from decimal import Decimal
    from .tax_utils import calc_gst, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []

    vendor       = order.vendor
    vendor_state = getattr(vendor, "state", PLATFORM_STATE) or PLATFORM_STATE
    sg           = getattr(vendor, "gstin", None) or "N/A"
    vendor_sc    = get_state_code(vendor_state)
    cat_display  = SHOP_TYPE_LABELS.get(vendor.category or '', vendor.category or 'N/A')
    platform_sc  = get_state_code(PLATFORM_STATE)
    interstate   = is_interstate(PLATFORM_STATE, vendor_state)
    order_date   = order.created_at.strftime("%d %b %Y")
    from datetime import date as _date
    _today = _date.today()
    fy = f"{str(_today.year)[2:]}{str(_today.year+1)[2:]}" if _today.month >= 4 else f"{str(_today.year-1)[2:]}{str(_today.year)[2:]}"
    inv_no       = InvoiceSequence.next_number("UNV-CM", fy)

    sub  = Decimal(str(order.subtotal or 0))
    cr   = Decimal(str(order.commission_rate or 6))
    ca   = (sub * cr / 100).quantize(Decimal("0.01"))
    cgst, sgst, igst = calc_gst(ca, 18, PLATFORM_STATE, vendor_state)
    total = ca + cgst + sgst + igst

    # Header
    left  = p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22)
    right = p(f'<b>TAX INVOICE</b><br/><font size="8" color="#6b7280">No: {inv_no}</font><br/><font size="8" color="#6b7280">Date: {order_date}</font><br/><font size="8" color="#6b7280">Order: {str(order.id)[:12].upper()}</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(ht)
    s.append(Spacer(1,3*mm))
    s.append(p("Hyperlocal Marketplace", color=GRAY, align="CENTER"))
    s.append(Spacer(1,2*mm))
    pos_text = f"Place of supply: {vendor_state} ({vendor_sc}) | Reverse charge: No"
    s.append(p(pos_text, color=GRAY, align="CENTER", size=7))
    s.append(Spacer(1,4*mm))

    # Parties
    pd = [
        [p("<b>From (Univerin)</b>", bold=True), p("<b>To (Seller)</b>", bold=True)],
        [p(f"Univerin Private Limited<br/>Regd. office: 5-31, Bommana Palli, Gundagallu,<br/>Madanapalle - 517432, AP<br/>Place of business: 4/11, Sankarapuram,<br/>Govindampalli, Obulavaripalle - 516105, AP<br/>State: {PLATFORM_STATE} ({platform_sc})<br/>GSTIN: {PLATFORM_GSTIN}"),
         p(f"{vendor.shop_name}<br/>State: {vendor_state} ({vendor_sc})<br/>GSTIN: {sg}<br/>Category: {cat_display}")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    # Commission table
    ct = Table([
        [p("<b>Description</b>",bold=True), p("<b>Order value</b>",bold=True,align="RIGHT"), p("<b>Rate</b>",bold=True,align="CENTER"), p("<b>SAC</b>",bold=True,align="CENTER"), p("<b>Commission</b>",bold=True,align="RIGHT")],
        [p(f"Marketplace commission — {cr:.0f}%<br/>on order {order.order_number}"), p(f"Rs.{sub:.2f}",align="RIGHT"), p(f"{cr:.1f}%",align="CENTER"), p("998599",align="CENTER"), p(f"Rs.{ca:.2f}",align="RIGHT")]
    ], colWidths=[55*mm,35*mm,20*mm,20*mm,35*mm])
    ct.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(ct)
    s.append(Spacer(1,3*mm))

    # Tax summary
    td = [[p("Commission (excl. GST)"), p(f"Rs.{ca:.2f}",align="RIGHT")]]
    if interstate:
        td.append([p("IGST @ 18% on commission"), p(f"Rs.{igst:.2f}",align="RIGHT")])
    else:
        td.append([p("CGST @ 9% on commission"), p(f"Rs.{cgst:.2f}",align="RIGHT")])
        td.append([p("SGST @ 9% on commission"), p(f"Rs.{sgst:.2f}",align="RIGHT")])
    td.append([p("<b>Total commission payable</b>",bold=True,size=10,color=BLUE), p(f"<b>Rs.{total:.2f}</b>",bold=True,size=10,color=BLUE,align="RIGHT")])
    tt = Table(td, colWidths=[140*mm,40*mm])
    tt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(tt)
    s.append(Spacer(1,2*mm))
    s.append(p(f"Amount in words: {amount_in_words(total)}", color=GRAY, size=7))
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    tax_note = "GST of 18% (IGST)" if interstate else "GST of 18% (CGST 9% + SGST 9%)"
    for n in [
        "This commission is charged by Univerin Private Limited for marketplace services rendered per order.",
        f"{tax_note} is applicable on commission as per SAC 998599.",
        "Commission will be deducted from your order settlement.",
        "This is a computer-generated invoice and does not require a physical signature.",
        "For disputes: contact@univerin.in | Ph: 9000869619"
    ]:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p("Univerin Private Limited | GSTIN: 37AADCU8846J1ZP | contact@univerin.in | 9000869619", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf

def generate_settlement_statement(vendor, period_start, period_end):
    """Doc 6 — Settlement Statement with TCS 0.5% and TDS 194-O 1%"""
    from orders.models import Order
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from datetime import datetime, timedelta
    from decimal import Decimal
    from .tax_utils import calc_gst, calc_tcs, calc_tds_194o, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")
    GREEN = colors.HexColor("#16a34a")
    RED   = colors.HexColor("#dc2626")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    orders = Order.objects.filter(
        vendor=vendor, status="delivered",
        created_at__date__gte=period_start,
        created_at__date__lte=period_end
    ).prefetch_related("items__product").order_by("created_at")

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []
    today     = datetime.now()
    from datetime import date as _date
    _today = _date.today()
    fy = f"{str(_today.year)[2:]}{str(_today.year+1)[2:]}" if _today.month >= 4 else f"{str(_today.year-1)[2:]}{str(_today.year)[2:]}"
    stmt_no   = InvoiceSequence.next_number("UNV-SS", fy)
    pay_date  = (period_end + timedelta(days=3)).strftime("%d %b %Y")

    vendor_state = getattr(vendor, "state", PLATFORM_STATE) or PLATFORM_STATE
    sg = getattr(vendor, "gstin", None) or ""
    has_gst = bool(sg and sg.strip())
    sg = sg or "N/A"
    sp = getattr(vendor, "pan",   None) or "N/A"
    cat_display = SHOP_TYPE_LABELS.get(vendor.category or '', vendor.category or 'N/A')
    sb = getattr(vendor, "bank_name",           "State Bank of India") or "State Bank of India"
    sa = getattr(vendor, "bank_account_number", "XXXX XXXX 0000")      or "XXXX XXXX 0000"
    si = getattr(vendor, "bank_ifsc_code",      "SBIN0000000")         or "SBIN0000000"

    # Header
    left  = p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22)
    right = p(f'<b>SETTLEMENT STATEMENT</b><br/><font size="8" color="#6b7280">No: {stmt_no}</font><br/><font size="8" color="#6b7280">Date: {today.strftime("%d %b %Y")}</font><br/><font size="8" color="#6b7280">Cycle: Weekly</font><br/><font size="8" color="#6b7280">Period: {period_start.strftime("%d %b %Y")} to {period_end.strftime("%d %b %Y")}</font><br/><font size="8" color="#6b7280">Payment date: {pay_date}</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(ht)
    s.append(Spacer(1,3*mm))
    s.append(p("Hyperlocal Marketplace — Seller Settlement Statement", color=GRAY, align="CENTER"))
    s.append(Spacer(1,4*mm))

    # Parties
    pd = [
        [p("<b>Settled by (Univerin)</b>",bold=True), p("<b>Settled to (Seller)</b>",bold=True)],
        [p(f"Univerin Private Limited<br/>Regd. office: 5-31, Bommana Palli, Gundagallu,<br/>Madanapalle - 517432, AP<br/>Place of business: 4/11, Sankarapuram,<br/>Govindampalli, Obulavaripalle - 516105, AP<br/>GSTIN: {PLATFORM_GSTIN}<br/>contact@univerin.in | Ph: 9000869619"),
         p(f"{vendor.shop_name}<br/>GSTIN: {sg}<br/>PAN: {sp}<br/>Category: {cat_display}<br/>Bank: {sb} | A/C: {sa}<br/>IFSC: {si}")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    # Calculate totals with new TCS 0.5% and TDS 194-O 1%
    gross        = Decimal("0")
    t_comm       = Decimal("0")
    t_comm_gst   = Decimal("0")
    t_gst_tcs    = Decimal("0")
    t_tds        = Decimal("0")

    order_rows = []
    for o in orders:
        ov        = Decimal(str(o.subtotal or 0))
        comm_base = Decimal(str(o.commission_amount or 0))
        comm_cgst, comm_sgst, comm_igst = calc_gst(comm_base, 18, PLATFORM_STATE, vendor_state)
        comm_gst  = comm_cgst + comm_sgst + comm_igst
        comm_total = comm_base + comm_gst
        if has_gst:
            cgst_tcs, sgst_tcs, igst_tcs = calc_tcs(ov, vendor_state, PLATFORM_STATE)
            gst_tcs = cgst_tcs + sgst_tcs + igst_tcs
        else:
            gst_tcs = Decimal("0")
        tds       = calc_tds_194o(ov)
        ded       = comm_total + gst_tcs + tds
        net_o     = ov - ded

        gross      += ov
        t_comm     += comm_base
        t_comm_gst += comm_gst
        t_gst_tcs  += gst_tcs
        t_tds      += tds
        order_rows.append((o, ov, comm_base, comm_gst, gst_tcs, tds, ded, net_o))

    t_comm_total = t_comm + t_comm_gst
    t_ded        = t_comm_total + t_gst_tcs + t_tds
    net          = gross - t_ded

    # Summary boxes
    sb_data = [[
        Table([[p("Gross order value",color=GRAY,size=7,align="CENTER")],[p(f"Rs.{gross:.2f}",bold=True,size=14,align="CENTER")]],colWidths=[55*mm]),
        Table([[p("Total deductions",color=GRAY,size=7,align="CENTER")],[p(f"Rs.{t_ded:.2f}",bold=True,size=14,align="CENTER")]],colWidths=[55*mm]),
        Table([[p("Net payout to seller",color=GRAY,size=7,align="CENTER")],[p(f"Rs.{net:.2f}",bold=True,size=14,color=BLUE,align="CENTER")]],colWidths=[55*mm]),
    ]]
    sbt = Table(sb_data, colWidths=[60*mm,60*mm,60*mm])
    sbt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),8),("VALIGN",(0,0),(-1,-1),"MIDDLE")]))
    s.append(sbt)
    s.append(Spacer(1,4*mm))

    # Order breakdown
    s.append(p("<b>Order-wise breakdown</b>",bold=True,size=9))
    s.append(Spacer(1,2*mm))
    if has_gst:
        rows = [[p("<b>Order ID</b>",bold=True),p("<b>Date</b>",bold=True),p("<b>Order value</b>",bold=True,align="RIGHT"),p("<b>Commission</b>",bold=True,align="RIGHT"),p("<b>GST TCS 0.5%</b>",bold=True,align="RIGHT"),p("<b>TDS 194-O 1%</b>",bold=True,align="RIGHT"),p("<b>Net payout</b>",bold=True,align="RIGHT")]]
    else:
        rows = [[p("<b>Order ID</b>",bold=True),p("<b>Date</b>",bold=True),p("<b>Order value</b>",bold=True,align="RIGHT"),p("<b>Commission</b>",bold=True,align="RIGHT"),p("<b>TDS 194-O 1%</b>",bold=True,align="RIGHT"),p("<b>Net payout</b>",bold=True,align="RIGHT")]]
    for o, ov, comm_base, comm_gst, gst_tcs, tds, ded, net_o in order_rows:
        if has_gst:
            rows.append([
                p(str(o.id)[:12].upper()),
                p(o.created_at.strftime("%d %b %Y"),align="CENTER"),
                p(f"Rs.{ov:.2f}",align="RIGHT"),
                p(f"Rs.{comm_base:.2f}",align="RIGHT"),
                p(f"Rs.{gst_tcs:.2f}",align="RIGHT"),
                p(f"Rs.{tds:.2f}",align="RIGHT"),
                p(f"Rs.{net_o:.2f}",align="RIGHT"),
            ])
        else:
            rows.append([
                p(str(o.id)[:12].upper()),
                p(o.created_at.strftime("%d %b %Y"),align="CENTER"),
                p(f"Rs.{ov:.2f}",align="RIGHT"),
                p(f"Rs.{comm_base:.2f}",align="RIGHT"),
                p(f"Rs.{tds:.2f}",align="RIGHT"),
                p(f"Rs.{net_o:.2f}",align="RIGHT"),
            ])
    if has_gst:
        rows.append([
            p("<b>Total</b>",bold=True),p(""),
            p(f"<b>Rs.{gross:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{t_comm:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{t_gst_tcs:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{t_tds:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{net:.2f}</b>",bold=True,align="RIGHT"),
        ])
        ot = Table(rows, colWidths=[32*mm,22*mm,25*mm,25*mm,25*mm,25*mm,26*mm])
    else:
        rows.append([
            p("<b>Total</b>",bold=True),p(""),
            p(f"<b>Rs.{gross:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{t_comm:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{t_tds:.2f}</b>",bold=True,align="RIGHT"),
            p(f"<b>Rs.{net:.2f}</b>",bold=True,align="RIGHT"),
        ])
        ot = Table(rows, colWidths=[35*mm,25*mm,30*mm,30*mm,30*mm,30*mm])
    ot.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
    s.append(ot)
    s.append(Spacer(1,4*mm))

    # Summary breakdown
    sd = [
        [p("Gross order value (products excl. GST)"), p(f"Rs.{gross:.2f}",align="RIGHT")],
        [p(f"Commission charged ({cat_display})"), p(f"Rs.{t_comm:.2f}",align="RIGHT")],
        [p("GST on commission (18%)"), p(f"Rs.{t_comm_gst:.2f}",align="RIGHT")],
        *([[p("GST TCS deducted (0.5%)"), p(f"Rs.{t_gst_tcs:.2f}",align="RIGHT")]] if has_gst else []),
        [p("TDS u/s 194-O deducted (1%)"), p(f"Rs.{t_tds:.2f}",align="RIGHT")],
        [p("Total deductions"), p(f"Rs.{t_ded:.2f}",align="RIGHT")],
        [p("<b>Net payout to seller</b>",bold=True,size=10,color=BLUE), p(f"<b>Rs.{net:.2f}</b>",bold=True,size=10,color=BLUE,align="RIGHT")],
    ]
    st = Table(sd, colWidths=[140*mm,40*mm])
    st.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(st)
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    settlement_notes = [
        "Commission is charged at 20% per order.",
        "GST on commission is 18% (CGST 9% + SGST 9%) charged by Univerin on the commission amount.",
    ]
    if has_gst:
        settlement_notes.append("GST TCS @ 0.5% (CGST 0.25% + SGST 0.25%) is deducted as per Section 52 of CGST Act, 2017 (w.e.f. 10-Jul-2024).")
    settlement_notes += [
        "TDS u/s 194-O @ 1% is deducted as per Income Tax Act on gross sale value.",
        "This is a computer-generated statement and does not require a physical signature.",
        "For disputes: contact@univerin.in | Ph: 9000869619"
    ]
    for n in settlement_notes:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p(f"Univerin Private Limited | GSTIN: {PLATFORM_GSTIN} | contact@univerin.in | 9000869619", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf

def generate_tcs_certificate(vendor, quarter_start, quarter_end, quarter_name):
    """Doc 6 — TCS Certificate with 0.5% rate (w.e.f. 10-Jul-2024)"""
    from orders.models import Order
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from datetime import datetime
    from decimal import Decimal
    from .tax_utils import calc_tcs, is_interstate, PLATFORM_STATE, PLATFORM_GSTIN
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")
    GREEN = colors.HexColor("#16a34a")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    orders = Order.objects.filter(
        vendor=vendor, status="delivered",
        created_at__date__gte=quarter_start,
        created_at__date__lte=quarter_end
    ).order_by("created_at")

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []
    today    = datetime.now()
    today_d = __import__('datetime').date.today()
    fy       = f"{str(today_d.year)[2:]}{str(today_d.year+1)[2:]}" if today_d.month >= 4 else f"{str(today_d.year-1)[2:]}{str(today_d.year)[2:]}"
    cert_no  = InvoiceSequence.next_number(f"UNV-TCS-{quarter_name}", fy)
    vendor_state = getattr(vendor, "state", PLATFORM_STATE) or PLATFORM_STATE
    sg = getattr(vendor, "gstin", None) or ""
    has_gst = bool(sg and sg.strip())
    sg = sg or "N/A"
    sp = getattr(vendor, "pan",   None) or "N/A"
    cat_display = SHOP_TYPE_LABELS.get(vendor.category or '', vendor.category or 'N/A')
    interstate = is_interstate(vendor_state, PLATFORM_STATE)

    left  = p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22)
    right = p(f'<b>TCS CERTIFICATE</b><br/><font size="8" color="#6b7280">Certificate No: {cert_no}</font><br/><font size="8" color="#6b7280">Issue Date: {today.strftime("%d %b %Y")}</font><br/><font size="8" color="#6b7280">Quarter: {quarter_name}</font><br/><font size="8" color="#6b7280">Period: {quarter_start.strftime("%d %b %Y")} to {quarter_end.strftime("%d %b %Y")}</font><br/><font size="8" color="#6b7280">u/s 52 of CGST Act, 2017</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(ht)
    s.append(Spacer(1,3*mm))
    s.append(p("Tax Collected at Source — E-Commerce Operator Certificate", color=GRAY, align="CENTER"))
    s.append(Spacer(1,4*mm))

    pd = [
        [p("<b>Collector (E-Commerce Operator)</b>",bold=True), p("<b>Collectee (Seller)</b>",bold=True)],
        [p(f"Univerin Private Limited<br/>Regd. office: 5-31, Bommana Palli, Gundagallu,<br/>Madanapalle - 517432, AP<br/>Place of business: 4/11, Sankarapuram,<br/>Govindampalli, Obulavaripalle - 516105, AP<br/>GSTIN: {PLATFORM_GSTIN}<br/>PAN: AADCU8846J<br/>TAN: HYDU04484E<br/>contact@univerin.in | Ph: 9000869619"),
         p(f"{vendor.shop_name}<br/>GSTIN: {sg}<br/>PAN: {sp}<br/>Category: {cat_display2}")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    total_taxable = Decimal("0")
    total_cgst_tcs = Decimal("0")
    total_sgst_tcs = Decimal("0")
    total_igst_tcs = Decimal("0")
    order_rows = []

    for o in orders:
        ov = Decimal(str(o.subtotal or 0))
        cgst_tcs, sgst_tcs, igst_tcs = calc_tcs(ov, vendor_state, PLATFORM_STATE)
        tcs_total = cgst_tcs + sgst_tcs + igst_tcs
        total_taxable  += ov
        total_cgst_tcs += cgst_tcs
        total_sgst_tcs += sgst_tcs
        total_igst_tcs += igst_tcs
        order_rows.append((o, ov, cgst_tcs, sgst_tcs, igst_tcs, tcs_total))

    total_tcs = total_cgst_tcs + total_sgst_tcs + total_igst_tcs
    tcs_rate_text = "0.5% IGST" if interstate else "0.5% (CGST 0.25% + SGST 0.25%)"

    sb_data = [[
        Table([[p("Total taxable value",color=GRAY,size=7,align="CENTER")],[p(f"Rs.{total_taxable:.2f}",bold=True,size=14,align="CENTER")]],colWidths=[55*mm]),
        Table([[p("TCS rate",color=GRAY,size=7,align="CENTER")],[p(tcs_rate_text,bold=True,size=9,align="CENTER")]],colWidths=[55*mm]),
        Table([[p("Total TCS collected",color=GRAY,size=7,align="CENTER")],[p(f"Rs.{total_tcs:.2f}",bold=True,size=14,color=BLUE,align="CENTER")]],colWidths=[55*mm]),
    ]]
    sbt = Table(sb_data, colWidths=[60*mm,60*mm,60*mm])
    sbt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),8)]))
    s.append(sbt)
    s.append(Spacer(1,4*mm))

    s.append(p("<b>Order-wise TCS breakdown</b>",bold=True,size=9))
    s.append(Spacer(1,2*mm))
    if interstate:
        hdr = [p("<b>Order ID</b>",bold=True),p("<b>Order date</b>",bold=True),p("<b>Taxable value</b>",bold=True,align="RIGHT"),p("<b>TCS rate</b>",bold=True,align="CENTER"),p("<b>IGST TCS</b>",bold=True,align="RIGHT"),p("<b>TCS amount</b>",bold=True,align="RIGHT")]
        cw  = [38*mm,28*mm,32*mm,20*mm,32*mm,30*mm]
    else:
        hdr = [p("<b>Order ID</b>",bold=True),p("<b>Order date</b>",bold=True),p("<b>Taxable value</b>",bold=True,align="RIGHT"),p("<b>TCS rate</b>",bold=True,align="CENTER"),p("<b>CGST TCS</b>",bold=True,align="RIGHT"),p("<b>SGST TCS</b>",bold=True,align="RIGHT"),p("<b>TCS amount</b>",bold=True,align="RIGHT")]
        cw  = [32*mm,24*mm,28*mm,16*mm,22*mm,22*mm,26*mm]
    rows = [hdr]
    for o, ov, cgst_tcs, sgst_tcs, igst_tcs, tcs_total in order_rows:
        if interstate:
            rows.append([p(str(o.id)[:12].upper()),p(o.created_at.strftime("%d %b %Y"),align="CENTER"),p(f"Rs.{ov:.2f}",align="RIGHT"),p("0.5%",align="CENTER"),p(f"Rs.{igst_tcs:.2f}",align="RIGHT"),p(f"Rs.{tcs_total:.2f}",align="RIGHT")])
        else:
            rows.append([p(str(o.id)[:12].upper()),p(o.created_at.strftime("%d %b %Y"),align="CENTER"),p(f"Rs.{ov:.2f}",align="RIGHT"),p("0.5%",align="CENTER"),p(f"Rs.{cgst_tcs:.2f}",align="RIGHT"),p(f"Rs.{sgst_tcs:.2f}",align="RIGHT"),p(f"Rs.{tcs_total:.2f}",align="RIGHT")])
    if interstate:
        rows.append([p("<b>Total</b>",bold=True),p(""),p(f"<b>Rs.{total_taxable:.2f}</b>",bold=True,align="RIGHT"),p(""),p(f"<b>Rs.{total_igst_tcs:.2f}</b>",bold=True,align="RIGHT"),p(f"<b>Rs.{total_tcs:.2f}</b>",bold=True,align="RIGHT")])
    else:
        rows.append([p("<b>Total</b>",bold=True),p(""),p(f"<b>Rs.{total_taxable:.2f}</b>",bold=True,align="RIGHT"),p(""),p(f"<b>Rs.{total_cgst_tcs:.2f}</b>",bold=True,align="RIGHT"),p(f"<b>Rs.{total_sgst_tcs:.2f}</b>",bold=True,align="RIGHT"),p(f"<b>Rs.{total_tcs:.2f}</b>",bold=True,align="RIGHT")])
    ot = Table(rows, colWidths=cw)
    ot.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
    s.append(ot)
    s.append(Spacer(1,4*mm))

    sd = [[p("Total taxable value (quarter)"), p(f"Rs.{total_taxable:.2f}",align="RIGHT")]]
    if interstate:
        sd.append([p("IGST TCS @ 0.5%"), p(f"Rs.{total_igst_tcs:.2f}",align="RIGHT")])
    else:
        sd.append([p("CGST TCS @ 0.25%"), p(f"Rs.{total_cgst_tcs:.2f}",align="RIGHT")])
        sd.append([p("SGST TCS @ 0.25%"), p(f"Rs.{total_sgst_tcs:.2f}",align="RIGHT")])
    sd.append([p("<b>Total TCS collected & remitted</b>",bold=True,color=BLUE), p(f"<b>Rs.{total_tcs:.2f}</b>",bold=True,color=BLUE,align="RIGHT")])
    st = Table(sd, colWidths=[140*mm,40*mm])
    st.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(st)
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p("<b>How to claim this TCS credit</b>", bold=True, size=8))
    for n in [
        "The TCS amount shown above has been deposited with the Government by Univerin Private Limited.",
        f"This amount will reflect in your GSTR-2A / GSTR-2B for {quarter_name} after GSTR-8 is filed.",
        "You can claim this TCS as a credit against your GST liability while filing your GSTR-3B.",
        f"Reference this certificate number ({cert_no}) for any disputes or reconciliation.",
        "TCS rate: 0.5% as per Notification 15/2024 (Central Tax) w.e.f. 10-Jul-2024.",
        "This is a computer-generated certificate and does not require a physical signature.",
        "For queries: contact@univerin.in | Ph: 9000869619"
    ]:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p(f"Univerin Private Limited | GSTIN: {PLATFORM_GSTIN} | PAN: AADCU8846J | TAN: HYDU04484E", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf

def generate_seller_dashboard_invoice(order):
    """Doc 2 — Seller Tax Invoice (GST compliant with CGST/SGST or IGST)"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from datetime import datetime
    from decimal import Decimal
    from .tax_utils import calc_gst, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")
    GREEN = colors.HexColor("#16a34a")
    RED   = colors.HexColor("#dc2626")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []

    vendor       = order.vendor
    buyer        = order.buyer
    vendor_state = getattr(vendor, "state", PLATFORM_STATE) or PLATFORM_STATE
    # Get buyer state from delivery address
    buyer_state  = PLATFORM_STATE
    try:
        addr = buyer.addresses.filter(is_default=True).first() or buyer.addresses.first()
        if addr and addr.state:
            buyer_state = addr.state
    except:
        pass

    interstate   = is_interstate(vendor_state, buyer_state)
    vendor_sc    = get_state_code(vendor_state)
    buyer_sc     = get_state_code(buyer_state)
    sg           = getattr(vendor, "gstin", None) or ""
    has_gst      = bool(sg and sg.strip())
    sf           = getattr(vendor, "fssai_number", None) or "N/A"
    sp           = getattr(vendor, "pan", None) or "N/A"
    doc_title    = "TAX INVOICE" if has_gst else "ORDER RECEIPT"
    sg           = sg or "N/A"
    order_date   = order.created_at.strftime("%d %b %Y")
    from datetime import date as _date
    _today = _date.today()
    fy           = f"{str(_today.year)[2:]}{str(_today.year+1)[2:]}" if _today.month >= 4 else f"{str(_today.year-1)[2:]}{str(_today.year)[2:]}"

    # Generate sequential invoice number
    seller_code  = vendor.shop_name[:3].upper()
    inv_no       = InvoiceSequence.next_number(f"{seller_code}-SI", fy)

    # Header
    left  = p(f'<b><font color="#2563eb" size="16">{vendor.shop_name}</font></b>', size=16)
    right = p(f'<b>{doc_title}</b><br/><font size="8" color="#6b7280">Invoice #: {inv_no}</font><br/><font size="8" color="#6b7280">Date: {order_date}</font><br/><font size="8" color="#6b7280">Order #: {order.order_number}</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(ht)
    s.append(Spacer(1,3*mm))

    pos_text = f"Place of supply: {buyer_state} ({buyer_sc}) | Reverse charge: No"
    s.append(p(pos_text, color=GRAY, align="CENTER", size=7))
    s.append(Spacer(1,4*mm))

    # Parties
    bn = getattr(buyer, 'full_name', None) or buyer.phone_number
    pd = [
        [p("<b>Supplier (Seller)</b>", bold=True), p("<b>Recipient (Buyer)</b>", bold=True)],
        [p(f"{vendor.shop_name}<br/>{vendor.address or vendor.town}<br/>State: {vendor_state} ({vendor_sc})" + (f"<br/>GSTIN: {sg}" if has_gst else "") + (f"<br/>FSSAI: {sf}" if sf and sf != "N/A" else "") + (f"<br/>PAN: {sp}" if sp and sp != "N/A" else "")),
         p(f"{bn}<br/>Ph: {buyer.phone_number}<br/>{order.delivery_address or 'N/A'}<br/>State: {buyer_state} ({buyer_sc})")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    # Items table
    s.append(p("<b>Goods supplied</b>", bold=True, size=9))
    s.append(Spacer(1,2*mm))

    if not has_gst:
        headers = [p("<b>Item</b>",bold=True), p("<b>Qty</b>",bold=True,align="CENTER"), p("<b>Rate</b>",bold=True,align="RIGHT"), p("<b>Total</b>",bold=True,align="RIGHT")]
        col_widths = [100*mm,20*mm,25*mm,25*mm]
    elif interstate:
        headers = [p("<b>Item</b>",bold=True), p("<b>HSN</b>",bold=True,align="CENTER"), p("<b>Qty</b>",bold=True,align="CENTER"), p("<b>Rate</b>",bold=True,align="RIGHT"), p("<b>Taxable</b>",bold=True,align="RIGHT"), p("<b>GST%</b>",bold=True,align="CENTER",size=7), p("<b>IGST</b>",bold=True,align="RIGHT"), p("<b>Total</b>",bold=True,align="RIGHT")]
        col_widths = [45*mm,16*mm,12*mm,22*mm,22*mm,12*mm,20*mm,22*mm]
    else:
        headers = [p("<b>Item</b>",bold=True), p("<b>HSN</b>",bold=True,align="CENTER"), p("<b>Qty</b>",bold=True,align="CENTER"), p("<b>Rate</b>",bold=True,align="RIGHT"), p("<b>Taxable</b>",bold=True,align="RIGHT"), p("<b>GST%</b>",bold=True,align="CENTER",size=7), p("<b>CGST</b>",bold=True,align="RIGHT"), p("<b>SGST</b>",bold=True,align="RIGHT"), p("<b>Total</b>",bold=True,align="RIGHT")]
        col_widths = [39*mm,13*mm,11*mm,19*mm,19*mm,15*mm,16*mm,16*mm,18*mm]

    rows = [headers]
    subtotal = Decimal("0")
    total_cgst = Decimal("0")
    total_sgst = Decimal("0")
    total_igst = Decimal("0")

    for item in order.items.all():
        pr       = Decimal(str(item.price))
        tax = _calculate_order_item_invoice_tax(
            item, vendor_state, buyer_state
        )
        taxable = tax['taxable']
        gst_pct = Decimal(str(
            item.gst_rate_at_purchase if item.gst_rate_at_purchase is not None
            else item.product.gst_percentage or 0
        ))
        hsn      = getattr(item.product, 'hsn_code', None) or '—'
        cgst, sgst, igst = tax['cgst'], tax['sgst'], tax['igst']
        total_line = tax['total']
        subtotal   += taxable
        total_cgst += cgst
        total_sgst += sgst
        total_igst += igst

        if not has_gst:
            rows.append([p(item_label(item)), p(str(item.quantity),align="CENTER"), p(f"Rs.{pr:.2f}",align="RIGHT"), p(f"Rs.{taxable:.2f}",align="RIGHT")])
        elif interstate:
            rows.append([p(item_label(item)), p(hsn,align="CENTER"), p(str(item.quantity),align="CENTER"), p(f"Rs.{pr:.2f}",align="RIGHT"), p(f"Rs.{taxable:.2f}",align="RIGHT"), p(f"{gst_pct:.0f}%",align="CENTER"), p(f"Rs.{igst:.2f}",align="RIGHT"), p(f"Rs.{total_line:.2f}",align="RIGHT")])
        else:
            rows.append([p(item_label(item)), p(hsn,align="CENTER"), p(str(item.quantity),align="CENTER"), p(f"Rs.{pr:.2f}",align="RIGHT"), p(f"Rs.{taxable:.2f}",align="RIGHT"), p(f"{gst_pct:.0f}%",align="CENTER"), p(f"Rs.{cgst:.2f}",align="RIGHT"), p(f"Rs.{sgst:.2f}",align="RIGHT"), p(f"Rs.{total_line:.2f}",align="RIGHT")])

    it = Table(rows, colWidths=col_widths)
    it.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
    s.append(it)
    s.append(Spacer(1,3*mm))

    # Tax summary
    invoice_total = subtotal + total_cgst + total_sgst + total_igst
    if not has_gst:
        td = [
            [p("<b>Order Total</b>",bold=True,size=10,color=BLUE), p(f"<b>Rs.{invoice_total:.2f}</b>",bold=True,size=10,color=BLUE,align="RIGHT")]
        ]
    else:
        td = [[p("<b>Taxable value</b>",bold=True), p(f"Rs.{subtotal:.2f}",align="RIGHT")]]
        if interstate:
            td.append([p(f"IGST"), p(f"Rs.{total_igst:.2f}",align="RIGHT")])
        else:
            td.append([p(f"CGST"), p(f"Rs.{total_cgst:.2f}",align="RIGHT")])
            td.append([p(f"SGST"), p(f"Rs.{total_sgst:.2f}",align="RIGHT")])
        td.append([p("<b>Invoice Total</b>",bold=True,size=10,color=BLUE), p(f"<b>Rs.{invoice_total:.2f}</b>",bold=True,size=10,color=BLUE,align="RIGHT")])
    tt = Table(td, colWidths=[140*mm,40*mm])
    tt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(tt)
    s.append(Spacer(1,2*mm))
    s.append(p(f"Amount in words: {amount_in_words(invoice_total)}", color=GRAY, size=7))
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(Spacer(1,2*mm))
    notes = []
    if has_gst:
        notes = [
            f"This is a tax invoice issued by {vendor.shop_name} for goods supplied.",
            f"GSTIN of supplier: {sg} | State: {vendor_state} ({vendor_sc})",
            "This is a computer-generated invoice and does not require a physical signature.",
            "For queries: contact@univerin.in | Ph: 9000869619"
        ]
    else:
        fssai_line = f"FSSAI: {sf} | State: {vendor_state} ({vendor_sc})" if sf and sf != "N/A" else f"State: {vendor_state} ({vendor_sc})"
        notes = [
            f"This is an order receipt issued by {vendor.shop_name} for goods supplied.",
            fssai_line,
            "This seller is not registered under GST. No tax invoice is applicable.",
            "This is a computer-generated receipt and does not require a physical signature.",
            "For queries: contact@univerin.in | Ph: 9000869619"
        ]
    for n in notes:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    gstin_footer = f" | GSTIN: {sg}" if has_gst else ""
    s.append(p(f"{vendor.shop_name}{gstin_footer} | Powered by Univerin", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf

def generate_platform_invoice(order):
    """Doc 3 — Platform Invoice to Buyer (platform fee + delivery fee + GST)"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from decimal import Decimal
    from .tax_utils import calc_gst, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []

    buyer       = order.buyer
    bn          = getattr(buyer, 'full_name', None) or buyer.phone_number
    buyer_state = PLATFORM_STATE
    try:
        addr = buyer.addresses.filter(is_default=True).first() or buyer.addresses.first()
        if addr and addr.state:
            buyer_state = addr.state
    except:
        pass

    buyer_sc    = get_state_code(buyer_state)
    platform_sc = get_state_code(PLATFORM_STATE)
    interstate  = is_interstate(PLATFORM_STATE, buyer_state)
    dt          = order.created_at.strftime("%d %b %Y")
    today_d = __import__('datetime').date.today()
    fy          = f"{str(today_d.year)[2:]}{str(today_d.year+1)[2:]}" if today_d.month >= 4 else f"{str(today_d.year-1)[2:]}{str(today_d.year)[2:]}"
    inv_no      = InvoiceSequence.next_number("UNV-PF", fy)

    pf  = Decimal(str(order.platform_fee or 10))
    df  = Decimal(str(order.delivery_fee or 0))
    pf_cgst, pf_sgst, pf_igst = calc_gst(pf, 18, PLATFORM_STATE, buyer_state)
    stored_delivery_gst = getattr(order, "gst_on_delivery", None)

    if stored_delivery_gst is not None:
        delivery_tax = Decimal(str(stored_delivery_gst))

        if interstate:
            df_cgst = Decimal("0.00")
            df_sgst = Decimal("0.00")
            df_igst = delivery_tax
        else:
            df_cgst = (delivery_tax / Decimal("2")).quantize(Decimal("0.01"))
            df_sgst = delivery_tax - df_cgst
            df_igst = Decimal("0.00")
    else:
        df_cgst, df_sgst, df_igst = calc_gst(
            df, 18, PLATFORM_STATE, buyer_state
        )

    pf_total = pf + pf_cgst + pf_sgst + pf_igst
    df_total = df + df_cgst + df_sgst + df_igst
    total    = pf_total + df_total

    # Header
    left  = p('<b><font color="#2563eb" size="22">Univerin</font></b>', size=22)
    right = p(f'<b>PLATFORM INVOICE</b><br/><font size="8" color="#6b7280">Invoice #: {inv_no}</font><br/><font size="8" color="#6b7280">Date: {dt}</font><br/><font size="8" color="#6b7280">Order #: {order.order_number}</font>', size=10, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),0.5,colors.HexColor("#e5e7eb"))]))
    s.append(ht)
    s.append(Spacer(1,3*mm))
    s.append(p(f"Place of supply: {buyer_state} ({buyer_sc}) | Reverse charge: No", color=GRAY, align="CENTER", size=7))
    s.append(Spacer(1,4*mm))

    # Parties
    pd = [
        [p("<b>Billed by (Platform)</b>",bold=True), p("<b>Billed to (Buyer)</b>",bold=True)],
        [p(f"Univerin Private Limited<br/>Regd. office: 5-31, Bommana Palli, Gundagallu,<br/>Madanapalle - 517432, AP<br/>Place of business: 4/11, Sankarapuram,<br/>Govindampalli, Obulavaripalle - 516105, AP<br/>State: {PLATFORM_STATE} ({platform_sc})<br/>GSTIN: {PLATFORM_GSTIN}<br/>contact@univerin.in | Ph: 9000869619"),
         p(f"{bn}<br/>Ph: {buyer.phone_number}<br/>{order.delivery_address or 'N/A'}<br/>State: {buyer_state} ({buyer_sc})")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    # Charges table
    s.append(p("<b>Platform service charges</b>",bold=True,size=9))
    s.append(Spacer(1,2*mm))
    if interstate:
        hdr = [p("<b>Description</b>",bold=True),p("<b>SAC</b>",bold=True,align="CENTER"),p("<b>Base</b>",bold=True,align="RIGHT"),p("<b>GST 18%</b>",bold=True,align="CENTER"),p("<b>IGST</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        rows = [hdr]
        if pf > 0:
            rows.append([p("Platform fee — Marketplace facilitation"),p("998599",align="CENTER"),p(f"Rs.{pf:.2f}",align="RIGHT"),p("18%",align="CENTER"),p(f"Rs.{pf_igst:.2f}",align="RIGHT"),p(f"Rs.{pf_total:.2f}",align="RIGHT")])
        if df > 0:
            rows.append([p("Delivery fee — Logistics service"),p("996813",align="CENTER"),p(f"Rs.{df:.2f}",align="RIGHT"),p("18%",align="CENTER"),p(f"Rs.{df_igst:.2f}",align="RIGHT"),p(f"Rs.{df_total:.2f}",align="RIGHT")])
        ct = Table(rows, colWidths=[65*mm,18*mm,25*mm,20*mm,25*mm,20*mm])
    else:
        hdr = [p("<b>Description</b>",bold=True),p("<b>SAC</b>",bold=True,align="CENTER"),p("<b>Base</b>",bold=True,align="RIGHT"),p("<b>CGST 9%</b>",bold=True,align="RIGHT"),p("<b>SGST 9%</b>",bold=True,align="RIGHT"),p("<b>Total</b>",bold=True,align="RIGHT")]
        rows = [hdr]
        if pf > 0:
            rows.append([p("Platform fee — Marketplace facilitation"),p("998599",align="CENTER"),p(f"Rs.{pf:.2f}",align="RIGHT"),p(f"Rs.{pf_cgst:.2f}",align="RIGHT"),p(f"Rs.{pf_sgst:.2f}",align="RIGHT"),p(f"Rs.{pf_total:.2f}",align="RIGHT")])
        if df > 0:
            rows.append([p("Delivery fee — Logistics service"),p("996813",align="CENTER"),p(f"Rs.{df:.2f}",align="RIGHT"),p(f"Rs.{df_cgst:.2f}",align="RIGHT"),p(f"Rs.{df_sgst:.2f}",align="RIGHT"),p(f"Rs.{df_total:.2f}",align="RIGHT")])
        ct = Table(rows, colWidths=[65*mm,18*mm,25*mm,22*mm,22*mm,21*mm])

    ct.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(ct)
    s.append(Spacer(1,3*mm))

    td = [
        [p("Platform fee (incl. GST)"), p(f"Rs.{pf_total:.2f}",align="RIGHT")],
        [p("Delivery fee (incl. GST)"), p(f"Rs.{df_total:.2f}",align="RIGHT")],
        [p("<b>Total platform charges</b>",bold=True,size=10,color=BLUE), p(f"<b>Rs.{total:.2f}</b>",bold=True,size=10,color=BLUE,align="RIGHT")],
    ]
    tt = Table(td, colWidths=[140*mm,40*mm])
    tt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#eff6ff")),("PADDING",(0,0),(-1,-1),4)]))
    s.append(tt)
    s.append(Spacer(1,2*mm))
    s.append(p(f"Amount in words: {amount_in_words(total)}", color=GRAY, size=7))
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    tax_note = "GST @ 18% (IGST)" if interstate else "GST @ 18% (CGST 9% + SGST 9%)"
    for n in [
        "This invoice covers platform facilitation and delivery services provided by Univerin Private Limited.",
        f"{tax_note} is charged on platform and delivery fees as per SAC 998599 / 996813.",
        "This is a computer-generated invoice and does not require a physical signature.",
        "For queries: contact@univerin.in | Ph: 9000869619"
    ]:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p(f"Univerin Private Limited | GSTIN: {PLATFORM_GSTIN} | contact@univerin.in | 9000869619", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf


def generate_credit_note(original_invoice_type, order, reason="Refund/Return"):
    """Generate Credit Note for refund"""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, HRFlowable
    from reportlab.lib.styles import ParagraphStyle
    from io import BytesIO
    from decimal import Decimal
    from .tax_utils import calc_gst, is_interstate, get_state_code, PLATFORM_STATE, PLATFORM_GSTIN, amount_in_words
    from .models import InvoiceSequence

    BLUE  = colors.HexColor("#2563eb")
    DARK  = colors.HexColor("#111827")
    GRAY  = colors.HexColor("#6b7280")
    LIGHT = colors.HexColor("#f3f4f6")
    RED   = colors.HexColor("#dc2626")

    def p(text, font="Helvetica", size=8, color=None, align="LEFT", bold=False):
        fn = "Helvetica-Bold" if bold else font
        al = {"LEFT":0,"CENTER":1,"RIGHT":2}.get(align,0)
        return Paragraph(text, ParagraphStyle("s", fontName=fn, fontSize=size, textColor=color or DARK, alignment=al, leading=size+3))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm, topMargin=12*mm, bottomMargin=12*mm)
    s = []

    vendor       = order.vendor
    buyer        = order.buyer
    bn           = getattr(buyer, 'full_name', None) or buyer.phone_number
    vendor_state = getattr(vendor, 'state', PLATFORM_STATE) or PLATFORM_STATE
    buyer_state  = PLATFORM_STATE
    try:
        addr = buyer.addresses.filter(is_default=True).first() or buyer.addresses.first()
        if addr and addr.state:
            buyer_state = addr.state
    except:
        pass

    buyer_sc    = get_state_code(buyer_state)
    vendor_sc   = get_state_code(vendor_state)
    platform_sc = get_state_code(PLATFORM_STATE)
    dt          = order.created_at.strftime("%d %b %Y")
    today_d = __import__('datetime').date.today()
    fy          = f"{str(today_d.year)[2:]}{str(today_d.year+1)[2:]}" if today_d.month >= 4 else f"{str(today_d.year-1)[2:]}{str(today_d.year)[2:]}"
    sg          = getattr(vendor, 'gstin', None) or "N/A"

    # Determine series and issuer based on invoice type
    if original_invoice_type == 'SELLER_TO_BUYER':
        seller_code = vendor.shop_name[:3].upper()
        cn_no = InvoiceSequence.next_number(f"{seller_code}-CN", fy)
        issuer_name = vendor.shop_name
        issuer_gstin = sg
        title = "CREDIT NOTE (Against Seller Invoice)"
        color = BLUE
    elif original_invoice_type == 'PLATFORM_TO_BUYER':
        cn_no = InvoiceSequence.next_number("UNV-CN-PF", fy)
        issuer_name = "Univerin Private Limited"
        issuer_gstin = PLATFORM_GSTIN
        title = "CREDIT NOTE (Against Platform Invoice)"
        color = BLUE
    else:  # COMMISSION
        cn_no = InvoiceSequence.next_number("UNV-CN-CM", fy)
        issuer_name = "Univerin Private Limited"
        issuer_gstin = PLATFORM_GSTIN
        title = "CREDIT NOTE (Against Commission Invoice)"
        color = BLUE

    from datetime import datetime
    today = datetime.now().strftime("%d %b %Y")

    # Header
    left  = p(f'<b><font color="#dc2626" size="20">CREDIT NOTE</font></b>', size=20)
    right = p(f'<b>{title}</b><br/><font size="8" color="#6b7280">CN #: {cn_no}</font><br/><font size="8" color="#6b7280">Date: {today}</font><br/><font size="8" color="#6b7280">Against Order #: {order.order_number}</font><br/><font size="8" color="#6b7280">Reason: {reason}</font>', size=9, align='RIGHT')
    ht = Table([[left, right]], colWidths=[90*mm, 90*mm])
    ht.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,0),1,RED)]))
    s.append(ht)
    s.append(Spacer(1,3*mm))
    s.append(p("This credit note reverses the charges in the original invoice.", color=RED, align="CENTER", size=8, bold=True))
    s.append(Spacer(1,4*mm))

    # Parties
    pd = [
        [p("<b>Issued by</b>",bold=True), p("<b>Issued to</b>",bold=True)],
        [p(f"{issuer_name}<br/>GSTIN: {issuer_gstin}"),
         p(f"{bn}<br/>Ph: {buyer.phone_number}<br/>{order.delivery_address or 'N/A'}")]
    ]
    pt = Table(pd, colWidths=[90*mm,90*mm])
    pt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("VALIGN",(0,0),(-1,-1),"TOP"),("PADDING",(0,0),(-1,-1),5)]))
    s.append(pt)
    s.append(Spacer(1,4*mm))

    # Items being reversed
    if original_invoice_type == 'SELLER_TO_BUYER':
        s.append(p("<b>Items being credited back</b>",bold=True,size=9))
        s.append(Spacer(1,2*mm))
        interstate = is_interstate(vendor_state, buyer_state)
        if interstate:
            hdr = [p("<b>Item</b>",bold=True),p("<b>HSN</b>",bold=True,align="CENTER"),p("<b>Qty</b>",bold=True,align="CENTER"),p("<b>Rate</b>",bold=True,align="RIGHT"),p("<b>Taxable</b>",bold=True,align="RIGHT"),p("<b>IGST</b>",bold=True,align="RIGHT"),p("<b>Credit</b>",bold=True,align="RIGHT")]
            cw = [50*mm,16*mm,12*mm,22*mm,22*mm,22*mm,26*mm]
        else:
            hdr = [p("<b>Item</b>",bold=True),p("<b>HSN</b>",bold=True,align="CENTER"),p("<b>Qty</b>",bold=True,align="CENTER"),p("<b>Rate</b>",bold=True,align="RIGHT"),p("<b>Taxable</b>",bold=True,align="RIGHT"),p("<b>CGST</b>",bold=True,align="RIGHT"),p("<b>SGST</b>",bold=True,align="RIGHT"),p("<b>Credit</b>",bold=True,align="RIGHT")]
            cw = [42*mm,14*mm,10*mm,18*mm,18*mm,16*mm,16*mm,18*mm]

        rows = [hdr]
        total_credit = Decimal("0")
        for item in order.items.all():
            pr      = Decimal(str(item.price))
            tax = _calculate_order_item_invoice_tax(
                item, vendor_state, buyer_state
            )
            taxable = tax['taxable']
            gst_pct = Decimal(str(
                item.gst_rate_at_purchase if item.gst_rate_at_purchase is not None
                else item.product.gst_percentage or 0
            ))
            hsn     = getattr(item.product, 'hsn_code', None) or "—"
            cgst, sgst, igst = tax['cgst'], tax['sgst'], tax['igst']
            credit = tax['total']
            total_credit += credit
            if interstate:
                rows.append([p(item_label(item)),p(hsn,align="CENTER"),p(str(item.quantity),align="CENTER"),p(f"Rs.{pr:.2f}",align="RIGHT"),p(f"Rs.{taxable:.2f}",align="RIGHT"),p(f"Rs.{igst:.2f}",align="RIGHT"),p(f"Rs.{credit:.2f}",align="RIGHT")])
            else:
                rows.append([p(item_label(item)),p(hsn,align="CENTER"),p(str(item.quantity),align="CENTER"),p(f"Rs.{pr:.2f}",align="RIGHT"),p(f"Rs.{taxable:.2f}",align="RIGHT"),p(f"Rs.{cgst:.2f}",align="RIGHT"),p(f"Rs.{sgst:.2f}",align="RIGHT"),p(f"Rs.{credit:.2f}",align="RIGHT")])

        it = Table(rows, colWidths=cw)
        it.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),3),("FONTSIZE",(0,0),(-1,-1),7)]))
        s.append(it)

    elif original_invoice_type == 'PLATFORM_TO_BUYER':
        # The fee of a multi-shop payment is not part of any one order.
        pf = Decimal('0') if order.multi_checkout_id else Decimal(str(order.platform_fee or 10))
        df = Decimal(str(order.delivery_fee or 0))
        pf_cgst, pf_sgst, pf_igst = calc_gst(pf, 18, PLATFORM_STATE, buyer_state)
        df_cgst, df_sgst, df_igst = calc_gst(df, 18, PLATFORM_STATE, buyer_state)
        total_credit = pf + pf_cgst + pf_sgst + pf_igst + df + df_cgst + df_sgst + df_igst

        rows = [
            [p("<b>Description</b>",bold=True),p("<b>Base</b>",bold=True,align="RIGHT"),p("<b>GST%</b>",bold=True,align="RIGHT"),p("<b>Credit</b>",bold=True,align="RIGHT")],
            [p("Platform fee credit"),p(f"Rs.{pf:.2f}",align="RIGHT"),p(f"Rs.{pf_cgst+pf_sgst+pf_igst:.2f}",align="RIGHT"),p(f"Rs.{pf+pf_cgst+pf_sgst+pf_igst:.2f}",align="RIGHT")],
            [p("Delivery fee credit"),p(f"Rs.{df:.2f}",align="RIGHT"),p(f"Rs.{df_cgst+df_sgst+df_igst:.2f}",align="RIGHT"),p(f"Rs.{df+df_cgst+df_sgst+df_igst:.2f}",align="RIGHT")],
        ]
        it = Table(rows, colWidths=[80*mm,30*mm,30*mm,30*mm])
        it.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),4)]))
        s.append(it)
    else:
        comm = Decimal(str(order.commission_amount or 0))
        comm_cgst, comm_sgst, comm_igst = calc_gst(comm, 18, PLATFORM_STATE, vendor_state)
        total_credit = comm + comm_cgst + comm_sgst + comm_igst
        rows = [
            [p("<b>Description</b>",bold=True),p("<b>Amount</b>",bold=True,align="RIGHT")],
            [p("Commission credit"),p(f"Rs.{comm:.2f}",align="RIGHT")],
            [p("GST on commission credit"),p(f"Rs.{comm_cgst+comm_sgst+comm_igst:.2f}",align="RIGHT")],
        ]
        it = Table(rows, colWidths=[130*mm,40*mm])
        it.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),LIGHT),("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("INNERGRID",(0,0),(-1,-1),0.5,colors.HexColor("#e5e7eb")),("PADDING",(0,0),(-1,-1),4)]))
        s.append(it)

    s.append(Spacer(1,3*mm))
    td = [[p("<b>Total credit amount</b>",bold=True,size=11,color=RED), p(f"<b>- Rs.{total_credit:.2f}</b>",bold=True,size=11,color=RED,align="RIGHT")]]
    tt = Table(td, colWidths=[140*mm,40*mm])
    tt.setStyle(TableStyle([("BOX",(0,0),(-1,-1),1,RED),("BACKGROUND",(0,0),(-1,-1),colors.HexColor("#fef2f2")),("PADDING",(0,0),(-1,-1),6)]))
    s.append(tt)
    s.append(Spacer(1,2*mm))
    s.append(p(f"Credit amount in words: {amount_in_words(total_credit)}", color=GRAY, size=7))
    s.append(Spacer(1,4*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    for n in [
        f"This credit note is issued against Order #{order.order_number}.",
        f"Reason: {reason}",
        "This credit note reverses the tax liability in the original invoice.",
        "This is a computer-generated credit note and does not require a physical signature.",
        "For queries: contact@univerin.in | Ph: 9000869619"
    ]:
        s.append(p("• "+n, color=GRAY, size=7))
    s.append(Spacer(1,3*mm))
    s.append(HRFlowable(width="100%",thickness=0.5,color=colors.HexColor("#e5e7eb")))
    s.append(p(f"{issuer_name} | GSTIN: {issuer_gstin}", color=GRAY, align="CENTER", size=7))
    s.append(p("Powering your local business.", bold=True, color=BLUE, align="CENTER"))
    doc.build(s)
    buf.seek(0)
    return buf
