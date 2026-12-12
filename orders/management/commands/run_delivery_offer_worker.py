import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from orders.auto_cancel import cancel_unaccepted_orders
from orders.dispatch_service import (
    expire_due_delivery_offers,
    retry_recent_unassigned_orders,
)

AUTO_CANCEL_EVERY = 30  # seconds


class Command(BaseCommand):
    help = "Continuously process expired delivery offers."

    def handle(self, *args, **options):
        self.stdout.write(
            "Delivery offer expiration worker started."
        )

        last_cancel_check = 0.0
        try:
            while True:
                close_old_connections()

                # Orders not accepted in time: cancel and refund (founder, 11 Dec 2026).
                if time.monotonic() - last_cancel_check >= AUTO_CANCEL_EVERY:
                    last_cancel_check = time.monotonic()
                    try:
                        cancelled = cancel_unaccepted_orders()
                        if cancelled:
                            self.stdout.write(f"Cancelled {cancelled} unaccepted order(s).")
                    except Exception as exc:
                        self.stderr.write(f"Error cancelling unaccepted orders: {exc}")

                try:
                    expired_count = expire_due_delivery_offers()
                    retried_count = retry_recent_unassigned_orders()

                    if expired_count:
                        self.stdout.write(
                            f"Expired {expired_count} delivery offer(s)."
                        )

                except Exception as exc:
                    self.stderr.write(
                        f"Error processing expired delivery offers: {exc}"
                    )

                finally:
                    close_old_connections()

                time.sleep(5)

        except KeyboardInterrupt:
            self.stdout.write(
                "Delivery offer expiration worker stopped."
            )
