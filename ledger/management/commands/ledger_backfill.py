"""Post delivered orders to the ledger (safe to run again: each order is posted once).

    python manage.py ledger_backfill --since 2026-12-30
"""
from datetime import date

from django.core.management.base import BaseCommand

from ledger.engine import post_order


class Command(BaseCommand):
    help = 'Post delivered orders (with a saved price breakdown) to the ledger.'

    def add_arguments(self, parser):
        parser.add_argument('--since', default='2026-12-30')

    def handle(self, *args, **opts):
        from orders.models import Order
        since = date.fromisoformat(opts['since'])
        n = 0
        qs = (Order.objects.filter(status='delivered', delivered_at__date__gte=since, pricing_breakdown__isnull=False)
              .select_related('vendor', 'buyer', 'pricing_breakdown', 'partner_earning'))
        for o in qs.iterator():
            if post_order(o):
                n += 1
        self.stdout.write(f'{n} orders are in the ledger.')
