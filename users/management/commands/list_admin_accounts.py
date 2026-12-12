"""Phase 9 security check: list app accounts marked user_type 'admin'.

Before 12 Dec 2026 anyone could sign up with user_type 'admin'. Those accounts no
longer get admin rights (only is_staff / is_admin do), but review them:

    python manage.py list_admin_accounts            # list only
    python manage.py list_admin_accounts --demote   # set unflagged ones to buyer
"""
from django.core.management.base import BaseCommand

from users.models import User


class Command(BaseCommand):
    help = "List accounts with user_type 'admin' and whether they are real staff."

    def add_arguments(self, parser):
        parser.add_argument('--demote', action='store_true', help="Make admin-type accounts without staff/admin flags buyers.")

    def handle(self, *args, **opts):
        rows = User.objects.filter(user_type='admin').order_by('created_at')
        demoted = 0
        for u in rows:
            real = u.is_staff or u.is_admin
            self.stdout.write(f"{u.phone_number or '-':>12}  {u.full_name[:30]:30}  created {getattr(u, 'created_at', '')}  "
                              f"{'REAL STAFF' if real else 'NOT STAFF  <-- check this'}")
            if opts['demote'] and not real:
                User.objects.filter(pk=u.pk).update(user_type='buyer')
                demoted += 1
        self.stdout.write(f"{rows.count()} admin-type account(s); {demoted} changed to buyer.")
