"""Delivery partner ratings from buyers (12 Dec 2026)."""
from collections import Counter
from datetime import timedelta

from django.db.models import Avg, Count
from django.utils import timezone


def summary(user_id, days=90):
    from orders.models import Review
    qs = Review.objects.filter(delivery_partner_id=user_id, dp_rating__isnull=False)
    if days:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    agg = qs.aggregate(avg=Avg('dp_rating'), n=Count('id'))
    tags = Counter(t for tl in qs.values_list('dp_tags', flat=True) for t in (tl or []))
    low = [{'stars': r.dp_rating, 'tags': r.dp_tags, 'comment': r.comment or '', 'order': r.order.order_number,
            'at': r.created_at.isoformat()}
           for r in qs.filter(dp_rating__lte=2).select_related('order').order_by('-created_at')[:10]]
    return {'average': round(agg['avg'], 1) if agg['avg'] else None, 'count': agg['n'], 'days': days,
            'top_tags': [{'tag': t, 'count': c} for t, c in tags.most_common(6)], 'low': low}


def averages(user_ids, days=90):
    """{user_id: (average, count)} for a page of partners."""
    from orders.models import Review
    rows = (Review.objects.filter(delivery_partner_id__in=user_ids, dp_rating__isnull=False,
                                  created_at__gte=timezone.now() - timedelta(days=days))
            .values('delivery_partner_id').annotate(avg=Avg('dp_rating'), n=Count('id')))
    return {r['delivery_partner_id']: (round(r['avg'], 1), r['n']) for r in rows}
