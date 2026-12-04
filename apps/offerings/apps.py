from django.apps import AppConfig


class OfferingsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.offerings"

    def ready(self):
        """Live refresh: any save or delete of an execution, a task or a task's
        history line notifies the browsers watching it (``apps.offerings.live``)."""
        from django.db.models.signals import post_delete, post_save

        from apps.offerings import live
        from apps.offerings.models import OfferingExecution, OfferingTask, TaskActivity

        for model, handler in (
            (OfferingExecution, live.on_execution),
            (OfferingTask, live.on_task),
            (TaskActivity, live.on_activity),
        ):
            post_save.connect(handler, sender=model, dispatch_uid=f"live-save-{model.__name__}")
            post_delete.connect(handler, sender=model, dispatch_uid=f"live-del-{model.__name__}")
