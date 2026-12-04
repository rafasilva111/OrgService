"""Editing a request: only the people of its service offering."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.requests.models import Request, RequestAttachment, RequestStatus
from apps.services.models import ServiceActor
from tests.test_request_form import _post_request, world  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def req(world, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    assert _post_request(world).status_code == 302
    return Request.objects.get(title="Funeral do Sr. Silva")


def _login_as(client, make_user, make_person, make_role, make_membership, org_tree, perms):
    user = make_user()
    person = make_person(user, name="Outra pessoa")
    make_membership(person, org_tree["parish_a"], make_role(permissions=perms))
    client.force_login(user)
    return person


def _edit_data(**extra):
    data = {
        "title": "Funeral do Sr. Silva (corrigido)",
        "description": "Nota",
        "q_nome": "João Silva Santos",
        "q_data": "2026-11-11",
        "q_tipo": "Ossário",
    }
    data.update(extra)
    return data


def test_offering_manager_edits_answers_and_keeps_the_file(world, req):
    client = world["client"]
    detail = client.get(reverse("requests:detail", args=[req.pk])).content.decode()
    assert reverse("requests:edit", args=[req.pk]) in detail
    page = client.get(reverse("requests:edit", args=[req.pk])).content.decode()
    assert 'value="João Silva"' in page and "certidao.pdf" in page
    assert client.post(reverse("requests:edit", args=[req.pk]), _edit_data()).status_code == 302
    req.refresh_from_db()
    assert req.title == "Funeral do Sr. Silva (corrigido)"
    assert req.form_data["nome"] == "João Silva Santos" and req.form_data["tipo"] == "Ossário"
    assert req.attachments.get().original_name == "certidao.pdf"  # not uploaded again: kept


def test_a_new_file_replaces_the_current_one_as_a_new_version(world, req):
    new = SimpleUploadedFile("certidao-nova.pdf", b"%PDF-new", content_type="application/pdf")
    world["client"].post(reverse("requests:edit", args=[req.pk]), _edit_data(q_certidao=new))
    attachment = RequestAttachment.objects.get(request=req)
    assert attachment.original_name == "certidao-nova.pdf"
    assert [v.number for v in attachment.versions.all()] == [2, 1]


def test_service_actors_may_edit_but_other_viewers_may_not(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    person = _login_as(
        client,
        make_user,
        make_person,
        make_role,
        make_membership,
        org_tree,
        ["service.view", "request.view", "offering.view"],
    )
    url = reverse("requests:edit", args=[req.pk])
    assert client.get(url).status_code == 403
    assert url not in client.get(reverse("requests:detail", args=[req.pk])).content.decode()
    ServiceActor.objects.create(service=world["cemetery"], role=make_role(), person=person)
    assert client.get(url).status_code == 200
    assert client.post(url, _edit_data(title="Pelo ator do serviço")).status_code == 302


def test_actors_of_a_delegated_step_service_may_edit(
    world,
    req,
    client,
    make_user,
    make_person,
    make_role,
    make_membership,
    org_tree,
    make_service,
):
    from apps.offerings.models import OfferingStatus, OfferingStep, ServiceOffering

    other = make_service(org_tree["parish_a"], "Espaço Público")
    handed = ServiceOffering.objects.create(
        service=other, name="Manutenção", status=OfferingStatus.ACTIVE
    )
    OfferingStep.objects.filter(offering=world["funeral"], code="work").update(
        service_offering=handed
    )
    person = _login_as(
        client,
        make_user,
        make_person,
        make_role,
        make_membership,
        org_tree,
        ["service.view", "request.view", "offering.view"],
    )
    ServiceActor.objects.create(service=other, role=make_role(), person=person)
    assert client.get(reverse("requests:edit", args=[req.pk])).status_code == 200


def test_finished_requests_are_frozen(world, req):
    Request.objects.filter(pk=req.pk).update(status=RequestStatus.DONE)
    assert world["client"].get(reverse("requests:edit", args=[req.pk])).status_code == 403


def test_a_failed_edit_keeps_the_new_file(world, req):
    new = SimpleUploadedFile("nova.pdf", b"%PDF-n", content_type="application/pdf")
    body = (
        world["client"]
        .post(reverse("requests:edit", args=[req.pk]), _edit_data(title="", q_certidao=new))
        .content.decode()
    )
    assert "nova.pdf" in body and "q_certidao__pending" in body


# -------------------------------------------- moving to another offering/version
CHANGE_PERMS = ["service.view", "request.view", "offering.view", "request.change_offering"]


def _v2(world):
    """Publish a v2 of the funeral offering (v1 becomes deprecated)."""
    v2 = world["funeral"].new_version()
    v2.publish()
    return v2


def test_change_offering_needs_the_permission(world, req):
    v2 = _v2(world)
    client = world["client"]  # offering.manage, but not request.change_offering
    page = client.get(reverse("requests:edit", args=[req.pk])).content.decode()
    assert reverse("requests:change_offering", args=[req.pk]) not in page
    assert "Service, offering and version" in page  # shown read-only
    response = client.post(reverse("requests:change_offering", args=[req.pk]), {"offering": v2.pk})
    assert response.status_code == 403
    req.refresh_from_db()
    assert req.offering == world["funeral"]


def test_holder_moves_the_request_and_its_steps_start_over(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    from apps.offerings.models import (
        ExecutionStatus,
        OfferingExecution,
        TaskActivity,
        TaskStatus,
    )

    v2 = _v2(world)
    _login_as(client, make_user, make_person, make_role, make_membership, org_tree, CHANGE_PERMS)
    detail = client.get(reverse("requests:detail", args=[req.pk])).content.decode()
    assert reverse("requests:edit", args=[req.pk]) in detail  # «Edit» for the picker alone
    page = client.get(reverse("requests:edit", args=[req.pk])).content.decode()
    assert 'id="offering-tree"' in page and 'data-confirm-variant="warning"' in page
    assert 'name="title"' not in page  # not a person of the offering: no fields form
    assert client.post(reverse("requests:edit", args=[req.pk]), _edit_data()).status_code == 403

    old = OfferingExecution.objects.get(subject_id=req.pk)
    # An appointment still to happen on the old plan…
    from datetime import timedelta

    from django.utils import timezone

    from apps.requests.models import Appointment, AppointmentStatus

    appointment = Appointment.objects.create(
        subject=req,
        task=old.tasks.first(),
        title="Exumação",
        starts_at=timezone.now() + timedelta(days=3),
        ends_at=timezone.now() + timedelta(days=3, hours=1),
    )
    response = client.post(reverse("requests:change_offering", args=[req.pk]), {"offering": v2.pk})
    assert response.url == reverse("requests:edit", args=[req.pk])

    req.refresh_from_db()
    old.refresh_from_db()
    assert req.offering == v2 and req.status == RequestStatus.PENDING
    assert old.status == ExecutionStatus.CANCELLED
    assert not old.tasks.exclude(status=TaskStatus.CANCELLED).exists()
    assert TaskActivity.objects.filter(task__execution=old, action="offering_changed").exists()
    new = OfferingExecution.objects.filter(subject_id=req.pk).exclude(pk=old.pk).get()
    assert new.offering == v2 and new.status == ExecutionStatus.RUNNING
    assert new.current_step.code == "work"
    # …is cancelled with it (kept, with the reason), and the page shows the new plan.
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.CANCELLED
    assert appointment.cancellation_text == f"Request moved to {v2.name} v{v2.version}."
    from apps.offerings.selectors import execution_subject_context

    assert execution_subject_context(_user(client), req, "/")["execution"] == new
    # The file is kept and read again as a new version.
    assert [v.number for v in req.attachments.get().versions.all()] == [2, 1]


def test_change_offering_refuses_drafts_same_version_and_finished_requests(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    from apps.requests.editing import offering_tree

    draft = world["funeral"].new_version()  # DRAFT
    _login_as(client, make_user, make_person, make_role, make_membership, org_tree, CHANGE_PERMS)
    url = reverse("requests:change_offering", args=[req.pk])
    for offering in (draft, world["funeral"]):
        client.post(url, {"offering": offering.pk})
        req.refresh_from_db()
        assert req.offering == world["funeral"]
    tree = offering_tree(_user(client))
    versions = [v["id"] for s in tree for o in s["offerings"] for v in o["versions"]]
    assert draft.pk not in versions and world["funeral"].pk in versions

    Request.objects.filter(pk=req.pk).update(status=RequestStatus.DONE)
    assert client.post(url, {"offering": world["funeral"].pk}).status_code == 403


def _user(client):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(pk=client.session["_auth_user_id"])


def test_change_offering_refuses_inactive_versions(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    """A deprecated version is listed but can't be chosen."""
    from apps.requests.editing import offering_tree

    v2 = _v2(world)  # v1 (the request's) is now deprecated
    v3 = world["funeral"].new_version()
    v3.publish()  # v2 is now deprecated too
    _login_as(client, make_user, make_person, make_role, make_membership, org_tree, CHANGE_PERMS)
    client.post(reverse("requests:change_offering", args=[req.pk]), {"offering": v2.pk})
    req.refresh_from_db()
    assert req.offering == world["funeral"]
    tree = offering_tree(_user(client))
    versions = {v["id"]: v["active"] for s in tree for o in s["offerings"] for v in o["versions"]}
    assert versions[v2.pk] is False and versions[v3.pk] is True
    client.post(reverse("requests:change_offering", args=[req.pk]), {"offering": v3.pk})
    req.refresh_from_db()
    assert req.offering == v3


