"""«Preencher formulário»: a step's own form, its answers as context variables."""

import json

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.offerings import builder
from apps.offerings.execution import complete_validation, start_request_execution, task_action
from apps.offerings.models import (
    ExecutionStatus,
    OfferingStatus,
    OfferingStep,
    OfferingTransition,
    ServiceOffering,
    StepType,
    TaskStatus,
    TransitionOutcome,
)
from apps.requests.models import Request
from apps.services.models import ServiceActor

pytestmark = pytest.mark.django_db

QUESTIONS = [
    {
        "key": "sepultura",
        "label": "Código da sepultura",
        "field_type": "TEXT",
        "required": True,
        "help_text": "",
        "options": [],
        "document_type_id": None,
    },
    {
        "key": "planta",
        "label": "Planta",
        "field_type": "FILE",
        "required": False,
        "help_text": "",
        "options": [],
        "document_type_id": None,
    },
]


@pytest.fixture
def world(
    make_user, make_person, make_role, make_membership, org_tree, make_service, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    user = make_user()
    actor = make_person(user, name="Gestora")
    role = make_role(
        permissions=[
            "service.view",
            "request.view",
            "offering.view",
            "offering.execute",
            "offering.manage",
        ]
    )
    make_membership(actor, org_tree["parish_a"], role)
    service = make_service(org_tree["parish_a"], "Cemitério")
    ServiceActor.objects.create(service=service, role=role, person=actor)
    citizen_user = make_user()
    citizen = make_person(citizen_user, name="Cidadã")
    return locals()


def make_flow(world, *, public=False, decision=False, on_error=False):
    offering = ServiceOffering.objects.create(
        service=world["service"], name="Funeral", status=OfferingStatus.ACTIVE
    )
    start = OfferingStep.objects.create(
        offering=offering, code="start", name="Início", step_type=StepType.START, order=10
    )
    form = OfferingStep.objects.create(
        offering=offering,
        code="assign_grave",
        name="Atribuir sepultura",
        step_type=StepType.FUNCTION,
        function="fill_form",
        order=20,
        function_config={"fields": QUESTIONS, "public": public, "decision": decision},
    )
    work = OfferingStep.objects.create(
        offering=offering, code="work", name="Trabalho", step_type=StepType.TASK, order=30
    )
    end = OfferingStep.objects.create(
        offering=offering, code="end", name="Fim", step_type=StepType.END, order=50
    )
    for a, b in ((start, form), (form, work), (work, end)):
        OfferingTransition.objects.create(offering=offering, from_step=a, to_step=b)
    fix = None
    if on_error:
        fix = OfferingStep.objects.create(
            offering=offering,
            code="fix",
            name="Corrigir",
            step_type=StepType.TASK,
            order=40,
            is_error_step=True,
        )
        OfferingTransition.objects.create(
            offering=offering, from_step=form, to_step=fix, outcome=TransitionOutcome.FAILURE
        )
        OfferingTransition.objects.create(offering=offering, from_step=fix, to_step=end)
    req = Request.objects.create(
        service=world["service"], offering=offering, title="Funeral X", requester=world["citizen"]
    )
    execution = start_request_execution(req, world["actor"])
    return {
        "offering": offering,
        "form": form,
        "work": work,
        "fix": fix,
        "req": req,
        "execution": execution,
        "task": execution.tasks.get(step=form),
    }


def test_the_step_waits_for_a_person_without_any_worker(world):
    flow = make_flow(world)
    task = flow["task"]
    assert task.status == TaskStatus.PENDING and task.result["awaits_person"]
    assert task.activities.filter(action="function_started").count() == 0
    with pytest.raises(ValidationError):  # the required question is not answered
        complete_validation(task.pk, world["user"])


def test_fill_in_save_and_complete(world, client):
    flow = make_flow(world)
    client.force_login(world["user"])
    url = reverse("requests:task_validate", args=[flow["req"].pk, flow["task"].pk])
    page = client.get(url).content.decode()
    assert "Código da sepultura" in page and 'name="q_planta"' in page
    assert client.post(url, {"action": "submit", "q_sepultura": ""}).status_code == 400
    plan = SimpleUploadedFile("planta.pdf", b"%PDF-1.4", content_type="application/pdf")
    response = client.post(url, {"action": "submit", "q_sepultura": "B-12", "q_planta": plan})
    assert response.status_code == 302
    flow["execution"].refresh_from_db()
    assert flow["execution"].current_step == flow["work"]
    flow["task"].refresh_from_db()
    assert flow["task"].result["values"] == {"sepultura": "B-12"}
    detail = client.get(reverse("requests:detail", args=[flow["req"].pk])).content.decode()
    assert "data-step-forms" in detail and "B-12" in detail and "planta.pdf" in detail
    # Not part of the request form (its entry door).
    from apps.offerings.request_form import answer_rows

    assert all(r["text"] != "B-12" for r in answer_rows(flow["req"], include_empty=True))
    assert not any(r["attachment"] for r in answer_rows(flow["req"], include_empty=True))


def _complete(world, flow, client, **data):
    client.force_login(world["user"])
    url = reverse("requests:task_validate", args=[flow["req"].pk, flow["task"].pk])
    plan = SimpleUploadedFile("planta.pdf", b"%PDF-1.4", content_type="application/pdf")
    return client.post(url, {"action": "submit", "q_sepultura": "B-12", "q_planta": plan, **data})


def test_internal_results_are_hidden_from_the_requester(world, client):
    from apps.requests.models import RequestAttachment

    flow = make_flow(world, public=False)
    _complete(world, flow, client)
    client.force_login(world["citizen_user"])
    body = client.get(reverse("citizen:request_detail", args=[flow["req"].pk])).content.decode()
    assert "B-12" not in body
    plan = RequestAttachment.objects.get(request=flow["req"])
    assert (
        client.get(reverse("citizen:attachment", args=[flow["req"].pk, plan.pk])).status_code == 404
    )
    assert client.get(reverse("requests:attachment", args=[plan.pk])).status_code == 404


def test_public_results_are_shown_to_the_requester(world, client):
    from apps.requests.models import RequestAttachment

    flow = make_flow(world, public=True)
    _complete(world, flow, client)
    client.force_login(world["citizen_user"])
    body = client.get(reverse("citizen:request_detail", args=[flow["req"].pk])).content.decode()
    assert "Atribuir sepultura" in body and "B-12" in body
    plan = RequestAttachment.objects.get(request=flow["req"])
    assert (
        client.get(reverse("citizen:attachment", args=[flow["req"].pk, plan.pk])).status_code == 200
    )


def test_approve_or_reject(world, client):
    flow = make_flow(world, decision=True, on_error=True)
    client.force_login(world["user"])
    url = reverse("requests:task_validate", args=[flow["req"].pk, flow["task"].pk])
    page = client.get(url).content.decode()
    assert 'value="approve"' in page and 'value="reject"' in page
    client.post(url, {"action": "reject", "q_sepultura": "—"})
    flow["execution"].refresh_from_db()
    assert flow["execution"].current_step == flow["fix"]
    flow["task"].refresh_from_db()
    assert flow["task"].result["decision"] == "rejected"


def test_values_reach_the_document_templates(world, client):
    from apps.documents.templating import form_variables, request_context

    flow = make_flow(world)
    _complete(world, flow, client)
    context = request_context(flow["req"])
    assert str(context["assign_grave"]["sepultura"]) == "B-12"
    assert form_variables(flow["offering"])["assign_grave.sepultura"] == (
        "Atribuir sepultura › Código da sepultura"
    )


def test_a_task_from_before_the_step_became_a_form_still_waits(world):
    """A manual task already assigned when the step became «Preencher formulário»."""
    from apps.offerings.execution import awaiting_validation

    flow = make_flow(world)
    task = flow["task"]
    task.result = None
    task.status = TaskStatus.IN_PROGRESS
    task.save()
    assert awaiting_validation(task)
    assert flow["execution"].status == ExecutionStatus.RUNNING


def test_builder_saves_the_step_form(world):
    from apps.access.models import Role

    plan = [
        {
            "key": "grave",
            "name": "Atribuir",
            "function": "fill_form",
            "config": {
                "fields": [{"label": "Código", "field_type": "TEXT", "required": True}],
                "public": True,
                "decision": False,
            },
        }
    ]
    result = builder.parse_definition(
        json.dumps(plan),
        roles=Role.objects.all(),
        offerings=ServiceOffering.objects.none(),
        own_service_id=world["service"].pk,
    )
    assert result.ok, result.step_errors
    config = result.steps[0].config
    assert config["public"] is True and config["fields"][0]["key"] == "codigo"
    empty = builder.parse_definition(
        json.dumps([{"key": "g", "name": "G", "function": "fill_form", "config": {}}]),
        roles=Role.objects.all(),
        offerings=ServiceOffering.objects.none(),
        own_service_id=world["service"].pk,
    )
    assert 0 in empty.step_errors  # a form needs at least one question


def test_claiming_works_on_the_form_step(world):
    flow = make_flow(world)
    flow["form"].responsible_role = world["role"]
    flow["form"].save()
    task_action(flow["task"].pk, world["user"], "claim")
    flow["task"].refresh_from_db()
    assert flow["task"].assigned_to == world["actor"]


def test_waiting_form_step_uses_the_result_card_with_every_field(world, client):
    flow = make_flow(world)
    task = flow["task"]
    task.result = None  # a task from before the step became a form
    task.save()
    client.force_login(world["user"])
    body = client.get(reverse("requests:detail", args=[flow["req"].pk])).content.decode()
    assert 'data-function-result="fill_form"' in body
    assert "Waiting for the form to be filled in." in body
    assert "Código da sepultura" in body and "Planta" in body  # the fields, not yet answered
    assert reverse("requests:task_validate", args=[flow["req"].pk, task.pk]) in body


def test_the_card_stays_after_the_form_is_filled_in(world, client):
    flow = make_flow(world)
    task = flow["task"]
    task.result = None  # a task from before the step became a form
    task.save()
    _complete(world, flow, client)
    task.refresh_from_db()
    assert task.result["function"] == "fill_form"
    body = client.get(reverse("requests:detail", args=[flow["req"].pk])).content.decode()
    assert 'data-function-result="fill_form"' in body
    assert "Form filled in." in body and "B-12" in body
    # A task saved before results carried ``function`` still shows its card.
    task.result = {"values": {"sepultura": "C-3"}, "files": {}}
    task.save()
    body = client.get(reverse("requests:detail", args=[flow["req"].pk])).content.decode()
    assert 'data-function-result="fill_form"' in body and "C-3" in body


def test_help_text_sits_under_the_name_and_the_field_on_the_right(world, client):
    flow = make_flow(world)
    flow["form"].function_config["fields"][0]["help_text"] = "Ex.: Talhão B, n.º 12"
    flow["form"].save()
    client.force_login(world["user"])
    url = reverse("requests:task_validate", args=[flow["req"].pk, flow["task"].pk])
    body = client.get(url).content.decode()
    row = body.split("data-step-form-fields", 1)[1].split('name="q_sepultura"', 1)[0]
    assert "Código da sepultura" in row and "data-help>Ex.: Talhão B, n.º 12</p>" in row
    assert row.count("<label") == 1  # the field itself carries no second label
    detail = client.get(reverse("requests:detail", args=[flow["req"].pk])).content.decode()
    assert "Ex.: Talhão B, n.º 12" in detail  # also under the name on the task card
