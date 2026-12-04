"""Automatic function steps (StepType.FUNCTION): engine, builder and restart."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.access.models import Role
from apps.offerings import builder
from apps.offerings.execution import (
    complete_validation,
    restart_step,
    run_function_task,
    start_request_execution,
    task_action,
)
from apps.offerings.functions import (
    TEXT,
    FunctionParam,
    FunctionResult,
    StepFunction,
    function_choices,
    get_function,
    register_function,
)
from apps.offerings.models import (
    ExecutionNote,
    ExecutionStatus,
    OfferingStatus,
    OfferingStep,
    OfferingTask,
    OfferingTransition,
    ServiceOffering,
    StepType,
    TaskStatus,
    TransitionOutcome,
)
from apps.people.models import get_system_person
from apps.requests.models import Request, RequestStatus
from apps.services.models import ServiceActor

pytestmark = pytest.mark.django_db

CALLS = []


@register_function
class AlwaysOk(StepFunction):
    code = "test_ok"
    label = "Always OK"

    def run(self, task):
        CALLS.append(task.pk)
        return FunctionResult(True, "Done.")


@register_function
class AlwaysFails(StepFunction):
    code = "test_fail"
    label = "Always fails"

    def run(self, task):
        return FunctionResult(False, "Nope.")


@register_function
class ServiceDown(StepFunction):
    code = "test_blocked"
    label = "Service down"

    def run(self, task):
        return FunctionResult(False, "Down.", blocked=True)


@register_function
class Crashes(StepFunction):
    code = "test_crash"
    label = "Crashes"

    def run(self, task):
        raise RuntimeError("boom")


@register_function
class AwaitsPerson(StepFunction):
    code = "test_awaits"
    label = "Awaits a person"
    validation_url_name = "requests:detail"
    params = (FunctionParam("title", "Title", kind=TEXT),)

    def run(self, task):
        return FunctionResult(True, "Check it.", awaits_person=True)

    def ready_to_complete(self, task):
        return [] if (task.result or {}).get("ready") else ["Not ready yet."]


def start_assigned(task_id, user):
    """Start a task the way the rule demands: somebody eligible holds it first."""
    task = OfferingTask.objects.get(pk=task_id)
    if task.assigned_to_id is None and task.status == TaskStatus.PENDING:
        task_action(task_id, user, "claim")
    task_action(task_id, user, "start")


@pytest.fixture
def world(make_user, make_person, make_role, make_membership, org_tree, make_service):
    user = make_user()
    actor = make_person(user, name="Worker")
    role = make_role(
        permissions=["service.view", "offering.view", "offering.execute", "offering.manage"]
    )
    make_membership(actor, org_tree["parish_a"], role)
    service = make_service(org_tree["parish_a"], "Cemetery")
    ServiceActor.objects.create(service=service, role=role, person=actor)
    worker_user = make_user()
    worker = make_person(worker_user, name="Operator")
    exec_role = make_role(
        permissions=["service.view", "request.view", "offering.view", "offering.execute"]
    )
    make_membership(worker, org_tree["parish_a"], exec_role)
    ServiceActor.objects.create(service=service, role=exec_role, person=worker)
    return locals()


def make_flow(world, function, *, on_error=True, role=None):
    """Start → function → work → End, with an optional error step → End."""
    offering = ServiceOffering.objects.create(
        service=world["service"], name=f"Plan {function}", status=OfferingStatus.ACTIVE
    )
    start = OfferingStep.objects.create(
        offering=offering, code="start", name="Start", step_type=StepType.START, order=10
    )
    auto = OfferingStep.objects.create(
        offering=offering,
        code="auto",
        name="Automatic",
        step_type=StepType.FUNCTION,
        function=function,
        order=20,
        responsible_role=role,
    )
    work = OfferingStep.objects.create(
        offering=offering, code="work", name="Work", step_type=StepType.TASK, order=30
    )
    end = OfferingStep.objects.create(
        offering=offering, code="end", name="End", step_type=StepType.END, order=50
    )
    links = [(start, auto), (auto, work), (work, end)]
    for source, target in links:
        OfferingTransition.objects.create(offering=offering, from_step=source, to_step=target)
    review = None
    if on_error:
        review = OfferingStep.objects.create(
            offering=offering,
            code="review",
            name="Review",
            step_type=StepType.TASK,
            order=40,
            is_error_step=True,
        )
        OfferingTransition.objects.create(
            offering=offering, from_step=auto, to_step=review, outcome=TransitionOutcome.FAILURE
        )
        OfferingTransition.objects.create(offering=offering, from_step=review, to_step=end)
    request = Request.objects.create(
        service=world["service"], offering=offering, title="Example", requester=world["actor"]
    )
    return {"offering": offering, "auto": auto, "work": work, "review": review, "request": request}


def start(world, flow, capture):
    with capture(execute=True):
        execution = start_request_execution(flow["request"], world["actor"])
    execution.refresh_from_db()
    return execution


def test_success_runs_after_commit_and_follows_the_normal_path(
    world, django_capture_on_commit_callbacks
):
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    auto_task = execution.tasks.get(step=flow["auto"])
    assert auto_task.status == TaskStatus.DONE
    assert auto_task.result == {"function": "test_ok", "ok": True, "summary": "Done."}
    assert execution.current_step == flow["work"]
    assert execution.status == ExecutionStatus.RUNNING
    actions = list(auto_task.activities.values_list("action", flat=True))
    assert actions == ["function_started", "function_succeeded"]
    assert auto_task.activities.first().actor == get_system_person()


def test_failure_follows_the_error_branch(world, django_capture_on_commit_callbacks):
    flow = make_flow(world, "test_fail")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    assert execution.current_step == flow["review"]
    assert execution.tasks.get(step=flow["auto"]).result["ok"] is False


@pytest.mark.parametrize(
    "function,on_error", [("test_fail", False), ("test_blocked", True), ("test_crash", False)]
)
def test_failure_without_branch_or_blocked_waits_for_a_manager(
    world, function, on_error, django_capture_on_commit_callbacks
):
    flow = make_flow(world, function, on_error=on_error)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.FAILED
    assert execution.status == ExecutionStatus.WAITING
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.FAILED
    if function == "test_crash":
        assert task.result["params"]["error"] == "boom"


def test_people_cannot_act_on_a_running_function_but_a_manager_can_retry(
    world, django_capture_on_commit_callbacks
):
    flow = make_flow(world, "test_blocked", on_error=False)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    with pytest.raises(ValidationError):
        start_assigned(task.pk, world["worker_user"])
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, world["user"], "retry")
    assert execution.tasks.filter(step=flow["auto"]).count() == 2
    assert execution.tasks.filter(step=flow["auto"], status=TaskStatus.FAILED).count() == 1


def test_running_twice_is_harmless(world, django_capture_on_commit_callbacks):
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    before = len(CALLS)
    assert run_function_task(task.pk) is None
    assert len(CALLS) == before


def test_awaiting_a_person_then_completed_by_the_group(world, django_capture_on_commit_callbacks):
    flow = make_flow(world, "test_awaits")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.PENDING
    assert task.result["awaits_person"] is True
    assert execution.current_step == flow["auto"]
    with pytest.raises(ValidationError):  # ready_to_complete says no
        complete_validation(task.pk, world["user"])
    task.result = {**task.result, "ready": True}
    task.save(update_fields=["result"])
    complete_validation(task.pk, world["user"])
    task.refresh_from_db()
    execution.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert task.assigned_to == world["actor"]
    assert execution.current_step == flow["work"]


def test_outsiders_cannot_complete_a_waiting_function(
    world, make_user, django_capture_on_commit_callbacks
):
    flow = make_flow(world, "test_awaits")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    with pytest.raises(PermissionDenied):
        complete_validation(task.pk, make_user())


def test_restart_an_earlier_step_resets_what_came_after(world, django_capture_on_commit_callbacks):
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    first = execution.tasks.get(step=flow["auto"])
    with pytest.raises(PermissionDenied):
        restart_step(first.pk, world["worker_user"])
    with django_capture_on_commit_callbacks(execute=True):
        task_action(first.pk, world["user"], "restart")
    execution.refresh_from_db()
    assert not execution.tasks.filter(pk=first.pk).exists()
    assert execution.tasks.filter(step=flow["work"]).count() == 1
    assert execution.current_step == flow["work"]
    note = ExecutionNote.objects.get(execution=execution)
    assert note.kind == ExecutionNote.Kind.WORK_NOTE


def test_unknown_function_cannot_start(world):
    flow = make_flow(world, "does_not_exist", on_error=False)
    with pytest.raises(ValidationError):
        start_request_execution(flow["request"], world["actor"])


def test_registry():
    assert get_function("test_ok").label == "Always OK"
    assert get_function("nope") is None
    assert ("test_ok", "Always OK") in function_choices()


# ----------------------------------------------------------------- builder
def _parse(items, world):
    return builder.parse_definition(
        json.dumps(items),
        roles=Role.objects.all(),
        offerings=ServiceOffering.objects.none(),
        own_service_id=world["service"].pk,
    )


def test_builder_parses_function_steps_and_their_settings(world):
    result = _parse(
        [
            {"key": "a", "name": "Auto", "function": "test_awaits", "config": {"title": " X "}},
            {"key": "b", "name": "Missing", "function": "test_awaits", "config": {}},
            {"key": "c", "name": "Unknown", "function": "nope"},
        ],
        world,
    )
    a, b, c = result.steps
    assert a.step_type == StepType.FUNCTION and a.config == {"title": "X"}
    assert b.step_type == StepType.FUNCTION and 1 in result.step_errors
    assert c.step_type == StepType.TASK and 2 in result.step_errors


def test_error_steps_live_outside_the_main_flow(world):
    result = _parse(
        [
            {"key": "check", "name": "Check", "on_error": "fix"},
            {"key": "fix", "name": "Fix", "error": True},
            {"key": "work", "name": "Work"},
        ],
        world,
    )
    assert result.ok, result.step_errors
    check, fix, work = result.steps
    assert check.next == "work"  # the error step in between is skipped
    assert fix.next == builder.END
    assert builder.validate_graph(result.steps) == []
    loop = _parse([{"key": "a", "name": "A"}, {"key": "b", "name": "B", "on_error": "a"}], world)
    assert loop.ok  # rework loops back to a main step stay allowed (ADR-015)


def test_error_steps_round_trip_through_save(world):
    offering = ServiceOffering.objects.create(service=world["service"], name="Draft")
    result = _parse(
        [
            {"key": "fix", "name": "Fix", "error": True},
            {"key": "auto", "name": "Auto", "function": "test_ok", "on_error": "fix"},
        ],
        world,
    )
    assert result.ok, result.step_errors
    builder.save_definition(offering, result.steps)
    steps = {s.code: s for s in offering.steps.all()}
    assert steps["auto"].order < steps["fix"].order
    assert steps["auto"].function == "test_ok"
    assert steps["fix"].is_error_step
    assert steps["auto"].failure_step == steps["fix"]
    definition = builder.definition_from_offering(offering)
    assert [d["key"] for d in definition] == ["auto", "fix"]
    assert definition[1]["error"] is True
    builder.validate_offering_graph(offering)


def test_new_version_keeps_function_settings(world):
    flow = make_flow(world, "test_awaits")
    flow["auto"].function_config = {"title": "T"}
    flow["auto"].save()
    draft = flow["offering"].new_version()
    step = draft.steps.get(code="auto")
    assert (step.function, step.function_config) == ("test_awaits", {"title": "T"})
    assert draft.steps.get(code="review").is_error_step


# ---------------------------------------------------------------------- UI
def test_execution_page_shows_the_function_result_and_restart(
    world, client, django_capture_on_commit_callbacks
):
    from django.urls import reverse

    flow = make_flow(world, "test_blocked", on_error=False)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    client.force_login(world["user"])
    body = client.get(
        reverse("offerings:execution_detail", args=[execution.pk]), follow=True
    ).content.decode()
    assert 'data-function-result="test_blocked"' in body
    assert "Down." in body
    assert "⚙ Service down" in body
    assert 'value="restart"' in body
    assert 'value="retry"' not in body
    client.force_login(world["worker_user"])
    body = client.get(
        reverse("offerings:execution_detail", args=[execution.pk]), follow=True
    ).content.decode()
    assert 'value="restart"' not in body
    assert 'value="start"' not in body


def test_queue_failure_is_recorded_and_shown(
    world, client, monkeypatch, django_capture_on_commit_callbacks
):
    from django.urls import reverse
    from kombu.exceptions import OperationalError

    from apps.offerings import tasks

    def broken(*args, **kwargs):
        raise OperationalError("no broker")

    monkeypatch.setattr(tasks.run_step_function, "delay", broken)
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.IN_PROGRESS  # never run inline
    assert task.activities.filter(action="queue_failed").exists()
    client.force_login(world["user"])
    body = client.get(
        reverse("offerings:execution_detail", args=[execution.pk]), follow=True
    ).content.decode()
    assert "Not sent to the worker" in body


def test_builder_lists_functions_and_saves_a_function_step(world, client):
    from django.urls import reverse

    client.force_login(world["user"])
    body = client.get(reverse("offerings:create")).content.decode()
    assert "data-function-picker" in body
    assert '"test_awaits"' in body  # in the editor options JSON
    plan = [
        {
            "key": "auto",
            "name": "Automático",
            "function": "test_awaits",
            "config": {"title": "Olá"},
            "on_error": "fix",
        },
        {"key": "fix", "name": "Corrigir", "error": True},
    ]
    response = client.post(
        reverse("offerings:create"),
        {
            "service": world["service"].pk,
            "name": "Plano automático",
            "on_request": "on",
            "description": "",
            "default_priority": "VERY_LOW",
            "definition": json.dumps(plan),
            "form_definition": "[]",
            "action": "save",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    offering = ServiceOffering.objects.get(name="Plano automático")
    auto = offering.steps.get(code="auto")
    assert auto.step_type == StepType.FUNCTION
    assert auto.function_config == {"title": "Olá"}
    assert offering.steps.get(code="fix").is_error_step
    detail = client.get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert "⚙ Awaits a person" in detail
    assert "Title: Olá" in detail


# ------------------------------------------------- Extrair dados dos documentos
def _certificate_pdf(lines):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for index, line in enumerate(lines):
        page.insert_text((72, 72 + 24 * index), line, fontsize=12)
    return doc.tobytes()


@pytest.fixture
def death_certificate(db):
    from apps.documents.models import DocumentField, DocumentType

    doc_type = DocumentType.objects.create(
        code="certidao_de_obito",
        label="Certidão de óbito",
        machine_readable=True,
        keywords=["certidão de óbito"],
    )
    DocumentField.objects.create(
        document_type=doc_type, code="nome_falecido", label="Nome do falecido", order=1
    )
    DocumentField.objects.create(
        document_type=doc_type, code="data_obito", label="Data do óbito", order=2
    )
    return doc_type


def _with_certificate(world, flow, doc_type, lines, settings, tmp_path):
    from django.core.files.base import ContentFile

    from apps.offerings.models import FormFieldType, OfferingFormField
    from apps.requests.models import RequestAttachment
    from apps.requests.reading import add_version

    settings.MEDIA_ROOT = tmp_path
    OfferingFormField.objects.create(
        offering=flow["offering"],
        key="certidao-de-obito",
        label="Certidão de óbito",
        field_type=FormFieldType.FILE,
        document_type=doc_type,
    )
    attachment = RequestAttachment(
        request=flow["request"], field_key="certidao-de-obito", original_name="certidao.pdf"
    )
    data = _certificate_pdf(lines)
    attachment.size = len(data)
    attachment.file.save("certidao.pdf", ContentFile(data), save=True)
    add_version(attachment, person=world["actor"], read=False)
    return attachment


def test_extract_reads_the_certificate_and_waits_for_validation(
    world,
    death_certificate,
    settings,
    tmp_path,
    client,
    make_user,
    django_capture_on_commit_callbacks,
):
    from django.urls import reverse

    from apps.requests.models import FileStage

    flow = make_flow(world, "extract_document_data")
    attachment = _with_certificate(
        world,
        flow,
        death_certificate,
        [
            "CERTIDÃO DE ÓBITO",
            "Nome do falecido: Manuel Joaquim Ferreira",
            "Data do óbito: 12/11/2026",
        ],
        settings,
        tmp_path,
    )
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.PENDING, task.result
    assert task.result["awaits_person"] is True
    [doc] = task.result["documents"]
    values = {f["code"]: f["value"] for f in doc["fields"]}
    assert values == {"nome_falecido": "Manuel Joaquim Ferreira", "data_obito": "12/11/2026"}
    attachment.refresh_from_db()
    assert attachment.current_version.stage == FileStage.TO_VALIDATE

    url = reverse("requests:task_validate", args=[flow["request"].pk, task.pk])
    client.force_login(world["user"])
    page = client.get(url)
    assert page.status_code == 200
    assert "Manuel Joaquim Ferreira" in page.content.decode()
    # Not everything validated yet: completing is refused.
    with pytest.raises(ValidationError):
        complete_validation(task.pk, world["user"])
    answer = client.post(
        url,
        {
            "action": "validate_all",
            "attachment": attachment.pk,
            "field": ["nome_falecido", "data_obito"],
            "value": ["Manuel Joaquim Ferreira", "12/11/2026"],
        },
    ).json()
    assert answer["ok"] and answer["stage"] == FileStage.VALIDATED and answer["can_complete"]
    response = client.post(url, {"action": "complete"})
    assert response.status_code == 302
    execution.refresh_from_db()
    assert execution.current_step == flow["work"]
    # Outsiders cannot see the page at all.
    client.force_login(make_user())
    assert (
        client.post(
            url,
            {
                "action": "validate",
                "attachment": attachment.pk,
                "field": "nome_falecido",
                "value": "X",
            },
        ).status_code
        == 404
    )


def test_extract_sends_an_unreadable_document_to_the_error_branch(
    world, death_certificate, settings, tmp_path, django_capture_on_commit_callbacks
):
    flow = make_flow(world, "extract_document_data")
    _with_certificate(world, flow, death_certificate, ["Um papel qualquer"], settings, tmp_path)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    assert execution.current_step == flow["review"]


def test_extract_blocks_when_extraction_is_turned_off(
    world, death_certificate, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.EXTRACTOR_ENABLED = False
    flow = make_flow(world, "extract_document_data")
    _with_certificate(world, flow, death_certificate, ["CERTIDÃO DE ÓBITO"], settings, tmp_path)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.FAILED  # not the request's fault: no error branch
    assert execution.status == ExecutionStatus.WAITING


# ---------------------------------------------------------- Preencher documento
def test_fill_document_writes_the_auto_and_waits_for_missing_values(
    world, death_certificate, settings, tmp_path, client, django_capture_on_commit_callbacks
):
    from django.template.loader import render_to_string
    from django.urls import reverse

    from apps.requests.models import GeneratedDocument
    from apps.requests.reading import read_version, validate_fields

    flow = make_flow(world, "fill_document")
    flow["auto"].function_config = {"template": "auto_inumacao"}
    flow["auto"].save()
    attachment = _with_certificate(
        world,
        flow,
        death_certificate,
        [
            "CERTIDÃO DE ÓBITO",
            "Nome do falecido: Manuel Joaquim Ferreira",
            "Data do óbito: 12/11/2026",
        ],
        settings,
        tmp_path,
    )
    read_version(attachment.current_version)
    attachment.refresh_from_db()
    validate_fields(
        attachment,
        [("nome_falecido", "Manuel Joaquim Ferreira"), ("data_obito", "12/11/2026")],
        world["actor"],
    )
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.PENDING, task.result
    document = GeneratedDocument.objects.get(task=task)
    assert "certidao_de_obito.nome_falecido" in document.filled
    # The grave's code comes from «Atribuir sepultura»'s form, else is completed by hand.
    assert "assign_grave.sepultura | registo.sepultura" in document.missing
    rows = {row["path"]: row for row in task.result["fields"]}
    assert rows["certidao_de_obito.nome_falecido"]["value"] == "Manuel Joaquim Ferreira"
    assert (
        rows["certidao_de_obito.nome_falecido"]["label"] == "Certidão de óbito › Nome do falecido"
    )

    client.force_login(world["user"])
    url = reverse("requests:task_validate", args=[flow["request"].pk, task.pk])
    response = client.get(url)
    assert response.status_code == 200
    assert reverse("documents:template", args=["auto_inumacao"]) not in response.content.decode()
    assert reverse("requests:generated_preview", args=[document.pk]) in response.content.decode()
    assert reverse("requests:generated", args=[document.pk]) in response.content.decode()
    card = render_to_string("offerings/_generated_document_card.html", {"result": task.result})
    assert reverse("documents:template", args=["auto_inumacao"]) not in card
    assert reverse("requests:generated_preview", args=[document.pk]) in card
    assert reverse("requests:generated", args=[document.pk]) in card
    preview = client.post(
        url, {"action": "preview", "path": ["registo.sepultura"], "value": ["12-B"]}
    ).json()
    assert preview["ok"] and "12-B" in preview["html"]
    missing = [path.split("|")[0].strip() for path in document.missing]  # as the page posts
    client.post(url, {"action": "save", "path": missing, "value": ["x"] * len(missing)})
    document.refresh_from_db()
    assert document.missing == []
    assert client.get(reverse("requests:generated", args=[document.pk])).status_code == 200
    assert client.get(reverse("requests:generated_preview", args=[document.pk])).status_code == 200
    assert client.post(url, {"action": "complete"}).status_code == 302
    execution.refresh_from_db()
    assert execution.current_step == flow["work"]


def test_fill_document_without_a_template_fails(world, django_capture_on_commit_callbacks):
    flow = make_flow(world, "fill_document")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    assert execution.current_step == flow["review"]


def test_template_download_needs_offering_view(world, client, make_user):
    from django.urls import reverse

    url = reverse("documents:template", args=["auto_inumacao"])
    client.force_login(world["user"])
    assert client.get(url).status_code == 200
    assert client.get(reverse("documents:template", args=["nope"])).status_code == 404
    client.force_login(make_user())
    assert client.get(url).status_code == 403


# ------------------------------------------------------------ Criar agendamento
def test_schedule_claim_create_and_confirm_after_it_took_place(
    world, client, django_capture_on_commit_callbacks
):
    from datetime import timedelta

    from django.urls import reverse
    from django.utils import timezone

    from apps.requests.models import Appointment, AppointmentStatus

    flow = make_flow(world, "create_appointment", role=world["exec_role"])
    flow["auto"].function_config = {"title": "Exumação"}
    flow["auto"].save()
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    assert task.status == TaskStatus.PENDING and task.result["title"] == "Exumação"
    url = reverse("requests:task_schedule", args=[flow["request"].pk, task.pk])

    client.force_login(world["user"])  # manager: sees it, but nobody has the task yet
    body = client.get(url).content.decode()
    assert 'value="claim"' not in body  # no claim: whoever of the group schedules takes it
    assert 'value="Exumação"' not in body  # not of the step's group: no form

    task_action(task.pk, world["user"], "assign", assignee_id=world["worker"].pk)
    task.refresh_from_db()
    assert task.assigned_to == world["worker"] and task.status == TaskStatus.ASSIGNED

    client.force_login(world["worker_user"])
    now = timezone.localtime()
    fmt = "%Y-%m-%dT%H:%M"
    response = client.post(
        url,
        {
            "action": "create",
            "title": "Exumação",
            "location": "Cemitério",
            "starts_at": (now - timedelta(hours=2)).strftime(fmt),
            "ends_at": (now - timedelta(hours=1)).strftime(fmt),
            "ext_name": ["Maria Ferreira"],
            "ext_role": ["Família"],
            "ext_email": [""],
            "ext_phone": ["912000000"],
        },
    )
    assert response.status_code == 302, response.content.decode()[:500]
    appointment = Appointment.objects.get(task=task)
    # The creator is not a participant: the manager who approves picks the team.
    names = [p.display_name for p in appointment.participants.all()]
    assert names == ["Maria Ferreira"]
    # It waits for a manager of the service: the step can't be confirmed yet.
    assert appointment.status == AppointmentStatus.PENDING_APPROVAL
    client.post(url, {"action": "complete"})
    execution.refresh_from_db()
    assert execution.current_step == flow["auto"]
    client.force_login(world["user"])  # a manager of the service approves it
    client.post(
        reverse("requests:appointment_action", args=[appointment.pk, "approve"]),
        {"participant": [str(world["worker"].pk)], "next": url},
    )
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.SCHEDULED
    assert {p.display_name for p in appointment.participants.all()} == {
        "Operator",
        "Maria Ferreira",
    }
    assert appointment.approved_by == world["actor"] and appointment.approved_at
    client.force_login(world["worker_user"])
    assert client.post(url, {"action": "complete"}).status_code == 302
    execution.refresh_from_db()
    assert execution.current_step == flow["work"]

    # Restarting the step cancels its appointments, never deletes them.
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, world["user"], "restart")
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.CANCELLED


def test_schedule_refuses_a_future_confirmation_and_strangers(
    world, client, make_user, django_capture_on_commit_callbacks
):
    from datetime import timedelta

    from django.utils import timezone

    from apps.requests.models import Appointment

    flow = make_flow(world, "create_appointment", role=world["role"])
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])
    task_action(task.pk, world["user"], "claim")
    now = timezone.now()
    Appointment.objects.create(
        subject=flow["request"],
        task=task,
        title="Mais tarde",
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=1),
    )
    with pytest.raises(ValidationError):
        complete_validation(task.pk, world["user"])
    from django.urls import reverse

    client.force_login(make_user())
    url = reverse("requests:task_schedule", args=[flow["request"].pk, task.pk])
    assert client.get(url).status_code == 404


# ------------------------------------------------------------------ live refresh
def test_live_refresh_socket_only_for_people_who_see_the_execution(
    world, make_user, django_capture_on_commit_callbacks
):
    from apps.offerings.consumers import can_watch

    check = can_watch.func  # the sync check (its async wrapper closes DB connections)
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    assert check(world["user"], execution.pk)
    assert not check(make_user(), execution.pk)


def test_changes_are_announced_after_commit(world, monkeypatch, django_capture_on_commit_callbacks):
    from apps.offerings import live

    sent = []
    monkeypatch.setattr(live, "_send", sent.append)
    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    assert sent and set(sent) == {execution.pk}


def test_pages_include_the_live_script(world, client, django_capture_on_commit_callbacks):
    from django.urls import reverse

    flow = make_flow(world, "test_ok")
    execution = start(world, flow, django_capture_on_commit_callbacks)
    client.force_login(world["user"])
    for url in (
        reverse("offerings:execution_detail", args=[execution.pk]),
        reverse("requests:detail", args=[flow["request"].pk]),
    ):
        body = client.get(url, follow=True).content.decode()
        assert f"/ws/executions/{execution.pk}/" in body
        assert 'data-live="steps"' in body


# ------------------------------------------------- pause draft kept after an error
def test_a_failed_pause_reopens_the_form_without_a_comment_field(world, client):
    from django.urls import reverse

    flow = make_flow(world, "test_ok", on_error=False)
    flow["auto"].step_type = StepType.TASK
    flow["auto"].function = ""
    flow["auto"].save()
    execution = start_request_execution(flow["request"], world["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, world["user"])
    client.force_login(world["user"])
    page = reverse("offerings:execution_detail", args=[execution.pk])
    client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "pause", "reason": "NOPE", "next": page},
    )
    body = client.get(page, follow=True).content.decode()
    assert "Choose a valid pause reason." in body
    assert 'name="comment"' not in body
    assert 'x-data="{ pausing: true }"' in body  # the pause form reopens
    # A PauseForm drawn with {% form_field %}: the error sits under its field.
    assert '<p class="text-xs text-red-600">Choose a valid pause reason.</p>' in body
    client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "pause", "reason": "SCHEDULED", "next": page},
    )
    body = client.get(page, follow=True).content.decode()
    assert '<p class="text-xs text-red-600">Choose the scheduled date.</p>' in body
    task.refresh_from_db()
    assert task.status == "IN_PROGRESS"  # the form stopped it before task_action


def test_a_pause_waiting_for_a_scheduled_date_needs_a_future_date(world, client):
    """The date becomes an appointment, shown separately on the task and request."""
    from datetime import timedelta

    from django.core.exceptions import ValidationError
    from django.urls import reverse
    from django.utils import timezone

    flow = make_flow(world, "test_ok", on_error=False)
    flow["auto"].step_type = StepType.TASK
    flow["auto"].function = ""
    flow["auto"].save()
    execution = start_request_execution(flow["request"], world["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, world["user"])
    with pytest.raises(ValidationError, match="Choose the scheduled date"):
        task_action(task.pk, world["user"], "pause", reason="SCHEDULED")
    past = timezone.localtime() - timedelta(days=1)
    with pytest.raises(ValidationError, match="cannot be in the past"):
        task_action(
            task.pk,
            world["user"],
            "pause",
            reason="SCHEDULED",
            scheduled_for=past.strftime("%Y-%m-%dT%H:%M"),
        )

    when = (timezone.localtime() + timedelta(days=3)).replace(
        hour=10, minute=30, second=0, microsecond=0
    )
    client.force_login(world["user"])
    request_page = reverse("requests:detail", args=[flow["request"].pk])
    client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {
            "action": "pause",
            "reason": "SCHEDULED",
            "scheduled_for": when.strftime("%Y-%m-%dT%H:%M"),
            "next": request_page,
        },
    )
    task.refresh_from_db()
    assert task.status == "WAITING"
    assert task.current_pause.detail == "SCHEDULED"
    # The date is an appointment of the request (the model shared with incidents, problems, changes).
    from apps.requests.models import Appointment

    appointment = Appointment.of(flow["request"]).get()
    assert appointment.kind == Appointment.Kind.PAUSE and appointment.task == task
    assert timezone.localtime(appointment.starts_at) == when and appointment.ends_at is None
    assert appointment.description == ""
    assert task.pause_appointment == appointment
    body = client.get(request_page).content.decode()
    assert "data-scheduled-dates" in body and "data-pause-info" in body
    status_badge = body.split("data-task-status", 1)[1].split("</span>", 1)[0]
    assert "Waiting" in status_badge and "ring-1 ring-inset" in status_badge
    assert body.index("data-scheduled-dates") < body.index('data-live="log"')
    scheduled_dates = body.split("data-scheduled-dates", 1)[1].split("</section>", 1)[0]
    assert "Process data" not in scheduled_dates
    assert "Edit pause" in body
    from apps.common.templatetags.ui import status_box_button

    assert status_box_button("amber") in body  # «Edit pause»: the status box's solid button
    pause_box = body.split("data-pause-info", 1)[1].split("</div>", 2)[0]
    assert "Edit pause" in pause_box
    assert body.index('id="pause-form-', body.index("data-pause-info")) < body.index(
        'name="action" value="resume"'
    )
    assert "bg-amber-50 px-2 py-0.5" not in body
    assert not task.notes.exists()
    assert 'name="comment"' in body
    assert "required" in body.split('name="comment"', 1)[1].split("</textarea>", 1)[0]
    assert "💬 0" not in body
    assert "No comment." not in body

    updated_when = (when + timedelta(days=2)).replace(minute=0)
    with pytest.raises(ValidationError, match="comment is required"):
        task_action(
            task.pk,
            world["user"],
            "edit_pause",
            reason="SCHEDULED",
            scheduled_for=updated_when.strftime("%Y-%m-%dT%H:%M"),
        )
    task_action(
        task.pk,
        world["user"],
        "edit_pause",
        reason="SCHEDULED",
        comment="The family requested another day.",
        scheduled_for=updated_when.strftime("%Y-%m-%dT%H:%M"),
    )
    task.refresh_from_db()
    appointment.refresh_from_db()
    assert task.current_pause.detail == "SCHEDULED"
    replacement = task.pause_appointment
    assert replacement != appointment
    assert appointment.status == "CANCELLED"
    assert appointment.cancellation_text == "The family requested another day."
    assert timezone.localtime(replacement.starts_at) == updated_when
    assert task.activities.filter(action="pause_edited").count() == 1
    assert task.activities.filter(action="paused").count() == 1
    pause_edit = task.activities.get(action="pause_edited")
    assert pause_edit.pause_reason == "SCHEDULED"
    assert pause_edit.detail == "The family requested another day."
    assert not task.notes.exists()
    edited_body = client.get(request_page).content.decode()
    assert edited_body.count("The family requested another day.") == 2
    assert "Cancellation reason" in edited_body
    execution_log = edited_body.split('id="execution-log"', 1)[1].split("</section>", 1)[0]
    assert "Pause edited" in execution_log
    assert "Waiting for a scheduled date" in execution_log
    assert "SCHEDULED" not in execution_log

    task_action(task.pk, world["user"], "resume")
    task.refresh_from_db()
    assert task.current_pause is None
    assert "data-scheduled-dates" in client.get(request_page).content.decode()  # still listed


def test_the_configured_template_reads_the_registry_layout(db):
    """Name under the title, values under their labels, date split in a table:
    all from the reading template configured in the catalogue, no code."""
    import ocr_service
    from apps.common.demo_step_functions import seed_document_types

    death_certificate = seed_document_types()["certidao_de_obito"]
    assert not death_certificate.has_coded_rules
    pdf = _certificate_pdf(
        [
            "REGISTRO CIVIL DAS PESSOAS NATURAIS",
            "CERTIDAO DE OBITO",
            "MARIA HELENA DE OLIVEIRA COSTA",
            "DATA E HORA DE FALECIMENTO",
            "DIA     MES     ANO     AS 06:45 HORAS",
            "14      08      2024",
            "LOCAL DE FALECIMENTO",
            "HOSPITAL MUNICIPAL SAO LUCAS",
        ]
    )
    report = ocr_service.extract(pdf, "certidao.pdf", death_certificate.extraction_schema())
    # Compared without spaces: OCR may glue the words of tightly set capitals.
    read = {f["name"]: (f["value"] or "").replace(" ", "") for f in report["fields"]}
    values = {k: read[k] for k in ("nome_falecido", "data_obito", "local_obito")}
    assert values == {
        "nome_falecido": "MARIAHELENADEOLIVEIRACOSTA",
        "data_obito": "14/08/2024",
        "local_obito": "HOSPITALMUNICIPALSAOLUCAS",
    }


def test_task_buttons_left_and_restart_right_in_one_row(
    world, client, django_capture_on_commit_callbacks
):
    from django.urls import reverse

    flow = make_flow(world, "test_ok")
    with django_capture_on_commit_callbacks(execute=True):
        execution = start_request_execution(flow["request"], world["actor"])
    client.force_login(world["user"])
    execution.refresh_from_db()
    current = execution.tasks.get(step=execution.current_step, status="PENDING")
    task_action(current.pk, world["user"], "claim")  # «Start» needs somebody holding the task
    body = client.get(
        reverse("offerings:execution_detail", args=[execution.pk]), follow=True
    ).content.decode()
    # The current manual task («Work») has its buttons and «Restart step» in one row.
    row = body.split('value="start"', 1)[1].split("</div>", 1)[0]
    assert 'value="restart"' in row and 'class="ml-auto"' in row
    assert body.count('value="restart"') == execution.tasks.count()  # once per step


# ------------------------------------- start and pause by managers and the group
def _manual_flow(world):
    """Start → work (group: exec_role) → End, the task assigned to the operator."""
    from apps.offerings.models import PauseReason  # noqa: F401

    offering = ServiceOffering.objects.create(
        service=world["service"], name="Manual", status=OfferingStatus.ACTIVE
    )
    start = OfferingStep.objects.create(
        offering=offering, code="start", name="Start", step_type=StepType.START, order=10
    )
    work = OfferingStep.objects.create(
        offering=offering,
        code="work",
        name="Work",
        step_type=StepType.TASK,
        order=20,
        responsible_role=world["exec_role"],
    )
    end = OfferingStep.objects.create(
        offering=offering, code="end", name="End", step_type=StepType.END, order=30
    )
    OfferingTransition.objects.create(offering=offering, from_step=start, to_step=work)
    OfferingTransition.objects.create(offering=offering, from_step=work, to_step=end)
    request = Request.objects.create(
        service=world["service"], offering=offering, title="M", requester=world["actor"]
    )
    execution = start_request_execution(request, world["actor"])
    task = execution.tasks.get()
    task_action(task.pk, world["user"], "assign", assignee_id=world["worker"].pk)
    return task


def test_a_manager_starts_a_task_assigned_to_someone_else(world):
    task = _manual_flow(world)
    start_assigned(task.pk, world["user"])
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert task.assigned_to == world["worker"]  # still the operator's
    started = task.activities.get(action="started")
    assert started.actor == world["actor"]  # who started it is recorded


def test_operators_of_the_group_start_and_pause_a_colleagues_task(
    world, make_user, make_person, make_membership, org_tree
):
    task = _manual_flow(world)
    colleague_user = make_user()
    colleague = make_person(colleague_user, name="Colega")
    make_membership(colleague, org_tree["parish_a"], world["exec_role"])
    ServiceActor.objects.create(service=world["service"], role=world["exec_role"], person=colleague)
    start_assigned(task.pk, colleague_user)
    task_action(task.pk, colleague_user, "pause", reason="VENDOR")
    task.refresh_from_db()
    assert task.status == TaskStatus.WAITING and task.assigned_to == world["worker"]
    task_action(task.pk, colleague_user, "resume")
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS


def test_outsiders_still_cannot_start_or_pause(
    world, make_user, make_person, make_membership, org_tree, make_role
):
    task = _manual_flow(world)
    other_user = make_user()
    other = make_person(other_user, name="De fora")
    make_membership(
        other,
        org_tree["parish_a"],
        make_role(permissions=["service.view", "offering.view", "offering.execute"]),
    )
    with pytest.raises(ValidationError):
        start_assigned(task.pk, other_user)
    start_assigned(task.pk, world["worker_user"])
    with pytest.raises(PermissionDenied):
        task_action(task.pk, other_user, "pause", reason="VENDOR")


def test_the_manager_sees_start_on_a_colleagues_task(world, client):
    from django.urls import reverse

    task = _manual_flow(world)
    client.force_login(world["user"])
    body = client.get(reverse("requests:detail", args=[task.execution.subject_id])).content.decode()
    assert 'value="start"' in body


def test_an_activity_needs_no_pause_reason(world):
    """Only pause activities carry a reason; the others (and rows written by a worker
    still running the previous release) leave it empty (NULL)."""
    from apps.offerings.models import TaskActivity

    flow = make_flow(world, "test_ok", on_error=False)
    execution = start_request_execution(flow["request"], world["actor"])
    task = execution.tasks.first()
    assert not task.activities.exclude(pause_reason__isnull=True).exists()
    bare = TaskActivity.objects.create(task=task, action="function_succeeded")
    bare.refresh_from_db()
    assert bare.pause_reason is None and bare.detail == ""
    assert bare.detail_label == ""


def test_a_pause_date_is_rescheduled_through_the_appointment_menu(world, client):
    """The pause owns its date: «Reschedule» there is the pause's own edit."""
    from datetime import timedelta

    from django.urls import reverse
    from django.utils import timezone

    from apps.requests.models import Appointment

    flow = make_flow(world, "test_ok", on_error=False)
    flow["auto"].step_type = StepType.TASK
    flow["auto"].function = ""
    flow["auto"].save()
    execution = start_request_execution(flow["request"], world["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, world["user"])
    when = (timezone.localtime() + timedelta(days=3)).replace(
        hour=10, minute=30, second=0, microsecond=0
    )
    task_action(
        task.pk,
        world["user"],
        "pause",
        reason="SCHEDULED",
        scheduled_for=when.strftime("%Y-%m-%dT%H:%M"),
    )
    task.refresh_from_db()
    old = task.pause_appointment
    page = reverse("requests:detail", args=[flow["request"].pk])

    client.force_login(world["user"])
    body = client.get(page).content.decode()
    assert f"/appointments/{old.pk}/reschedule/" in body
    for other in ("start", "stop", "edit", "cancel"):  # the pause decides the rest
        assert f"/appointments/{old.pk}/{other}/" not in body

    later = when + timedelta(days=2)
    response = client.post(
        reverse("requests:appointment_action", args=[old.pk, "reschedule"]),
        {
            "starts_at": later.strftime("%Y-%m-%dT%H:%M"),
            "reason": "Obras no cemitério",
            "next": page,
        },
    )
    assert response.status_code == 302 and response.url == page
    task.refresh_from_db()
    old.refresh_from_db()
    new = task.pause_appointment
    assert task.status == "WAITING" and new.pk != old.pk
    assert timezone.localtime(new.starts_at) == later
    assert old.status == "CANCELLED" and old.cancellation_text == "Obras no cemitério"
    assert task.activities.get(action="pause_edited").detail == "Obras no cemitério"
    assert Appointment.of(flow["request"]).filter(status="SCHEDULED").count() == 1

    # Once the task is not paused any more, nothing is left to change.
    task_action(task.pk, world["user"], "resume")
    assert f"/appointments/{new.pk}/reschedule/" not in client.get(page).content.decode()


# ------------------------------------------------------- the preview frame's fallbacks
def _generated_document(world):
    from apps.requests.models import GeneratedDocument

    flow = make_flow(world, "test_ok", on_error=False)
    document = GeneratedDocument.objects.create(
        request=flow["request"],
        template="auto",
        name="Auto de inumação.docx",
        missing=[],
    )
    return flow, document


def test_the_preview_frame_explains_when_the_document_is_gone(world, client):
    from django.urls import reverse

    client.force_login(world["user"])
    response = client.get(reverse("requests:generated_preview", args=[987654]))
    body = response.content.decode()
    assert response.status_code == 404  # still the right status
    assert "data-preview-unavailable" in body and "Preview not available" in body
    assert "does not exist any more, or you cannot see it" in body
    assert "<h1>Not Found</h1>" not in body  # not the bare error page
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"  # it is shown in a frame


def test_the_preview_frame_explains_a_missing_file_and_names_the_document(world, client):
    from django.core.files.base import ContentFile
    from django.urls import reverse

    flow, document = _generated_document(world)  # no file was ever stored
    client.force_login(world["user"])
    response = client.get(reverse("requests:generated_preview", args=[document.pk]))
    body = response.content.decode()
    assert response.status_code == 404
    assert "no longer stored" in body and "Restart the step" in body
    assert "Auto de inumação.docx" in body

    document.file.save("auto.docx", ContentFile(b"x"), save=True)
    document.file.storage.delete(document.file.name)  # the file vanished from disk
    response = client.get(reverse("requests:generated_preview", args=[document.pk]))
    assert response.status_code == 404 and "no longer stored" in response.content.decode()


def test_the_preview_frame_explains_a_document_that_cannot_be_shown(world, client):
    from django.core.files.base import ContentFile
    from django.urls import reverse

    flow, document = _generated_document(world)
    document.file.save("broken.docx", ContentFile(b"this is not a Word file"), save=True)
    client.force_login(world["user"])
    response = client.get(reverse("requests:generated_preview", args=[document.pk]))
    body = response.content.decode()
    assert response.status_code == 422
    assert "could not be shown as a page" in body and "still download it" in body
    document.file.storage.delete(document.file.name)


def test_somebody_who_cannot_see_the_request_learns_nothing(world, client, make_user):
    from django.urls import reverse

    flow, document = _generated_document(world)
    client.force_login(make_user("nobody"))
    response = client.get(reverse("requests:generated_preview", args=[document.pk]))
    assert response.status_code == 404
    assert "does not exist any more, or you cannot see it" in response.content.decode()
    assert "Auto de inumação" not in response.content.decode()  # not even its name


def test_every_function_card_extends_the_shared_card():
    """Each step function draws its result with its own template built on
    offerings/functions/_card.html (status box, title, solid button, body)."""
    from pathlib import Path

    from django.template.loader import get_template

    from apps.offerings.functions import StepFunction, function_choices, get_function

    for code, _label in function_choices():
        template = get_template(get_function(code).card_template)  # exists
        source = Path(template.origin.name).read_text()
        assert '{% extends "offerings/functions/_card.html" %}' in source, code
    assert StepFunction.card_template == "offerings/functions/_default.html"