def test_edit_page_shows_the_service_district_municipality_and_parish(world, req):
    from apps.requests.edit_views import RequestEditView

    view = RequestEditView()
    view.req = req
    org = req.service.organization
    names = [org.parent.parent.name, org.parent.name, org.name]
    places = view.places()
    assert [places[k]["name"] for k in ("district", "municipality", "parish")] == names
    page = world["client"].get(reverse("requests:edit", args=[req.pk])).content.decode()
    assert all(name in page for name in names)


def test_picker_lists_each_service_with_its_district_municipality_and_parish(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    from apps.requests.editing import offering_tree

    _login_as(client, make_user, make_person, make_role, make_membership, org_tree, CHANGE_PERMS)
    service = next(s for s in offering_tree(_user(client)) if s["id"] == req.service_id)
    assert service["district"] == {"id": org_tree["district"].pk, "name": "District"}
    assert service["municipality"]["id"] == org_tree["municipality"].pk
    assert service["parish"]["id"] == req.service.organization_id
    page = client.get(reverse("requests:edit", args=[req.pk])).content.decode()
    assert 'x-model.number="parish"' in page


def test_scheduled_request_opens_and_cannot_change_offering(
    world, req, client, make_user, make_person, make_role, make_membership, org_tree
):
    """A recurring offering's request created ahead (no run yet) opens normally;
    its offering can't be changed (it runs the active version on its date)."""
    from apps.offerings.models import OfferingExecution
    from apps.requests.editing import can_change_offering

    OfferingExecution.objects.filter(subject_id=req.pk).delete()
    Request.objects.filter(pk=req.pk).update(status=RequestStatus.SCHEDULED)
    req.refresh_from_db()
    _login_as(client, make_user, make_person, make_role, make_membership, org_tree, CHANGE_PERMS)
    assert not can_change_offering(_user(client), req)
    assert client.get(reverse("requests:detail", args=[req.pk])).status_code == 200
    # Only allowed to move it, which a scheduled request can't: nothing to edit.
    assert client.get(reverse("requests:edit", args=[req.pk])).status_code == 403
