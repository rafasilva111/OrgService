"""``Notification`` now lives in the ``notifications`` app.

Depends on ``notifications.0001_initial``, which copies the existing rows into the
new table first; this only drops the old, now empty-handed one.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("offerings", "0024_notification_status"),
        ("notifications", "0001_initial"),
    ]

    operations = [
        migrations.DeleteModel(name="Notification"),
    ]
