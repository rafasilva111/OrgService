from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.notifications"

    def ready(self):
        """Wire the notification signals.

        * A notification created, read or deleted tells its recipient's open pages
          (``apps.notifications.live``); ``bulk_create`` and ``update`` skip signals,
          so those callers push explicitly.
        * New / assigned requests, incidents, problems and changes create
          notifications (``apps.notifications.notify``).
        """
        from django.db.models.signals import post_delete, post_save

        from apps.notifications import live, notify
        from apps.notifications.models import Notification

        post_save.connect(
            live.on_notification, sender=Notification, dispatch_uid="live-save-Notification"
        )
        post_delete.connect(
            live.on_notification, sender=Notification, dispatch_uid="live-del-Notification"
        )
        notify.connect()
