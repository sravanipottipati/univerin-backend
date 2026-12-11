"""One-time creation of the founder's Super Admin invitation.

    python manage.py bootstrap_super_admin --email founder@example.com --name "Founder Name"

Prints a single-use link (valid 48 hours). Opening it lets the founder choose a
password and link an authenticator app. Once a Super Admin has finished that,
this command refuses to run again: further admins are invited from the website.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from adminpanel.models import AdminAccount, AdminInvitation, AdminRole, AuditLog
from adminpanel.security import hash_token, new_token
from adminpanel.views import portal_url


class Command(BaseCommand):
    help = 'Create the one-time invitation for the first Super Admin.'

    def add_arguments(self, parser):
        parser.add_argument('--email', required=True)
        parser.add_argument('--name', required=True)

    def handle(self, *args, **opts):
        email = opts['email'].strip().lower()
        if '@' not in email:
            raise CommandError('Give a valid email address.')
        role = AdminRole.objects.filter(key=AdminRole.SUPER_ADMIN).first()
        if role is None:
            raise CommandError('Roles are missing. Run migrations first.')
        if AdminAccount.objects.filter(role=role, totp_confirmed=True).exists():
            raise CommandError('A Super Admin already exists. Invite other admins from the admin website.')
        token = new_token()
        with transaction.atomic():
            AdminInvitation.objects.filter(role=role, accepted_at__isnull=True,
                                           revoked_at__isnull=True).update(revoked_at=timezone.now())
            inv = AdminInvitation.objects.create(
                email=email, full_name=opts['name'].strip(), role=role, scope_all=True,
                token_hash=hash_token(token), expires_at=timezone.now() + timedelta(days=2))
            AuditLog.objects.create(action='super_admin_bootstrap', entity='invitation', entity_id=str(inv.id),
                                    after={'email': email}, reason='server command')
        self.stdout.write(self.style.SUCCESS('Super Admin invitation created. Open this link within 48 hours:'))
        self.stdout.write(f'{portal_url()}/accept?token={token}')
        self.stdout.write('Do not share this link. It works once.')
