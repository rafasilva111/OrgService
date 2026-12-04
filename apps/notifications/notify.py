"""Notifications for new and newly assigned requests, incidents, problems and changes.

Who is told (see Decisions/024-Notifications-for-New-Work.md and 026-Notifications-App.md):

* **the service team** — people linked to the item's service as service actors,
  either by name or through a role-only actor (members of the service's
  organization holding that role, when their access reaches the service). A
  change with no service goes to the members of its organization. The person
  who created the item is left out;
* **the requester** — a receipt ("We received your request"), unless they are
  on the team that will handle it;
* **the assignee** — whenever ``assigned_to`` is set or changed (not when they
  assigned it to themselves while creating it).

Each person gets at most one notification per save: assigned beats new, and
the notifications are written after the transaction commits.

When a request changes status (its execution moved on: waiting, failed,
resolved…) :func:`status_changed` tells the people involved — the requester,
the request's assignee and whoever was assigned one of its tasks. The first
move from *New* to *In progress* is skipped (the requester already got the
receipt). Every notification is also pushed to its recipient's open pages
(``apps.notifications.live``), so the bell updates without a reload.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_init, post_save
from django.urls import NoReverseMatch, reverse

from apps.notifications import live
from apps.notifications.models import Notification, NotificationKind, NotificationSubject

_muted = ContextVar("notifications_muted", default=False)


@contextmanager
def notifications_muted():
    """Create items without notifying anyone (seeds, imports)."""
    token = _muted.set(True)
    try:
        yield
    finally:
        _muted.reset(token)


def _active_people(qs, field="person"):
    return qs.filter(**{f"{field}__active": True, f"{field}__deleted_at__isnull": True})


def service_team(service):
    """Person ids of the people who work in ``service``."""
    from apps.organizations.models import OrganizationMembership
    from apps.services.models import ServiceActor

    actors = ServiceActor.objects.filter(
        service=service, active=True, role__active=True, role__deleted_at__isnull=True
    )
    people = set(
        _active_people(actors.filter(person__isnull=False)).values_list("person_id", flat=True)
    )
    role_ids = list(actors.filter(person__isnull=True).values_list("role_id", flat=True))
    if role_ids:
        today = date.today()
        members = _active_people(
            OrganizationMembership.objects.filter(
                organization_id=service.organization_id, role_id__in=role_ids, active=True
            )
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
            # No ServiceAccess rows = the whole organization, this service included.
            .filter(
                Q(service_access__isnull=True)
                | Q(service_access__service=service, service_access__active=True)
            )
        )
        people.update(members.values_list("person_id", flat=True))
    return people


def organization_team(organization):
    from apps.organizations.models import OrganizationMembership

    today = date.today()
    members = _active_people(
        OrganizationMembership.objects.filter(organization=organization, active=True).filter(
            Q(end_date__isnull=True) | Q(end_date__gte=today)
        )
    )
    return set(members.values_list("person_id", flat=True))


# model label → (subject, staff detail url name, creator field, requester field)
TRACKED = {
    "requests.Request": (NotificationSubject.REQUEST, "requests:detail", "created_by", "requester"),
    "incidents.Incident": (
        NotificationSubject.INCIDENT,
        "incidents:detail",
        "reported_by",
        "reported_by",
    ),
    "problems.Problem": (NotificationSubject.PROBLEM, "problems:detail", None, None),
    "changes.Change": (
        NotificationSubject.CHANGE,
        "changes:detail",
        "requested_by",
        "requested_by",
    ),
}


def _url(name, pk):
    try:
        return reverse(name, args=[pk])
    except NoReverseMatch:
        return ""


def _requester_url(instance, subject, requester, staff_url):
    from apps.people.models import PersonType

    if subject == NotificationSubject.REQUEST and requester.person_type == PersonType.CITIZEN:
        return _url("citizen:request_detail", instance.pk)
    return staff_url


def request_url_for(person, request):
    """Where ``person`` follows ``request``: the citizen portal or the back office."""
    return _requester_url(
        request, NotificationSubject.REQUEST, person, _url("requests:detail", request.pk)
    )


def _plan(instance, created, previous_assignee_id):
    """``{person_id: (kind, url)}`` for this save."""
    subject, url_name, creator_field, requester_field = TRACKED[instance._meta.label]
    staff_url = _url(url_name, instance.pk)
    creator_id = getattr(instance, f"{creator_field}_id") if creator_field else None
    assignee_id = getattr(instance, "assigned_to_id", None)
    plan = {}
    if created:
        if instance.service_id:
            team = service_team(instance.service)
        elif getattr(instance, "organization_id", None):
            team = organization_team(instance.organization)
        else:
            team = set()
        for person_id in team - {creator_id}:
            plan[person_id] = (NotificationKind.NEW, staff_url)
        requester = getattr(instance, requester_field) if requester_field else None
        if requester is not None and requester.pk not in team:
            plan[requester.pk] = (
                NotificationKind.RECEIVED,
                _requester_url(instance, subject, requester, staff_url),
            )
    if (
        assignee_id
        and assignee_id != previous_assignee_id
        and not (created and assignee_id == creator_id)
    ):
        plan[assignee_id] = (NotificationKind.ASSIGNED, staff_url)
    return subject, plan


def _remember_assignee(sender, instance, **kwargs):
    instance._notify_assignee_id = getattr(instance, "assigned_to_id", None)


def _on_save(sender, instance, created, raw=False, **kwargs):
    previous = getattr(instance, "_notify_assignee_id", None)
    instance._notify_assignee_id = getattr(instance, "assigned_to_id", None)
    if raw or _muted.get():
        return
    subject, plan = _plan(instance, created, None if created else previous)
    if not plan:
        return
    title = instance.title[:255]

    def write():
        Notification.objects.bulk_create(
            [
                Notification(
                    recipient_id=person_id, kind=kind, subject=subject, title=title, url=url
                )
                for person_id, (kind, url) in plan.items()
            ]
        )
        live.notifications_changed(plan)

    transaction.on_commit(write)


def status_changed(request_id, execution_id, previous, status):
    """Tell the people involved that a request moved to another status.

    Called by ``request_link.sync_request_status`` whenever the request's status
    really changes. The notifications are written after the transaction commits.

    Args:
        request_id: Primary key of the request.
        execution_id: Primary key of the execution that moved it.
        previous: The status it had.
        status: The status it has now.
    """
    from apps.requests.models import RequestStatus

    # Moving between «not started» and «being worked on» happens at every step
    # (each new task is Pendente until someone starts it): not worth a notification.
    routine = {
        RequestStatus.SCHEDULED,
        RequestStatus.NEW,
        RequestStatus.PENDING,
        RequestStatus.IN_PROGRESS,
    }
    if _muted.get() or (previous in routine and status in routine):
        return

    def write():
        from apps.offerings.models import OfferingTask
        from apps.people.models import Person
        from apps.requests.models import Request

        request = Request.objects.filter(pk=request_id).first()
        if request is None:
            return
        involved = {request.requester_id, request.assigned_to_id}
        involved.update(
            OfferingTask.objects.filter(
                execution_id=execution_id, assigned_to__isnull=False
            ).values_list("assigned_to_id", flat=True)
        )
        involved.discard(None)
        people = Person.objects.filter(pk__in=involved, active=True, deleted_at__isnull=True)
        notifications = [
            Notification(
                recipient=person,
                kind=NotificationKind.STATUS,
                subject=NotificationSubject.REQUEST,
                title=request.title[:255],
                status=status,
                url=request_url_for(person, request),
            )
            for person in people
        ]
        Notification.objects.bulk_create(notifications)
        live.notifications_changed(note.recipient_id for note in notifications)

    transaction.on_commit(write)


def connect():
    from django.apps import apps

    for label in TRACKED:
        model = apps.get_model(label)
        post_init.connect(_remember_assignee, sender=model, dispatch_uid=f"notify-init-{label}")
        post_save.connect(_on_save, sender=model, dispatch_uid=f"notify-save-{label}")
