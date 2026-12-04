"""Editing a request (back office): title, description, form answers and files.

Who may edit: the people of the request's service offering — active actors
of its service, or of a service one of its steps is handed to — and whoever
manages that offering (``offering.manage`` on its service). They must also
see the request. Finished requests (resolved, closed, cancelled) are frozen.

A replaced file keeps its earlier versions (never deleted): the new one becomes
the current version and is read again in the background.
"""

from __future__ import annotations

import hashlib

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.requests.models import RequestAttachment, RequestStatus

#: Requests in these states are finished: their fields are frozen.
FROZEN_STATUSES = (RequestStatus.DONE, RequestStatus.CLOSED, RequestStatus.CANCELLED)


def offering_services(req):
    """The services of the request's offering: its own and those its steps are
    handed to."""
    if not req.offering_id:
        return [req.service_id] if req.service_id else []
    ids = {req.offering.service_id}
    ids.update(
        req.offering.steps.filter(service_offering__isnull=False).values_list(
            "service_offering__service_id", flat=True
        )
    )
    return list(ids)


def can_edit(user, req) -> bool:
    """Whether ``user`` may edit ``req`` (see the module docstring); the caller
    checks that the user sees it."""
    from apps.common.mixins import user_has_scoped_permission
    from apps.people.models import Person
    from apps.services.models import ServiceActor

    if req.status in FROZEN_STATUSES or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    if req.offering_id and user_has_scoped_permission(
        user, "offering.manage", service=req.offering.service
    ):
        return True
    person = Person.objects.filter(user=user).first()
    return (
        bool(person)
        and ServiceActor.objects.filter(
            person=person, active=True, service_id__in=offering_services(req)
        ).exists()
    )


def _sha256(upload) -> str:
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return digest.hexdigest()


def store_upload(req, key, upload, attachment=None, *, person=None) -> RequestAttachment:
    """Save ``upload`` as the request's file for ``key``, replacing ``attachment``
    in place (same row: its links stay). The previous file stays as an older
    version; the new one is read in the background."""
    from apps.requests.reading import add_version

    if attachment is None:
        attachment = RequestAttachment(request=req, field_key=key)
    attachment.original_name = upload.name[:255]
    attachment.size = upload.size
    attachment.content_type = (getattr(upload, "content_type", "") or "")[:128]
    attachment.sha256 = _sha256(upload)
    attachment.file.save(upload.name, upload, save=False)
    attachment.save()
    add_version(attachment, person=person)
    return attachment


@transaction.atomic
def update_request(req, *, title, description, answers_form, person=None):
    """Apply a valid edit. Answers left empty are removed; files not uploaded
    again are kept. Returns the keys of the files replaced or added."""
    if req.status in FROZEN_STATUSES:
        raise ValidationError(_("This request can no longer be changed."))
    spec_keys = {spec.key for spec in answers_form.specs}
    existing = dict(answers_form.existing_files)
    data, uploads = answers_form.answers()
    # Old questions and files with no new upload are kept.
    form_data = {
        key: value
        for key, value in (req.form_data or {}).items()
        if key not in spec_keys or key in existing
    }
    form_data.update(data)
    stored = []
    for key, upload in uploads:
        attachment = store_upload(req, key, upload, existing.get(key), person=person)
        form_data[key] = {"attachment": attachment.pk, "name": attachment.original_name}
        stored.append(key)
    req.title = title
    req.description = description
    req.form_data = form_data
    req.save(update_fields=["title", "description", "form_data", "updated_at"])
    answers_form.discard_used_after_commit()
    return stored


# -- moving a request to another service, offering or version -----------------

#: Permission to move a request to another service, offering or version.
CHANGE_OFFERING = "request.change_offering"


def can_change_offering(user, req) -> bool:
    """Who may move a request to another service, offering or version:
    superusers, otherwise ``request.change_offering`` on the request's service.
    Finished requests are frozen."""
    from apps.common.mixins import user_has_scoped_permission

    if req.status in FROZEN_STATUSES or not getattr(user, "is_authenticated", False):
        return False
    if req.status == RequestStatus.SCHEDULED:
        return False  # not started yet: it runs the offering's active version on its date
    if user.is_superuser:
        return True
    return user_has_scoped_permission(user, CHANGE_OFFERING, service=req.service)


