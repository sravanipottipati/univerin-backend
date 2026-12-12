from django.core.management.base import BaseCommand

from adminpanel.alerts import scan


class Command(BaseCommand):
    help = 'Open and close admin alerts (run every few minutes from a Railway cron job).'

    def handle(self, *args, **opts):
        self.stdout.write(f'{scan()} problems found')
