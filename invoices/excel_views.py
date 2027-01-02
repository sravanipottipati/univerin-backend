from django.http import HttpResponseForbidden
from users.permissions import is_platform_admin
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from django.http import HttpResponse
from django.contrib.admin.views.decorators import staff_member_required
from django.utils.decorators import method_decorator
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from orders.models import Order
from decimal import Decimal
from datetime import datetime
from django.utils import timezone

BLUE_FILL = PatternFill("solid", fgColor="2563EB")
ORANGE_FILL = PatternFill("solid", fgColor="F97316")
GREEN_FILL = PatternFill("solid", fgColor="16A34A")
LIGHT_FILL = PatternFill("solid", fgColor="F3F4F6")
WHITE_FONT = Font(color="FFFFFF", bold=True, size=11)
BOLD_FONT = Font(bold=True, size=10)
NORMAL_FONT = Font(size=10)

def style_header(cell, fill=None):
    cell.font = WHITE_FONT
    cell.fill = fill or BLUE_FILL
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    cell.border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin")
    )

def style_cell(cell, bold=False, align="left"):
    cell.font = BOLD_FONT if bold else NORMAL_FONT
    cell.alignment = Alignment(horizontal=align, vertical="center")
    cell.border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin")
    )

def add_univerin_header(ws, title, subtitle=""):
    ws.merge_cells("A1:H1")
    ws["A1"] = "UNIVERIN PRIVATE LIMITED"
    ws["A1"].font = Font(bold=True, size=16, color="2563EB")
    ws["A1"].alignment = Alignment(horizontal="center")

    ws.merge_cells("A2:H2")
    ws["A2"] = "Regd: 5-31, Bommana Palli, Madanapalle - 517432, AP | Business: 4/11, Sankarapuram, Govindampalli, Obulavaripalle - 516105, AP | GSTIN: 37AADCU8846J1ZP"
    ws["A2"].font = Font(size=9, color="6B7280")
    ws["A2"].alignment = Alignment(horizontal="center")

    ws.merge_cells("A3:H3")
    ws["A3"] = title
    ws["A3"].font = Font(bold=True, size=13)
    ws["A3"].alignment = Alignment(horizontal="center")

    if subtitle:
        ws.merge_cells("A4:H4")
        ws["A4"] = subtitle
        ws["A4"].font = Font(size=10, color="6B7280")
        ws["A4"].alignment = Alignment(horizontal="center")

    return 6  # Start data from row 6


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def seller_monthly_excel(request):
    """Seller downloads their monthly earnings Excel"""
    try:
        vendor = request.user.vendor
    except Exception:
        from rest_framework.response import Response
        return Response({"error": "Vendor not found"}, status=404)

    month = int(request.GET.get("month", datetime.now().month))
    year = int(request.GET.get("year", datetime.now().year))

    # Same figures and dates as the settlement that is paid (billing/earnings.py).
    from billing.earnings import seller_earning, with_money
    orders = (with_money(Order.objects.filter(vendor=vendor, status="delivered"))
              .filter(done_at__month=month, done_at__year=year).order_by("done_at"))
    rows = [(order, seller_earning(order)) for order in orders]

    wb = openpyxl.Workbook()

    # ── Sheet 1: Order Summary ──────────────────────────────────────────
    ws1 = wb.active
    ws1.title = "Order Summary"
    month_name = datetime(year, month, 1).strftime("%B %Y")
    start_row = add_univerin_header(ws1, f"Monthly Earnings Statement — {month_name}", f"Seller: {vendor.shop_name}")

    headers = ["Order", "Delivered", "Food Sales", "Commission", "GST on Commission", "Delivery Share", "TDS / TCS", "Total Deductions", "You Receive", "Payout"]
    col_widths = [20, 15, 15, 15, 20, 16, 12, 18, 15, 12]

    for col, (h, w) in enumerate(zip(headers, col_widths), 1):
        cell = ws1.cell(row=start_row, column=col, value=h)
        style_header(cell)
        ws1.column_dimensions[get_column_letter(col)].width = w

    ws1.row_dimensions[start_row].height = 30

    KEYS = ("food", "commission", "commission_gst", "delivery_share", "tax", "you_get")
    total = {k: sum((e[k] for _, e in rows), Decimal("0")) for k in KEYS}

    def amounts(e):
        values = [e["food"], e["commission"], e["commission_gst"], e["delivery_share"], e["tax"], e["food"] - e["you_get"], e["you_get"]]
        return [f"Rs.{v:.2f}" for v in values]

    for i, (order, e) in enumerate(rows):
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [order.order_number, timezone.localtime(order.done_at).strftime("%d %b %Y"), *amounts(e),
                    {"paid": "Paid", "on_hold": "On hold"}.get(e["state"], "Pending")]
        for col, val in enumerate(row_data, 1):
            cell = ws1.cell(row=start_row + 1 + i, column=col, value=val)
            style_cell(cell, align="left" if col == 1 else "center" if col in (2, 10) else "right")
            cell.fill = fill

    # Total row
    total_row = start_row + 1 + len(rows)
    for col, val in enumerate(["TOTAL", "", *amounts(total), ""], 1):
        cell = ws1.cell(row=total_row, column=col, value=val)
        cell.font = Font(bold=True, size=10, color="FFFFFF")
        cell.fill = GREEN_FILL
        cell.alignment = Alignment(horizontal="right" if col > 2 else "center", vertical="center")
        cell.border = Border(left=Side(style="thin"), right=Side(style="thin"), top=Side(style="thin"), bottom=Side(style="thin"))

    # Summary box
    paid = sum((e["you_get"] for _, e in rows if e["state"] == "paid"), Decimal("0"))
    ws1.cell(row=total_row + 2, column=1, value="SUMMARY").font = Font(bold=True, size=12)
    for j, (label, value) in enumerate([("Food sales", total["food"]), ("Total deductions", total["food"] - total["you_get"]),
                                        ("YOU RECEIVE", total["you_get"]), ("Already paid", paid), ("Still to be paid", total["you_get"] - paid)]):
        for col, val in ((1, label), (2, f"Rs.{value:.2f}")):
            cell = ws1.cell(row=total_row + 3 + j, column=col, value=val)
            cell.font = Font(bold=label == "YOU RECEIVE", size=10, color="16A34A" if label == "YOU RECEIVE" else "111827")

    # ── Sheet 2: GST Details ────────────────────────────────────────────
    ws2 = wb.create_sheet("GST Details")
    start_row2 = add_univerin_header(ws2, f"GST Details — {month_name}", f"Seller: {vendor.shop_name} | GSTIN: {getattr(vendor, 'gstin', 'N/A') or 'N/A'}")

    gst_headers = ["Order ID", "Date", "Taxable Value", "Commission", "GST on Commission (18%)", "CGST (9%)", "SGST (9%)", "TDS / TCS"]
    gst_widths  = [20, 15, 15, 15, 22, 12, 12, 12]
    for col, (h, w) in enumerate(zip(gst_headers, gst_widths), 1):
        cell = ws2.cell(row=start_row2, column=col, value=h)
        style_header(cell, ORANGE_FILL)
        ws2.column_dimensions[get_column_letter(col)].width = w
    ws2.row_dimensions[start_row2].height = 30

    for i, (order, e) in enumerate(rows):
        row = start_row2 + 1 + i
        ov, comm, gst, tcs = e["food"], e["commission"], e["commission_gst"], e["tax"]
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [
            order.order_number,
            timezone.localtime(order.done_at).strftime("%d %b %Y"),
            f"Rs.{ov:.2f}",
            f"Rs.{comm:.2f}",
            f"Rs.{gst:.2f}",
            f"Rs.{gst/2:.2f}",
            f"Rs.{gst/2:.2f}",
            f"Rs.{tcs:.2f}",
        ]
        aligns = ["left","center","right","right","right","right","right","right"]
        for col, (val, align) in enumerate(zip(row_data, aligns), 1):
            cell = ws2.cell(row=row, column=col, value=val)
            style_cell(cell, align=align)
            cell.fill = fill

    # Save
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="univerin_earnings_{vendor.shop_name}_{month_name}.xlsx"'.replace(" ", "_")
    wb.save(response)
    return response


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_billing_excel(request):
    """Admin downloads all billing data Excel"""
    if not is_platform_admin(request.user):
        return HttpResponseForbidden("Admin access required")
    # Support both admin session and JWT
    if not request.user.is_authenticated:
        from rest_framework.response import Response
        return Response({"error": "Login required"}, status=401)

    month = int(request.GET.get("month", datetime.now().month))
    year  = int(request.GET.get("year", datetime.now().year))
    month_name = datetime(year, month, 1).strftime("%B %Y")

    orders = Order.objects.filter(
        status="delivered",
        created_at__month=month,
        created_at__year=year
    ).select_related("vendor", "buyer").order_by("created_at")

    wb = openpyxl.Workbook()

    # ── Sheet 1: GSTR-1 Sales Register ─────────────────────────────────
    ws1 = wb.active
    ws1.title = "GSTR-1 Sales"
    start_row = add_univerin_header(ws1, f"GSTR-1 Sales Register — {month_name}", "Outward Supplies")
    headers = ["Order ID", "Date", "Buyer", "Vendor", "Taxable Value", "CGST", "SGST", "Total Invoice"]
    widths  = [20, 15, 20, 20, 15, 12, 12, 15]
    for col, (h, w) in enumerate(zip(headers, widths), 1):
        cell = ws1.cell(row=start_row, column=col, value=h)
        style_header(cell)
        ws1.column_dimensions[get_column_letter(col)].width = w
    ws1.row_dimensions[start_row].height = 30

    from orders.multi_shop_reports import kept_platform_fees
    multi_fees = kept_platform_fees(orders)      # one fee for all the orders of a multi-shop payment
    t_taxable = Decimal("0"); t_total = Decimal("0")
    for i, order in enumerate(orders):
        row = start_row + 1 + i
        ov   = Decimal(str(order.subtotal or 0))
        fee, fee_gst = multi_fees.get(order.id, (Decimal(str(order.platform_fee or 0)), Decimal("0")))
        gst  = Decimal(str(order.gst_on_platform or 0)) + fee_gst
        total = ov + gst + fee + Decimal(str(order.delivery_fee or 0))
        t_taxable += ov; t_total += total
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [
            str(order.id)[:12].upper(),
            order.created_at.strftime("%d %b %Y"),
            getattr(order.buyer, "phone", "N/A"),
            order.vendor.shop_name,
            f"Rs.{ov:.2f}",
            f"Rs.{gst/2:.2f}",
            f"Rs.{gst/2:.2f}",
            f"Rs.{total:.2f}",
        ]
        aligns = ["left","center","left","left","right","right","right","right"]
        for col, (val, align) in enumerate(zip(row_data, aligns), 1):
            cell = ws1.cell(row=row, column=col, value=val)
            style_cell(cell, align=align)
            cell.fill = fill

    # GSTR-1 total
    tr = start_row + 1 + len(orders)
    for col, val in enumerate(["TOTAL", "", "", "", f"Rs.{t_taxable:.2f}", "", "", f"Rs.{t_total:.2f}"], 1):
        cell = ws1.cell(row=tr, column=col, value=val)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = BLUE_FILL
        cell.alignment = Alignment(horizontal="right" if col > 4 else "center")

    # ── Sheet 2: GSTR-8 TCS Register ───────────────────────────────────
    ws2 = wb.create_sheet("GSTR-8 TCS")
    start_row2 = add_univerin_header(ws2, f"GSTR-8 TCS Register — {month_name}", "Tax Collected at Source u/s 52 CGST Act")
    tcs_headers = ["Order ID", "Date", "Vendor", "Vendor GSTIN", "Taxable Value", "CGST TCS (0.5%)", "SGST TCS (0.5%)", "Total TCS"]
    tcs_widths  = [20, 15, 20, 20, 15, 18, 18, 12]
    for col, (h, w) in enumerate(zip(tcs_headers, tcs_widths), 1):
        cell = ws2.cell(row=start_row2, column=col, value=h)
        style_header(cell, ORANGE_FILL)
        ws2.column_dimensions[get_column_letter(col)].width = w
    ws2.row_dimensions[start_row2].height = 30

    t_tcs = Decimal("0")
    for i, order in enumerate(orders):
        row = start_row2 + 1 + i
        ov  = Decimal(str(order.subtotal or 0))
        tcs = Decimal(str(order.tcs_amount or 0))
        t_tcs += tcs
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [
            str(order.id)[:12].upper(),
            order.created_at.strftime("%d %b %Y"),
            order.vendor.shop_name,
            getattr(order.vendor, "gstin", "N/A") or "N/A",
            f"Rs.{ov:.2f}",
            f"Rs.{tcs/2:.2f}",
            f"Rs.{tcs/2:.2f}",
            f"Rs.{tcs:.2f}",
        ]
        aligns = ["left","center","left","left","right","right","right","right"]
        for col, (val, align) in enumerate(zip(row_data, aligns), 1):
            cell = ws2.cell(row=row, column=col, value=val)
            style_cell(cell, align=align)
            cell.fill = fill

    tr2 = start_row2 + 1 + len(orders)
    for col, val in enumerate(["TOTAL", "", "", "", "", "", "", f"Rs.{t_tcs:.2f}"], 1):
        cell = ws2.cell(row=tr2, column=col, value=val)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = ORANGE_FILL
        cell.alignment = Alignment(horizontal="right" if col > 4 else "center")

    # ── Sheet 3: Commission Register ────────────────────────────────────
    ws3 = wb.create_sheet("Commission Register")
    start_row3 = add_univerin_header(ws3, f"Commission Register — {month_name}", "Platform Commission & GST")
    comm_headers = ["Order ID", "Date", "Vendor", "Category", "Order Value", "Commission Rate", "Commission", "GST (18%)", "Total Commission"]
    comm_widths  = [20, 15, 20, 15, 15, 16, 14, 12, 18]
    for col, (h, w) in enumerate(zip(comm_headers, comm_widths), 1):
        cell = ws3.cell(row=start_row3, column=col, value=h)
        style_header(cell, GREEN_FILL)
        ws3.column_dimensions[get_column_letter(col)].width = w
    ws3.row_dimensions[start_row3].height = 30

    t_comm = Decimal("0"); t_gst_comm = Decimal("0")
    for i, order in enumerate(orders):
        row = start_row3 + 1 + i
        ov   = Decimal(str(order.subtotal or 0))
        comm = Decimal(str(order.commission_amount or 0))
        gst  = Decimal(str(order.gst_on_platform or 0))
        t_comm += comm; t_gst_comm += gst
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [
            str(order.id)[:12].upper(),
            order.created_at.strftime("%d %b %Y"),
            order.vendor.shop_name,
            getattr(order.vendor, "category", "N/A") or "N/A",
            f"Rs.{ov:.2f}",
            f"{order.commission_rate or 0}%",
            f"Rs.{comm:.2f}",
            f"Rs.{gst:.2f}",
            f"Rs.{comm+gst:.2f}",
        ]
        aligns = ["left","center","left","left","right","center","right","right","right"]
        for col, (val, align) in enumerate(zip(row_data, aligns), 1):
            cell = ws3.cell(row=row, column=col, value=val)
            style_cell(cell, align=align)
            cell.fill = fill

    tr3 = start_row3 + 1 + len(orders)
    for col, val in enumerate(["TOTAL", "", "", "", "", "", f"Rs.{t_comm:.2f}", f"Rs.{t_gst_comm:.2f}", f"Rs.{t_comm+t_gst_comm:.2f}"], 1):
        cell = ws3.cell(row=tr3, column=col, value=val)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = GREEN_FILL
        cell.alignment = Alignment(horizontal="right" if col > 5 else "center")

    # ── Sheet 4: Settlement Summary ─────────────────────────────────────
    ws4 = wb.create_sheet("Settlement Summary")
    start_row4 = add_univerin_header(ws4, f"Settlement Summary — {month_name}", "Vendor wise Net Payout")
    sett_headers = ["Vendor", "Category", "Total Orders", "Gross Value", "Commission", "TCS", "Net Payout", "Bank A/C"]
    sett_widths  = [25, 15, 14, 15, 15, 12, 15, 20]
    for col, (h, w) in enumerate(zip(sett_headers, sett_widths), 1):
        cell = ws4.cell(row=start_row4, column=col, value=h)
        style_header(cell, PatternFill("solid", fgColor="7C3AED"))
        ws4.column_dimensions[get_column_letter(col)].width = w
    ws4.row_dimensions[start_row4].height = 30

    from django.db.models import Sum, Count
    vendor_summary = orders.values(
        "vendor__shop_name", "vendor__category", "vendor__shop_name"
    ).annotate(
        total_orders=Count("id"),
        gross=Sum("subtotal"),
        commission=Sum("commission_amount"),
        tcs=Sum("tcs_amount")
    )

    for i, v in enumerate(vendor_summary):
        row = start_row4 + 1 + i
        gross = Decimal(str(v["gross"] or 0))
        comm  = Decimal(str(v["commission"] or 0))
        tcs   = Decimal(str(v["tcs"] or 0))
        net   = gross - comm - tcs
        fill  = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [
            v["vendor__shop_name"],
            v["vendor__category"] or "N/A",
            str(v["total_orders"]),
            f"Rs.{gross:.2f}",
            f"Rs.{comm:.2f}",
            f"Rs.{tcs:.2f}",
            f"Rs.{net:.2f}",
            v["vendor__shop_name"] or "N/A",
        ]
        aligns = ["left","left","center","right","right","right","right","left"]
        for col, (val, align) in enumerate(zip(row_data, aligns), 1):
            cell = ws4.cell(row=row, column=col, value=val)
            style_cell(cell, align=align)
            cell.fill = fill
            if col == 7:
                cell.font = Font(bold=True, size=10, color="16A34A")

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="univerin_admin_billing_{month_name}.xlsx"'.replace(" ", "_")
    wb.save(response)
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def platform_invoices_zip(request):
    """Monthly ZIP of all platform invoices (Doc 3) for admin GST filing"""
    if not is_platform_admin(request.user):
        return HttpResponseForbidden("Admin access required")
    import zipfile
    from io import BytesIO
    from orders.models import Order
    from .invoice_generator import generate_platform_invoice
    from datetime import datetime

    # Get month/year from query params
    month = int(request.GET.get('month', datetime.now().month))
    year  = int(request.GET.get('year',  datetime.now().year))

    orders = Order.objects.filter(
        status='delivered',
        created_at__month=month,
        created_at__year=year
    ).prefetch_related('items__product', 'buyer__addresses')

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for order in orders:
            try:
                from .v2 import breakdown_of, buyer_bill
                pdf_buf = buyer_bill(order) if breakdown_of(order) else generate_platform_invoice(order)
                filename = f"platform_invoice_{order.order_number}.pdf"
                zf.writestr(filename, pdf_buf.read())
            except Exception as e:
                print(f"Error generating platform invoice for {order.order_number}: {e}")
        # Multi-shop payments: their one platform fee has its own bill.
        from orders.models import MultiShopCheckout
        from .v2 import multi_checkout_bill
        for checkout in MultiShopCheckout.objects.filter(orders__in=orders).distinct():
            try:
                zf.writestr(f"platform_fee_{str(checkout.id)[:8].upper()}.pdf", multi_checkout_bill(checkout).read())
            except Exception as e:
                print(f"Error generating platform fee bill for {checkout.id}: {e}")

    zip_buf.seek(0)
    month_name = datetime(year, month, 1).strftime("%B_%Y")
    response = HttpResponse(zip_buf, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="platform_invoices_{month_name}.zip"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def commission_invoices_zip(request):
    """Monthly ZIP of all commission invoices (Doc 4) for admin GST filing"""
    if not is_platform_admin(request.user):
        return HttpResponseForbidden("Admin access required")
    import zipfile
    from io import BytesIO
    from orders.models import Order
    from .invoice_generator import generate_commission_invoice
    from datetime import datetime

    month = int(request.GET.get('month', datetime.now().month))
    year  = int(request.GET.get('year',  datetime.now().year))

    orders = Order.objects.filter(
        status='delivered',
        created_at__month=month,
        created_at__year=year
    ).prefetch_related('items__product')

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for order in orders:
            try:
                from .v2 import breakdown_of, restaurant_order_statement
                pdf_buf = restaurant_order_statement(order) if breakdown_of(order) else generate_commission_invoice(order)
                filename = f"commission_invoice_{order.order_number}.pdf"
                zf.writestr(filename, pdf_buf.read())
            except Exception as e:
                print(f"Error generating commission invoice for {order.order_number}: {e}")

    zip_buf.seek(0)
    month_name = datetime(year, month, 1).strftime("%B_%Y")
    response = HttpResponse(zip_buf, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="commission_invoices_{month_name}.zip"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def tcs_excel(request):
    """Admin downloads TCS Excel per month"""
    if not is_platform_admin(request.user):
        return HttpResponseForbidden("Admin access required")
    month = int(request.GET.get("month", datetime.now().month))
    year  = int(request.GET.get("year", datetime.now().year))
    month_name = datetime(year, month, 1).strftime("%B %Y")
    from .tax_utils import calc_tcs, PLATFORM_STATE
    from decimal import Decimal
    orders = Order.objects.filter(
        status="delivered",
        created_at__month=month,
        created_at__year=year,
    ).select_related("vendor").order_by("created_at")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "TCS Register"
    start_row = add_univerin_header(ws, f"GST TCS Register — {month_name}", "Section 52 CGST Act | Rate: 0.5%")
    headers = ["Order ID", "Date", "Vendor", "GSTIN", "Order Value", "CGST TCS", "SGST TCS", "Total TCS"]
    widths  = [20, 15, 25, 20, 15, 12, 12, 12]
    for col, (h, w) in enumerate(zip(headers, widths), 1):
        cell = ws.cell(row=start_row, column=col, value=h)
        style_header(cell)
        ws.column_dimensions[get_column_letter(col)].width = w
    t_ov = Decimal("0"); t_tcs = Decimal("0")
    for i, order in enumerate(orders):
        vendor = order.vendor
        gstin = getattr(vendor, "gstin", "") or ""
        if not gstin.strip():
            continue
        row = start_row + 1 + i
        ov = Decimal(str(order.subtotal or 0))
        vendor_state = getattr(vendor, "state", PLATFORM_STATE) or PLATFORM_STATE
        cgst_tcs, sgst_tcs, igst_tcs = calc_tcs(ov, vendor_state, PLATFORM_STATE)
        tcs_total = cgst_tcs + sgst_tcs + igst_tcs
        t_ov += ov; t_tcs += tcs_total
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        row_data = [str(order.id)[:12].upper(), order.created_at.strftime("%d %b %Y"), vendor.shop_name, gstin, f"Rs.{ov:.2f}", f"Rs.{cgst_tcs:.2f}", f"Rs.{sgst_tcs:.2f}", f"Rs.{tcs_total:.2f}"]
        for col, val in enumerate(row_data, 1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.fill = fill
            style_cell(cell)
    total_row = start_row + 1 + orders.count()
    ws.cell(row=total_row, column=1, value="TOTAL").font = Font(bold=True)
    ws.cell(row=total_row, column=5, value=f"Rs.{t_ov:.2f}").font = Font(bold=True)
    ws.cell(row=total_row, column=8, value=f"Rs.{t_tcs:.2f}").font = Font(bold=True)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    response = HttpResponse(buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f"attachment; filename=univerin_tcs_{month}_{year}.xlsx"
    return response


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def tds_excel(request):
    """Admin downloads TDS Excel per month"""
    if not is_platform_admin(request.user):
        return HttpResponseForbidden("Admin access required")
    month = int(request.GET.get("month", datetime.now().month))
    year  = int(request.GET.get("year", datetime.now().year))
    month_name = datetime(year, month, 1).strftime("%B %Y")
    from .tax_utils import calc_tds_194o
    from decimal import Decimal
    orders = Order.objects.filter(
        status="delivered",
        created_at__month=month,
        created_at__year=year,
    ).select_related("vendor").order_by("created_at")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "TDS Register"
    start_row = add_univerin_header(ws, f"TDS u/s 194-O Register — {month_name}", "Income Tax Act | Rate: 1%")
    headers = ["Order ID", "Date", "Vendor", "PAN", "Order Value", "TDS 1%"]
    widths  = [20, 15, 25, 15, 15, 12]
    for col, (h, w) in enumerate(zip(headers, widths), 1):
        cell = ws.cell(row=start_row, column=col, value=h)
        style_header(cell)
        ws.column_dimensions[get_column_letter(col)].width = w
    t_ov = Decimal("0"); t_tds = Decimal("0")
    for i, order in enumerate(orders):
        row = start_row + 1 + i
        ov = Decimal(str(order.subtotal or 0))
        tds = calc_tds_194o(ov)
        t_ov += ov; t_tds += tds
        fill = LIGHT_FILL if i % 2 == 0 else PatternFill("solid", fgColor="FFFFFF")
        pan = getattr(order.vendor, "pan", "N/A") or "N/A"
        row_data = [str(order.id)[:12].upper(), order.created_at.strftime("%d %b %Y"), order.vendor.shop_name, pan, f"Rs.{ov:.2f}", f"Rs.{tds:.2f}"]
        for col, val in enumerate(row_data, 1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.fill = fill
            style_cell(cell)
    total_row = start_row + 1 + orders.count()
    ws.cell(row=total_row, column=1, value="TOTAL").font = Font(bold=True)
    ws.cell(row=total_row, column=5, value=f"Rs.{t_ov:.2f}").font = Font(bold=True)
    ws.cell(row=total_row, column=6, value=f"Rs.{t_tds:.2f}").font = Font(bold=True)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    response = HttpResponse(buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f"attachment; filename=univerin_tds_{month}_{year}.xlsx"
    return response