def offering_versions(user):
    """The published versions of the offerings a request may run: for each service
    the user sees, its offerings available on request (active and older versions,
    never drafts). Only the active version may be chosen (``change_offering``);
    the older ones are listed so the version path reads in full.

    Returns:
        A ``ServiceOffering`` queryset (service, then name, newest version first).
    """
    from apps.common.mixins import visible_services
    from apps.offerings.models import OfferingStatus, ServiceOffering

    versions = ServiceOffering.objects.filter(
        on_request=True, status__in=(OfferingStatus.ACTIVE, OfferingStatus.DEPRECATED)
    )
    if not user.is_superuser:
        versions = versions.filter(service__in=visible_services(user))
    return versions.select_related("service__organization").order_by(
        "service__name", "name", "-version"
    )


#: The levels of the organization tree a service is placed by (Distrito,
#: Concelho, Freguesia), as keys of :func:`org_places`.
PLACE_LEVELS = (("district", "DISTRICT"), ("municipality", "MUNICIPALITY"), ("parish", "PARISH"))


def org_places(org) -> dict[str, dict]:
    """The district, municipality and parish of ``org`` (itself or an ancestor):
    ``{"district": {"id", "name"}, ...}``; ``{"id": 0, "name": "—"}`` for a level
    the tree doesn't have."""
    by_type = {}
    if org is not None and org.path:
        for node in org.get_ancestors(include_self=True):
            by_type.setdefault(node.organization_type, node)
    places = {}
    for key, kind in PLACE_LEVELS:
        node = by_type.get(kind)
        places[key] = {"id": node.pk, "name": node.name} if node else {"id": 0, "name": "—"}
    return places


def offering_tree(user) -> list[dict]:
    """:func:`offering_versions` for the edit page's selectors: ``[{"id", "name",
    "district", "municipality", "parish", "offerings": [{"name", "versions":
    [{"id", "label", "active"}]}]}]`` (the places as in :func:`org_places`)."""
    from apps.offerings.models import OfferingStatus

    services: dict[int, dict] = {}
    places: dict[int, dict] = {}  # by organization
    for offering in offering_versions(user):
        org = offering.service.organization
        if org.pk not in places:
            places[org.pk] = org_places(org)
        service = services.setdefault(
            offering.service_id,
            {
                "id": offering.service_id,
                "name": offering.service.name,
                **places[org.pk],
                "offerings": {},
            },
        )
        group = service["offerings"].setdefault(
            offering.name, {"name": offering.name, "versions": []}
        )
        group["versions"].append(
            {
                "id": offering.pk,
                "label": f"v{offering.version}",
                "active": offering.status == OfferingStatus.ACTIVE,
            }
        )
    return [{**s, "offerings": list(s["offerings"].values())} for s in services.values()]


@transaction.atomic
def change_offering(req, offering, *, user):
    """Move a request to another offering version and start its plan over.

    The running execution is cancelled (kept in the history) and a new one
    starts at the first step. Answers and files stay on the request: questions
    with the same key in the new form show them. Every current file gets a new
    version (the same file, read again), so validation starts over; earlier
    validations stay on the earlier versions.

    Raises:
        ValidationError: The user may not move it, the version is not one it may
            run, or it already runs it.
    """
    from apps.offerings.execution import _actor, restart_request_execution
    from apps.offerings.models import OfferingStatus
    from apps.requests.reading import add_version

    if not can_change_offering(user, req):
        raise ValidationError(_("You can't change this request's offering."))
    if offering.pk == req.offering_id:
        raise ValidationError(_("The request already runs this version."))
    # Older (deprecated) versions are listed but only the active one may be chosen.
    if not offering_versions(user).filter(pk=offering.pk, status=OfferingStatus.ACTIVE).exists():
        raise ValidationError(_("This version is not available for this request."))
    person = _actor(user)
    execution = restart_request_execution(req, offering, person)
    for attachment in req.attachments.filter(current_version__isnull=False):
        add_version(attachment, person=person)  # read after the commit
    return execution
