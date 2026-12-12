"""Restaurant insights for the seller app (12 Dec 2026). Read-only."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone

DAYS = (7, 30, 90)
REAL = Q(payment_mode='cod') | Q(payment_status='paid')
WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')


def _money(v):
    return str((v or Decimal('0')).quantize(Decimal('0.01')))


def _totals(vendor, start, end):
    from orders.models import Order
    qs = Order.objects.filter(REAL, vendor=vendor, created_at__gte=start, created_at__lt=end)
    done = qs.filter(status='delivered')
    agg = done.aggregate(n=Count('id'), sales=Sum('subtotal'))
    return qs, done, agg['n'] or 0, agg['sales'] or Decimal('0')


def _change(now, before):
    if not before:
        return None
    return round((float(now) - float(before)) * 100 / float(before))


def insights(vendor, days=30, now=None):
    from offers.models import CouponRedemption
    from orders.models import OrderItem, Review

    days = days if days in DAYS else 30
    now = now or timezone.now()
    start = now - timedelta(days=days)
    qs, done, n, sales = _totals(vendor, start, now)
    _, _, prev_n, prev_sales = _totals(vendor, start - timedelta(days=days), start)
    missed = qs.filter(status__in=('rejected', 'cancelled')).count()

    # Best sellers by quantity, with money earned.
    items = (OrderItem.objects.filter(order__in=done)
             .values('product_id', 'product__name')
             .annotate(qty=Sum('quantity'), orders=Count('order', distinct=True)))
    money = defaultdict(Decimal)
    for it in OrderItem.objects.filter(order__in=done).values('product_id', 'price', 'quantity'):
        money[it['product_id']] += (it['price'] or 0) * it['quantity']
    best = sorted(({'name': i['product__name'], 'qty': i['qty'], 'orders': i['orders'],
                    'sales': _money(money[i['product_id']])} for i in items),
                  key=lambda r: (-r['qty'], r['name']))[:10]

    # Busy hours and days, in shop time.
    hours, weekdays = [0] * 24, [0] * 7
    for created in done.values_list('created_at', flat=True):
        t = timezone.localtime(created)
        hours[t.hour] += 1
        weekdays[t.weekday()] += 1
    busiest_hour = max(range(24), key=lambda h: hours[h]) if n else None

    # Customers.
    per_buyer = Counter(done.values_list('buyer_id', flat=True))
    returning = sum(1 for c in per_buyer.values() if c >= 2)
    earlier = set(done.model.objects.filter(vendor=vendor, status='delivered', created_at__lt=start)
                  .filter(buyer_id__in=list(per_buyer)).values_list('buyer_id', flat=True))
    new = sum(1 for b in per_buyer if b not in earlier)

    # Coupons.
    reds = (CouponRedemption.objects.filter(vendor=vendor, redeemed_at__gte=start, reversed_at__isnull=True)
            .values('coupon__name', 'coupon__code', 'channel')
            .annotate(uses=Count('id'), bills=Sum('bill_amount'), discount=Sum('discount_amount'),
                      own=Sum('restaurant_funded')))
    coupons = defaultdict(lambda: {'uses': 0, 'online': 0, 'dine_in': 0, 'bills': Decimal('0'),
                                   'discount': Decimal('0'), 'own': Decimal('0')})
    for r in reds:
        c = coupons[(r['coupon__name'], r['coupon__code'])]
        c['uses'] += r['uses']
        c['online' if r['channel'] == 'online' else 'dine_in'] += r['uses']
        c['bills'] += r['bills'] or 0
        c['discount'] += r['discount'] or 0
        c['own'] += r['own'] or 0
    coupon_rows = sorted(({'name': k[0], 'code': k[1], 'uses': v['uses'], 'online': v['online'],
                           'dine_in': v['dine_in'], 'bills': _money(v['bills']), 'discount': _money(v['discount']),
                           'you_paid': _money(v['own'])} for k, v in coupons.items()),
                         key=lambda r: -r['uses'])

    # Ratings.
    revs = Review.objects.filter(vendor=vendor, created_at__gte=start)
    ragg = revs.aggregate(avg=Avg('rating'), n=Count('id'))
    tags = Counter(t for tl in revs.values_list('tags', flat=True) for t in (tl or []))
    low = [{'stars': r.rating, 'comment': r.comment or '', 'at': r.created_at.isoformat()}
           for r in revs.filter(rating__lte=2).order_by('-created_at')[:5]]

    return {
        'days': days,
        'orders': n, 'orders_change': _change(n, prev_n),
        'sales': _money(sales), 'sales_change': _change(sales, prev_sales),
        'average_order': _money(sales / n if n else 0),
        'missed': missed,
        'best_sellers': best,
        'hours': hours, 'busiest_hour': busiest_hour,
        'weekdays': [{'day': WEEKDAYS[i], 'orders': weekdays[i]} for i in range(7)],
        'customers': {'total': len(per_buyer), 'new': new, 'returning': returning},
        'coupons': coupon_rows,
        'rating': {'average': round(ragg['avg'], 1) if ragg['avg'] else None, 'count': ragg['n'],
                   'liked': [{'tag': t, 'count': c} for t, c in tags.most_common(5)], 'low': low},
    }
