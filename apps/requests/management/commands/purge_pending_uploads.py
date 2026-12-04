"""Delete files kept from failed request submissions that nobody claimed."""

from django.core.management.base import BaseCommand

from apps.requests.pending_uploads import MAX_AGE, purge_stale


class Command(BaseCommand):
    help = "Delete pending request uploads older than 24 hours."

    def handle(self, *args, **options):
        removed = purge_stale(MAX_AGE)
        self.stdout.write(f"Removed {removed} pending upload(s).")
