"""Order again (19 Dec 2026): the buyer's last delivered orders on Home, and one tap to fill the cart.

Everything is checked as it is today: prices, sizes, options and stock. Items that cannot be ordered the
same way now are left out and named. A cake with its own message or delivery time is never repeated
silently, because the old date and message would be wrong.
"""
from decimal import Decimal

from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from vendors.customisation import CustomisationError, resolve_selection, selection_from_lines
from vendors.hours import status as shop_status
from vendors.image_url import https_image_url

from .models import Cart, Order

LOOK_BACK = 40
SHOW = 5


def item_name(i):
    return f'{i.product.name} ({i.variant.name})' if i.variant else i.product.name


def ready_line(item, vendor):
    """(unit price before any margin, saved choices, key) when this item can be ordered the same way today, else None."""
    p, v = item.product, item.variant
    if p.vendor_id != vendor.id or not p.is_available or p.is_draft or item.quantity < 1:
        return None
    if v is None and len(p.variants.all()):
        return None                              # the size they had is gone
    if v and (not v.is_available or item.quantity > v.stock_quantity):
        return None
    if any(g.get('type') not in ('single', 'multi') for g in p.customisations or []):
        return None                              # a message or a date: the buyer must give it again
    try:
        lines, extra, key = resolve_selection(p.customisations, selection_from_lines(item.customisation))
    except CustomisationError:
        return None
    return (v.price if v else p.price) + extra, lines, key


def orders_of(buyer):
    return (Order.objects.filter(buyer=buyer, status='delivered', vendor__status='approved', vendor__is_visible=True)
            .select_related('vendor').prefetch_related('items__product__variants', 'items__variant').order_by('-created_at'))


class OrderAgainView(APIView):
    """GET: up to 5 different past orders that can be ordered now."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from billing.choice import Pricer
        pricer, seen, out = Pricer(request.user), set(), []
        for order in orders_of(request.user)[:LOOK_BACK]:
            items = list(order.items.all())
            same = (order.vendor_id, frozenset((i.product_id, i.variant_id) for i in items))
            if same in seen:
                continue
            seen.add(same)
            ready = [(i, line) for i in items for line in [ready_line(i, order.vendor)] if line]
            if not ready:
                continue
            now = shop_status(order.vendor)
            out.append({
                'order_id': str(order.id), 'vendor_id': str(order.vendor_id), 'shop_name': order.vendor.shop_name,
                'is_open': now['open'], 'closed_reason': now['reason'], 'opens_at': now['opens_at'],
                'ordered_at': order.created_at.isoformat(),
                'image': next((https_image_url(i.product.image) for i, _ in ready if i.product.image), None),
                'items': [{'name': item_name(i), 'quantity': i.quantity} for i, _ in ready],
                'left_out': len(items) - len(ready),
                # Food only, at today's prices as this buyer sees them.
                'food_total': str(sum((Decimal(pricer.price(order.vendor, str(line[0]))) * i.quantity for i, line in ready), Decimal('0'))),
            })
            if len(out) == SHOW:
                break
        return Response({'orders': out})


class OrderAgainAddView(APIView):
    """POST: put that order's items in the cart. Tapping twice does not double them; other items stay in the cart."""
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        from billing.choice import Pricer
        from vendors.hours import closed_message
        order = orders_of(request.user).filter(id=order_id).first()
        if order is None:
            return Response({'error': 'This order cannot be repeated now.', 'reason': 'gone'}, status=404)
        now = shop_status(order.vendor)
        if not now['open']:
            return Response({'error': closed_message(now), 'reason': 'closed'}, status=400)
        pricer, added, left_out, wanted = Pricer(request.user), 0, [], {}
        for i in order.items.all():
            line = ready_line(i, order.vendor)
            if line is None:
                left_out.append(item_name(i))
                continue
            key = (i.product_id, i.variant_id, line[2])
            wanted[key] = (i, line, (wanted[key][2] if key in wanted else 0) + i.quantity)
        with transaction.atomic():
            for (product_id, variant_id, custom_key), (i, (price, lines, _), quantity) in wanted.items():
                shown = Decimal(pricer.price(order.vendor, str(price)))
                row = (Cart.objects.select_for_update().filter(buyer=request.user, product_id=product_id, variant_id=variant_id,
                                                               custom_key=custom_key).first())
                if row is None:
                    row = Cart(buyer=request.user, product_id=product_id, variant_id=variant_id, custom_key=custom_key, quantity=0)
                row.vendor, row.price, row.customisation = order.vendor, shown, lines
                row.quantity = max(row.quantity, quantity)
                row.save()
                added += 1
        if not added:
            return Response({'error': 'These items are not available now.', 'reason': 'gone', 'left_out': left_out}, status=400)
        return Response({'added': added, 'left_out': left_out, 'vendor_id': str(order.vendor_id)})


class OrderAgainLinesView(APIView):
    """GET (website, 25 Dec 2026): the same checked lines as OrderAgainAddView, for the browser's own cart.
    The server cart is not touched. Prices are today's, as this buyer sees them; payment prices them again."""
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        from billing.choice import Pricer
        from vendors.hours import closed_message
        order = orders_of(request.user).filter(id=order_id).first()
        if order is None:
            return Response({'error': 'This order cannot be repeated now.', 'reason': 'gone'}, status=404)
        now = shop_status(order.vendor)
        if not now['open']:
            return Response({'error': closed_message(now), 'reason': 'closed'}, status=400)
        pricer, lines, left_out = Pricer(request.user), {}, []
        for i in order.items.all():
            line = ready_line(i, order.vendor)
            if line is None:
                left_out.append(item_name(i))
                continue
            price, chosen, key = line
            k = (i.product_id, i.variant_id, key)
            if k in lines:
                lines[k]['quantity'] += i.quantity
                continue
            p = i.product
            lines[k] = {
                'product_id': str(p.id), 'variant_id': str(i.variant_id) if i.variant_id else None, 'quantity': i.quantity,
                'name': p.name, 'variant_name': i.variant.name if i.variant else '',
                'selection': selection_from_lines(chosen), 'labels': [f"{c['group']}: {', '.join(c['choices'])}" for c in chosen if c.get('choices')],
                'unit': str(pricer.price(order.vendor, str(price))),
                'gst_percentage': str(p.gst_percentage or 0), 'gst_pricing_mode': p.gst_pricing_mode or 'exclusive',
            }
        if not lines:
            return Response({'error': 'These items are not available now.', 'reason': 'gone', 'left_out': left_out}, status=400)
        v = order.vendor
        return Response({'shop': {'id': str(v.id), 'name': v.shop_name, 'lat': float(v.latitude) if v.latitude else None,
                                  'lng': float(v.longitude) if v.longitude else None, 'gstin': 'yes' if (v.gstin or '').strip() else ''},
                         'lines': list(lines.values()), 'left_out': left_out})
