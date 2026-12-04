from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("requests", "0010_appointment_subject"),
    ]

    operations = [
        migrations.AddField(
            model_name="appointment",
            name="cancellation_text",
            field=models.TextField(blank=True, default="", verbose_name="cancellation text"),
        ),
    ]
