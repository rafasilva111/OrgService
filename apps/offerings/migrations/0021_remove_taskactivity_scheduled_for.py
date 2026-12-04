from django.db import migrations


class Migration(migrations.Migration):
    """The date of a pause «Waiting for a scheduled date» is a requests.Appointment
    (kind PAUSE) now, shared with incidents, problems and changes."""

    dependencies = [
        ("offerings", "0020_pause_scheduled_for"),
        ("requests", "0010_appointment_subject"),
    ]

    operations = [
        migrations.RemoveField(model_name="taskactivity", name="scheduled_for"),
    ]
