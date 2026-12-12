from django.core.management.base import BaseCommand

from orders.auto_cancel import cancel_unaccepted_orders


class Command(BaseCommand):
    help = 'Cancel and refund orders the restaurant has not accepted in time.'

    def handle(self, *args, **opts):
        self.stdout.write(f'{cancel_unaccepted_orders()} order(s) cancelled')
