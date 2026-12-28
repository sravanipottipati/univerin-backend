import time

from django.conf import settings
from django.core.management import call_command

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from orders.auto_cancel import cancel_unaccepted_orders
from orders.dispatch_service import (
    expire_due_delivery_offers,
    retry_recent_unassigned_orders,
)

AUTO_CANCEL_EVERY = 30  # seconds
REFUNDS_EVERY = 60  # seconds
SILENT_EVERY = 300  # seconds
NUDGE_EVERY = 300  # seconds


class Command(BaseCommand):
    help = "Continuously process expired delivery offers."

    def handle(self, *args, **options):
        self.stdout.write(
            "Delivery offer expiration worker started."
        )

        last_cancel_check = 0.0
        last_refund_run = 0.0
        last_silent_check = 0.0
        last_nudge = 0.0
        try:
            while True:
                close_old_connections()

                # Orders not accepted in time: cancel and refund (founder, 11 Dec 2026).
                if time.monotonic() - last_cancel_check >= AUTO_CANCEL_EVERY:
                    last_cancel_check = time.monotonic()
                    try:
                        cancelled = cancel_unaccepted_orders()
                        from orders.schedule import cancel_missed, remind_kitchens
                        cancelled += cancel_missed()
                        remind_kitchens()
                        if cancelled:
                            self.stdout.write(f"Cancelled {cancelled} unaccepted order(s).")
                    except Exception as exc:
                        self.stderr.write(f"Error cancelling unaccepted orders: {exc}")

                # Send reserved refunds to Razorpay (founder, 11 Dec 2026: automatic).
                # Only when RAZORPAY_AUTO_REFUNDS_ENABLED=True on this service.
                if (getattr(settings, 'RAZORPAY_AUTO_REFUNDS_ENABLED', False)
                        and time.monotonic() - last_refund_run >= REFUNDS_EVERY):
                    last_refund_run = time.monotonic()
                    try:
                        call_command('process_order_refunds', '--execute', stdout=self.stdout, stderr=self.stderr)
                    except Exception as exc:
                        self.stderr.write(f"Error processing refunds: {exc}")
                    finally:
                        close_old_connections()

                # Coupon "ends soon" reminders and partner demand alerts (12 Dec 2026).
                if time.monotonic() - last_nudge >= NUDGE_EVERY:
                    last_nudge = time.monotonic()
                    try:
                        from orders.nudges import coupon_reminders, demand_alerts
                        coupon_reminders()
                        demand_alerts()
                    except Exception as exc:
                        self.stderr.write(f"Error sending reminders: {exc}")

                    # Buyer rewards: missed orders, full refunds, expired rewards.
                    try:
                        from offers.rewards import sweep
                        sweep()
                    except Exception as exc:
                        self.stderr.write(f"Error checking buyer rewards: {exc}")

                    # Daily bonus of delivery partners, after midnight (before the settlements are made).
                    try:
                        from billing.session_bonus import run_daily as close_bonus_day
                        rewards = close_bonus_day()
                        from billing.management.commands.tell_sellers_new_billing import send_once as tell_sellers
                        tell_sellers()                                   # new billing message, once per seller, daytime
                        from billing.monthly import run_daily as close_month_rewards
                        rewards = list(rewards or []) + close_month_rewards()   # monthly status, champion, festival
                        if rewards:
                            self.stdout.write(f"Daily bonus: {len(rewards)} reward(s) made.")
                    except Exception as exc:
                        self.stderr.write(f"Error making daily bonus: {exc}")

                    # Partners holding cash-on-delivery money: one reminder a day (switch PARTNER_CASH_REMINDERS_ENABLED).
                    try:
                        from adminpanel.partner_cash import run_daily_reminders
                        sent = run_daily_reminders()
                        if sent:
                            self.stdout.write(f"Cash reminders sent to {sent} partner(s).")
                    except Exception as exc:
                        self.stderr.write(f"Error sending cash reminders: {exc}")

                    # Yesterday's settlement drafts, once a day after 6 AM (T+1).
                    try:
                        from adminpanel.settlements import run_daily
                        for made in run_daily():
                            self.stdout.write(f"Automatic settlement created: {made.kind} {made.period_from}")
                    except Exception as exc:
                        self.stderr.write(f"Error creating automatic settlements: {exc}")

                # Partners whose app went silent for 30 min are set offline (addendum B).
                if time.monotonic() - last_silent_check >= SILENT_EVERY:
                    last_silent_check = time.monotonic()
                    try:
                        from delivery_partner.availability import close_silent_sessions
                        close_silent_sessions()
                    except Exception as exc:
                        self.stderr.write(f"Error closing silent sessions: {exc}")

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
