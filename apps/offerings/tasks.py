"""Celery tasks: recurring offerings and offering step functions."""

import logging

from celery import shared_task
from django.core.exceptions import ValidationError
from django.db import OperationalError as DatabaseOperationalError
from django.utils import timezone

from apps.offerings.models import OfferingStatus, ServiceOffering
from apps.offerings.scheduling import cancel_orphan_planned, process_offering

logger = logging.getLogger(__name__)


@shared_task
def process_recurring_offerings():
    today = timezone.localdate()
    offerings = ServiceOffering.objects.filter(
        status=OfferingStatus.ACTIVE, on_schedule=True
    ).values_list("pk", flat=True)
    for offering_id in offerings.iterator():
        try:
            process_offering(offering_id, today)
        except ValidationError:
            logger.exception("Could not start recurring offering %s", offering_id)
    cancel_orphan_planned()


@shared_task(
    bind=True,
    # A dropped database connection is worth a few retries; anything else is
    # recorded by run_function_task as the function's failure.
    autoretry_for=(DatabaseOperationalError,),
    retry_backoff=True,
    max_retries=3,
)
def run_step_function(self, task_id):
    """Run the function of a FUNCTION step's task.

    Queued after the task's transaction commits. Safe to run twice (``acks_late``
    re-delivers after a worker crash): a task that is no longer running is left
    alone.
    """
    from apps.offerings.execution import run_function_task

    logger.info("Running step function for task %s", task_id)
    run_function_task(task_id)
