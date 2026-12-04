from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("offerings", "0022_taskactivity_pause_reason_and_text_detail"),
    ]

    operations = [
        migrations.AlterField(
            model_name="offeringtask",
            name="status",
            field=models.CharField(
                choices=[
                    ("PENDING", "Pending"),
                    ("ASSIGNED", "Assigned"),
                    ("IN_PROGRESS", "In Progress"),
                    ("PAUSED", "Paused"),
                    ("DONE", "Done"),
                    ("BLOCKED", "Failed"),
                    ("CANCELLED", "Cancelled"),
                ],
                default="PENDING",
                max_length=16,
                verbose_name="status",
            ),
        ),
    ]
