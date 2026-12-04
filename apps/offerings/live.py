"""Live updates: tell the browsers watching an execution that it changed.

Every save/delete of an execution, of one of its tasks or of a task's history
line schedules an «execution.changed» event for after the transaction commits
(so the browser never re-reads a state that was rolled back). The event goes
through the Channels layer (Redis) to :class:`apps.offerings.consumers.
ExecutionConsumer`, which forwards it to the page; the page then re-renders its
steps panel. Works the same from web processes and Celery workers.

Sending is best effort: if the channel layer is down the change is still saved,
only the live refresh is lost (the page shows it on the next reload).
"""

from __future__ import annotations

import logging

from asgiref.sync import async_to_sync
from django.db import transaction

logger = logging.getLogger(__name__)

EVENT = "execution.changed"


def group_name(execution_id: int) -> str:
    """Build the Channels group name for an execution.

    Args:
        execution_id: Primary key of the ``OfferingExecution``.

    Returns:
        The group name, e.g. ``"execution-42"``.
    """
    return f"execution-{execution_id}"


def execution_changed(execution_id: int | None) -> None:
    """Notify the watchers of an execution once the transaction commits.

    Args:
        execution_id: Primary key of the changed execution. ``None`` or ``0`` is
            ignored.
    """
    if execution_id:
        transaction.on_commit(lambda: _send(execution_id))


def _send(execution_id: int) -> None:
    """Send the ``execution.changed`` event through the channel layer.

    Best effort: if no channel layer is configured or Redis is down, the error is
    logged and swallowed so the request or task is never broken.

    Args:
        execution_id: Primary key of the changed execution.
    """
    from channels.layers import get_channel_layer

    layer = get_channel_layer()
    if layer is None:
        return
    try:
        async_to_sync(layer.group_send)(group_name(execution_id), {"type": EVENT})
    except Exception as exc:  # Redis down, etc.: never break the request/task
        logger.warning("Live update for execution %s not sent: %s", execution_id, exc)


# -- model signals (connected in apps.offerings.apps) ------------------------------


def on_execution(sender, instance, **kwargs):
    """Signal handler: an execution was saved or deleted.

    Args:
        sender: The model class that sent the signal.
        instance: The ``OfferingExecution``.
        **kwargs: Remaining signal arguments (unused).
    """
    execution_changed(instance.pk)


def on_task(sender, instance, **kwargs):
    """Signal handler: a task was saved or deleted.

    Args:
        sender: The model class that sent the signal.
        instance: The ``OfferingTask``.
        **kwargs: Remaining signal arguments (unused).
    """
    execution_changed(instance.execution_id)


def on_activity(sender, instance, **kwargs):
    # Saves only: a history line is deleted with its task, whose own signal
    # already notifies (and the task may be half-deleted by then).
    """Signal handler: a task history line was saved.

    Deletes are ignored: a history line is deleted together with its task, whose
    own signal already notifies (and the task may be half-deleted by then).

    Args:
        sender: The model class that sent the signal.
        instance: The ``TaskActivity``.
        **kwargs: Remaining signal arguments; ``created`` marks a save.
    """
    if kwargs.get("signal") is not None and "created" not in kwargs:
        return
    from apps.offerings.models import OfferingTask

    execution_changed(
        OfferingTask.objects.filter(pk=instance.task_id)
        .values_list("execution_id", flat=True)
        .first()
    )
