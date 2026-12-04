"""Send one in-app notification to everybody (or to staff / citizens only).

    python manage.py notify_all "Manutenção esta noite às 22h." --url /dashboard/
    python manage.py notify_all "Novo horário de atendimento." --audience citizens
    python manage.py notify_all "Teste" --dry-run

The message is shown as written (it is not translated). Recipients are the active
people who can sign in; the notification is also pushed to their open pages.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.notifications import live
from apps.notifications.models import Notification, NotificationKind
from apps.people.models import Person, PersonType

AUDIENCES = ("all", "staff", "citizens")
BATCH = 500
MAX_MESSAGE = 1000


class Command(BaseCommand):
    help = "Send an in-app notification to every active user (or only staff / citizens)."

    def add_arguments(self, parser):
        parser.add_argument("message", help="The text everybody will read.")
        parser.add_argument(
            "--audience",
            choices=AUDIENCES,
            default="all",
            help="all (default), staff (everyone but citizens) or citizens (portal users).",
        )
        parser.add_argument(
            "--url",
            default="",
            help="A path on this site to open from the notification, e.g. /dashboard/.",
        )
        parser.add_argument("--dry-run", action="store_true", help="Count recipients only.")

    def handle(self, *args, **options):
        message = options["message"].strip()
        url = options["url"].strip()
        if not message:
            raise CommandError("The message cannot be empty.")
        if len(message) > MAX_MESSAGE:
            raise CommandError(f"The message must not exceed {MAX_MESSAGE} characters.")
        if url and (not url.startswith("/") or url.startswith("//")):
            raise CommandError("The URL must be a path on this site, starting with a single '/'.")

        recipients = self.recipients(options["audience"])
        total = recipients.count()
        if options["dry_run"]:
            self.stdout.write(f"{total} people would be notified ({options['audience']}).")
            return
        if not total:
            self.stdout.write("Nobody to notify.")
            return

        ids = list(recipients.values_list("pk", flat=True))
        with transaction.atomic():
            for start in range(0, total, BATCH):
                Notification.objects.bulk_create(
                    [
                        Notification(
                            recipient_id=person_id,
                            kind=NotificationKind.MESSAGE,
                            message=message,
                            url=url,
                        )
                        for person_id in ids[start : start + BATCH]
                    ]
                )
            live.notifications_changed(ids)  # their open pages refresh the bell
        self.stdout.write(self.style.SUCCESS(f"Notified {total} people ({options['audience']})."))

    @staticmethod
    def recipients(audience):
        """The people who can sign in, narrowed by ``audience``.

        Args:
            audience: ``all``, ``staff`` or ``citizens``.

        Returns:
            A ``Person`` queryset.
        """
        people = Person.objects.filter(
            active=True, deleted_at__isnull=True, user__isnull=False, user__is_active=True
        ).exclude(person_type=PersonType.SYSTEM)
        if audience == "citizens":
            return people.filter(person_type=PersonType.CITIZEN)
        if audience == "staff":
            return people.exclude(person_type=PersonType.CITIZEN)
        return people
