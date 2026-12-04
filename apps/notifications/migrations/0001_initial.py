"""The ``Notification`` model, moved here from ``offerings``.

Creates the new table and copies the rows of ``offerings_notification`` (when it
exists) into it, so upgrading an existing database keeps its notifications;
``offerings.0025_delete_notification`` then drops the old table.
"""

import django.db.models.deletion
from django.db import migrations, models

OLD_TABLE = "offerings_notification"
NEW_TABLE = "notifications_notification"
COLUMNS = (
    "id, created_at, updated_at, kind, subject, title, message, status, url, read_at, "
    "recipient_id, task_id"
)


def copy_existing_notifications(apps, schema_editor):
    """Copy the rows of the old table into the new one, keeping their ids."""
    connection = schema_editor.connection
    if OLD_TABLE not in connection.introspection.table_names():
        return
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {NEW_TABLE} ({COLUMNS}) SELECT {COLUMNS} FROM {OLD_TABLE}"  # noqa: S608
        )
        if connection.vendor == "postgresql":
            # The ids were copied, so the new sequence has to continue after them.
            cursor.execute(
                f"SELECT setval(pg_get_serial_sequence('{NEW_TABLE}', 'id'), "  # noqa: S608
                f"COALESCE((SELECT MAX(id) FROM {NEW_TABLE}), 1), "
                f"(SELECT COUNT(*) > 0 FROM {NEW_TABLE}))"
            )


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("offerings", "0024_notification_status"),
        ("people", "0004_person_home_organization"),
    ]

    operations = [
        migrations.CreateModel(
            name="Notification",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("MESSAGE", "Message"),
                            ("NEW", "New item in your service"),
                            ("ASSIGNED", "Assigned to you"),
                            ("RECEIVED", "Received"),
                            ("STATUS", "Status changed"),
                        ],
                        default="MESSAGE",
                        max_length=16,
                        verbose_name="kind",
                    ),
                ),
                (
                    "subject",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("REQUEST", "Request"),
                            ("INCIDENT", "Incident"),
                            ("PROBLEM", "Problem"),
                            ("CHANGE", "Change"),
                        ],
                        default="",
                        max_length=16,
                        verbose_name="subject",
                    ),
                ),
                (
                    "title",
                    models.CharField(blank=True, default="", max_length=255, verbose_name="title"),
                ),
                ("message", models.TextField(blank=True, default="", verbose_name="message")),
                (
                    "status",
                    models.CharField(blank=True, default="", max_length=16, verbose_name="status"),
                ),
                (
                    "url",
                    models.CharField(blank=True, default="", max_length=500, verbose_name="link"),
                ),
                ("read_at", models.DateTimeField(blank=True, null=True, verbose_name="read at")),
                (
                    "recipient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notifications",
                        to="people.person",
                    ),
                ),
                (
                    "task",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notifications",
                        to="offerings.offeringtask",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at", "-pk"],
                "indexes": [
                    models.Index(
                        fields=["recipient", "read_at"], name="notificatio_recipie_564b1f_idx"
                    )
                ],
            },
        ),
        migrations.RunPython(copy_existing_notifications, migrations.RunPython.noop),
    ]
