from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("offerings", "0019_notification_kinds"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskactivity",
            name="scheduled_for",
            field=models.DateTimeField(blank=True, null=True, verbose_name="scheduled date"),
        ),
    ]
