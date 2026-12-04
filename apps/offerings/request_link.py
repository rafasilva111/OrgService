"""Associate requests with offering executions and synchronize their state."""

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.offerings.models import ExecutionStatus, OfferingExecution, TaskStatus
from apps.requests.models import Request, RequestStatus

#: The status of a running request follows the current step's task.
_TASK_TO_REQUEST = {
    TaskStatus.PENDING: RequestStatus.PENDING,
    TaskStatus.ASSIGNED: RequestStatus.PENDING,
    TaskStatus.IN_PROGRESS: RequestStatus.IN_PROGRESS,
    TaskStatus.WAITING: RequestStatus.WAITING,
    TaskStatus.FAILED: RequestStatus.FAILED,
}
#: A finished (or not started) execution decides on its own.
_EXECUTION_TO_REQUEST = {
    ExecutionStatus.PENDING: RequestStatus.NEW,
    ExecutionStatus.COMPLETED: RequestStatus.DONE,
    ExecutionStatus.FAILED: RequestStatus.FAILED,
    ExecutionStatus.CANCELLED: RequestStatus.CANCELLED,
}


def request_status(execution):
    """The request status an execution implies.

    While the execution runs or waits, it is the status of the current step's
    latest open task: Pendente (nobody working on it yet: pending, assigned, or a
    function waiting for a person), Em curso, A aguardar (paused) or Falhou.
    Without an open task (between steps) it falls back to the execution's status.
    """
    if execution.status in _EXECUTION_TO_REQUEST:
        return _EXECUTION_TO_REQUEST[execution.status]
    if execution.status not in (ExecutionStatus.RUNNING, ExecutionStatus.WAITING):
        raise ValidationError(_("Unknown execution status."))
    task_status = (
        execution.tasks.filter(
            step_id=execution.current_step_id, status__in=tuple(_TASK_TO_REQUEST)
        )
        .order_by("-pk")
        .values_list("status", flat=True)
        .first()
    )
    if task_status is not None:
        return _TASK_TO_REQUEST[task_status]
    return (
        RequestStatus.IN_PROGRESS
        if execution.status == ExecutionStatus.RUNNING
        else RequestStatus.WAITING
    )


def sync_request_status(execution):
    """Give the request the status its execution implies, and tell the people involved.

    The update bypasses model signals, so the notification is raised here, once,
    when the status really changes (``apps.notifications.notify.status_changed``).
    """
    if not execution.subject_type_id or not execution.subject_id:
        return
    request_type = ContentType.objects.get_for_model(Request)
    if execution.subject_type_id != request_type.pk:
        return
    status = request_status(execution)
    requests = Request.objects.filter(pk=execution.subject_id)
    previous = requests.values_list("status", flat=True).first()
    if previous is None or previous == status:
        return
    requests.update(status=status)
    from apps.notifications import notify

    notify.status_changed(execution.subject_id, execution.pk, previous, status)


@transaction.atomic
def attach_missing_requests():
    """Create requests for unassociated executions without changing other subjects."""
    for execution in (
        OfferingExecution.objects.select_for_update(of=("self",))
        .filter(subject_type__isnull=True, subject_id__isnull=True)
        .select_related("offering", "created_by")
        .order_by("pk")
    ):
        request = Request.objects.create(
            service_id=execution.offering.service_id,
            offering=execution.offering,
            title=f"{execution.offering.name} — #{execution.pk}",
            requester=execution.created_by,
            created_by=execution.created_by,
            priority=execution.offering.default_priority,
            status=request_status(execution),
        )
        Request.objects.filter(pk=request.pk).update(
            created_at=execution.started_at or execution.created_at
        )
        execution.subject = request
        execution.save(update_fields=["subject_type", "subject_id", "updated_at"])
