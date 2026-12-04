"""Scheduled offering execution and manager notifications."""

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.notifications.models import Notification
from apps.offerings.models import (
    ExecutionStatus,
    OfferingExecution,
    OfferingStatus,
    ScheduledOccurrence,
    ServiceOffering,
    StepType,
)
from apps.people.models import get_system_person
from apps.requests.models import Request, RequestStatus
from apps.services.models import SERVICE_MANAGER_ROLE, Service, ServiceActor


def notify_managers(execution, task, message):
    managers = (
        ServiceActor.objects.filter(
            service=execution.offering.service,
            active=True,
            role__code=SERVICE_MANAGER_ROLE,
            role__active=True,
            role__deleted_at__isnull=True,
            person__active=True,
            person__deleted_at__isnull=True,
        )
        .values_list("person_id", flat=True)
        .distinct()
    )
    recipients = list(managers)
    if not recipients:
        raise ValidationError(_("The service has no active service manager to notify."))
    url = reverse("offerings:execution_detail", args=[execution.pk])
    Notification.objects.bulk_create(
        [
            Notification(recipient_id=person_id, task=task, message=message, url=url)
            for person_id in recipients
        ]
    )


def _plan_request(offering, occurrence):
    """The request of a coming occurrence: created ahead (status SCHEDULED, by
    Sistema), started on its date by :func:`process_offering`."""
    system = get_system_person()
    request = Request.objects.create(
        service=offering.service,
        offering=offering,
        title=offering.name,
        requester=system,
        created_by=system,
        priority=offering.default_priority,
        status=RequestStatus.SCHEDULED,
    )
    occurrence.request = request
    occurrence.save(update_fields=["request", "updated_at"])
    return request


def cancel_planned(occurrence):
    """Drop a coming occurrence that won't run (the schedule changed or the
    offering stopped recurring): its SCHEDULED request is cancelled."""
    request = occurrence.request
    if request is not None and request.status == RequestStatus.SCHEDULED:
        request.status = RequestStatus.CANCELLED
        request.save(update_fields=["status", "updated_at"])
    occurrence.delete()


def cancel_orphan_planned():
    """Cancel the not-yet-started occurrences of offerings that no longer have
    an active recurring version (deactivated, or a version without schedule)."""
    for occurrence in (
        ScheduledOccurrence.objects.filter(execution__isnull=True)
        .exclude(request__status=RequestStatus.CANCELLED)
        .select_related("offering", "request")
    ):
        if (
            not ServiceOffering.objects.filter(
                service_id=occurrence.offering.service_id,
                name=occurrence.offering.name,
                status=OfferingStatus.ACTIVE,
                on_schedule=True,
            )
            .exclude(recurrence_frequency="")
            .exists()
        ):
            cancel_planned(occurrence)


@transaction.atomic
def process_offering(offering_id, today):
    """One day of a recurring offering (run daily by Celery Beat).

    1. Plan: the next date's request is created ``recurrence_lead_days`` ahead
       (status SCHEDULED; 0 = on the day). At most one occurrence waits.
    2. Start: on (or after) its date, once no earlier run is active, the
       occurrence's run starts on its request (taking the active version).

    Returns the started execution, or ``None``.
    """
    from apps.offerings.execution import _enter

    offering = ServiceOffering.objects.get(pk=offering_id)
    Service.objects.select_for_update().get(pk=offering.service_id)
    offering.refresh_from_db()
    if offering.status != OfferingStatus.ACTIVE or not offering.is_recurring:
        return None
    logical = ScheduledOccurrence.objects.filter(
        offering__service_id=offering.service_id, offering__name=offering.name
    )
    # Waiting to start. A planned request cancelled by hand skips its date (the
    # occurrence stays, so the date isn't planned again).
    pending = (
        logical.filter(execution__isnull=True)
        .exclude(request__status=RequestStatus.CANCELLED)
        .order_by("scheduled_date", "pk")
        .first()
    )
    upcoming = offering.next_occurrences(count=1, after=today)
    next_date = upcoming[0] if upcoming else None
    if pending and pending.scheduled_date > today and pending.scheduled_date != next_date:
        cancel_planned(pending)  # no longer a date of the schedule
        pending = None
    if pending is not None:
        if next_date == today and pending.covered_through < today:
            pending.covered_through = today  # still waiting: today's date is covered by it
            pending.save(update_fields=["covered_through", "updated_at"])
    elif (
        next_date is not None
        and (next_date - today).days <= offering.recurrence_lead_days
        and not logical.filter(covered_through__gte=next_date).exists()
    ):
        pending = ScheduledOccurrence.objects.create(
            offering=offering, scheduled_date=next_date, covered_through=next_date
        )
        _plan_request(offering, pending)
    if pending is None or pending.scheduled_date > today:
        return None
    if logical.filter(
        execution__status__in=(
            ExecutionStatus.PENDING,
            ExecutionStatus.RUNNING,
            ExecutionStatus.WAITING,
            ExecutionStatus.FAILED,
        )
    ).exists():
        return None
    starts = list(offering.steps.filter(step_type=StepType.START)[:2])
    if len(starts) != 1:
        raise ValidationError(_("This offering must have exactly one start step."))
    system = get_system_person()
    request = pending.request or _plan_request(offering, pending)  # planned before 0027
    # It runs the active version, even if planned on an older one.
    request.offering = offering
    request.status = RequestStatus.NEW
    request.save(update_fields=["offering", "status", "updated_at"])
    execution = OfferingExecution.objects.create(
        offering=offering,
        subject_type=ContentType.objects.get_for_model(Request),
        subject_id=request.pk,
        created_by=system,
        status=ExecutionStatus.RUNNING,
        started_at=timezone.now(),
    )
    pending.execution = execution
    pending.save(update_fields=["execution", "updated_at"])
    _enter(execution, starts[0], system)
    task = execution.tasks.order_by("pk").first()
    if task is None:
        raise ValidationError(_("A recurring execution must create at least one task."))
    notify_managers(
        execution, task, _("Scheduled execution started: %(name)s") % {"name": offering.name}
    )
    return execution
