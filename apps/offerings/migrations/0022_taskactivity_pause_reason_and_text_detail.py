from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("offerings", "0021_remove_taskactivity_scheduled_for"),
    ]

    operations = [
        migrations.AlterField(
            model_name="taskactivity",
            name="detail",
            field=models.TextField(blank=True, verbose_name="detail"),
        ),
        migrations.AddField(
            model_name="taskactivity",
            name="pause_reason",
            field=models.CharField(
                blank=True,
                choices=[
                    ("VENDOR", "Waiting for vendor"),
                    ("REQUESTER", "Waiting for requester"),
                    ("APPROVAL", "Waiting for approval"),
                    ("SCHEDULED", "Waiting for a scheduled date"),
                    ("COMMENT", "Mentioned in the comments"),
                ],
                max_length=16,
                verbose_name="pause reason",
            ),
        ),
    ]
