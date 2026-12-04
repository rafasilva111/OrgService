"""Appointment: generic ``subject`` (request, incident, problem, change) instead of
the ``request`` FK; ``kind`` (scheduling step or task pause); ``ends_at`` optional."""

import django.db.models.deletion
from django.db import migrations, models


def copy_request_to_subject(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Appointment = apps.get_model("requests", "Appointment")
    if not Appointment.objects.exists():
        return
    request_type, _ = ContentType.objects.get_or_create(app_label="requests", model="request")
    Appointment.objects.update(subject_type=request_type, subject_id=models.F("request_id"))


def copy_subject_to_request(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Appointment = apps.get_model("requests", "Appointment")
    request_type = ContentType.objects.filter(app_label="requests", model="request").first()
    others = Appointment.objects.exclude(subject_type=request_type)
    others.delete()  # not on a request: cannot go back to the request FK
    Appointment.objects.update(request_id=models.F("subject_id"))


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("requests", "0009_appointments"),
    ]

    operations = [
        migrations.AddField(
            model_name="appointment",
            name="subject_type",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="contenttypes.contenttype",
            ),
        ),
        migrations.AddField(
            model_name="appointment",
            name="subject_id",
            field=models.PositiveBigIntegerField(null=True),
        ),
        migrations.AddField(
            model_name="appointment",
            name="kind",
            field=models.CharField(
                choices=[("STEP", "Scheduling step"), ("PAUSE", "Task paused until this date")],
                default="STEP",
                max_length=8,
                verbose_name="kind",
            ),
        ),
        migrations.AlterField(
            model_name="appointment",
            name="request",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="appointments",
                to="requests.request",
            ),
        ),
        migrations.RunPython(copy_request_to_subject, copy_subject_to_request),
        migrations.RemoveField(model_name="appointment", name="request"),
        migrations.AlterField(
            model_name="appointment",
            name="subject_type",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE, to="contenttypes.contenttype"
            ),
        ),
        migrations.AlterField(
            model_name="appointment",
            name="subject_id",
            field=models.PositiveBigIntegerField(),
        ),
        migrations.RemoveConstraint(model_name="appointment", name="appointment_ends_after_start"),
        migrations.AlterField(
            model_name="appointment",
            name="ends_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="ends at"),
        ),
        migrations.AddConstraint(
            model_name="appointment",
            constraint=models.CheckConstraint(
                condition=models.Q(("ends_at__isnull", True))
                | models.Q(("ends_at__gt", models.F("starts_at"))),
                name="appointment_ends_after_start",
            ),
        ),
        migrations.AddIndex(
            model_name="appointment",
            index=models.Index(
                fields=["subject_type", "subject_id", "starts_at"],
                name="requests_ap_subject_e4b6f1_idx",
            ),
        ),
    ]
