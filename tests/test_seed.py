"""The demo seed must leave every Service Manager able to work on their services.

Regression: service managers used to be seeded as ServiceActors only, with no
OrganizationMembership, so they had no permissions at all.
"""

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from apps.common.mixins import user_has_any_permission, visible_services
from apps.organizations.models import OrganizationMembership
from apps.requests.models import Request

pytestmark = pytest.mark.django_db


@pytest.fixture
def seeded(db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    call_command("seed_rbac", verbosity=0)
    call_command("seed_default_data", verbosity=0)


def _user(username):
    return get_user_model().objects.get(username=username)


def _visible_service_names(username):
    return set(visible_services(_user(username)).values_list("name", flat=True))


def test_seed_is_idempotent(seeded):
    before = OrganizationMembership.objects.count()
    call_command("seed_default_data", verbosity=0)
    assert OrganizationMembership.objects.count() == before


def test_optional_cemetery_productivity_seed_is_complete_and_idempotent(seeded):
    from datetime import timedelta

    from django.contrib.contenttypes.models import ContentType
    from django.core.management.base import CommandError
    from django.db.models import F
    from django.utils import timezone

    from apps.common.management.commands.seed_cemetery_productivity import (
        MARKER,
        three_months_before,
    )
    from apps.offerings.execution import eligible_people
    from apps.offerings.models import ExecutionStatus, OfferingExecution, StepType, TaskStatus
    from apps.offerings.productivity import offering_detail, offering_totals, period_start
    from apps.offerings.request_link import request_status

    before = Request.objects.count()
    call_command("seed_cemetery_productivity", verbosity=0)
    requests = Request.objects.filter(description__startswith=MARKER)
    assert requests.count() == 24
    assert Request.objects.count() == before + 24
    executions = OfferingExecution.objects.filter(
        subject_type=ContentType.objects.get_for_model(Request),
        subject_id__in=requests.values("pk"),
    ).select_related("offering", "current_step")
    assert executions.count() == 24
    assert executions.filter(status=ExecutionStatus.COMPLETED).count() == 12
    assert executions.filter(status=ExecutionStatus.WAITING).count() == 6
    assert executions.filter(status=ExecutionStatus.RUNNING).count() == 6
    assert set(executions.values_list("offering__name", flat=True)) == {
        "Limpar cemitério",
        "Realizar um funeral",
        "Realizar transladação",
    }
    preparations = executions.filter(
        offering__name="Realizar um funeral",
        tasks__step__code="prepare",
        tasks__status=TaskStatus.DONE,
    )
    assert preparations.exists()
    assert all(
        task.completed_at - task.started_at > timedelta(days=2)
        for execution in preparations
        for task in execution.tasks.filter(step__code="prepare", status=TaskStatus.DONE)
    )
    today = timezone.localdate()
    now = timezone.now()
    totals = list(offering_totals(executions, period_start("90", now), now))
    assert sum(row["started"] for row in totals) > 20
    assert all(
        row["completed"] and row["running"] and row["waiting"] and row["failed"] for row in totals
    )
    tasks, timeline = offering_detail(executions, period_start("90", now), now)
    assert len(tasks) >= 4
    assert sum(day["started"] for day in timeline) == sum(row["started"] for row in totals)
    overdue = executions.filter(
        tasks__status=TaskStatus.DONE,
        tasks__deadline__isnull=False,
        tasks__completed_at__gt=F("tasks__deadline"),
    ).distinct()
    assert overdue.count() >= 6
    assert set(overdue.values_list("offering__name", flat=True)) == {
        "Limpar cemitério",
        "Realizar um funeral",
        "Realizar transladação",
    }
    for execution in executions:
        assert (
            three_months_before(today) <= timezone.localtime(execution.started_at).date() <= today
        )
        assert execution.started_at <= now
        assert (
            execution.completed_at is None or execution.started_at <= execution.completed_at <= now
        )
        assert execution.subject.status == request_status(execution)
        assert execution.subject.form_data
        if execution.offering.name != "Limpar cemitério":
            attachment = execution.subject.attachments.get()
            assert attachment.file.read().startswith(b"%PDF-")
        for task in execution.tasks.select_related(
            "step__offering__service",
            "step__service_offering__service",
            "step__responsible_role",
            "assigned_to",
        ):
            assert task.started_at <= now
            assert task.completed_at is None or task.started_at <= task.completed_at <= now
            assert not task.activities.filter(created_at__gt=now).exists()
            if task.step.step_type == StepType.NOTIFY:
                assert task.notifications.get().read_at is not None
                continue
            assert task.assigned_to in eligible_people(task.step)
            assert task.activities.filter(action="created").exists()
            if task.status == TaskStatus.DONE:
                assert task.activities.filter(action="completed").exists()
    edited = requests.first()
    edited.title = "Alterado pelo utilizador"
    edited.save(update_fields=["title"])
    call_command("seed_cemetery_productivity", verbosity=0)
    edited.refresh_from_db()
    assert edited.title == "Alterado pelo utilizador"
    assert requests.count() == 24
    assert executions.count() == 24
    edited.description = f"{MARKER}alterado]"
    edited.save(update_fields=["description"])
    with pytest.raises(CommandError, match="incomplete or altered"):
        call_command("seed_cemetery_productivity", verbosity=0)
    assert requests.count() == 24
    assert executions.count() == 24


def test_reduce_legacy_cemetery_productivity_preserves_selected_executions(seeded, monkeypatch):
    from django.contrib.contenttypes.models import ContentType
    from django.core.management.base import CommandError
    from django.db.models import F

    from apps.common.management.commands import seed_cemetery_productivity as seed
    from apps.offerings.models import ExecutionNote, OfferingExecution, TaskStatus

    monkeypatch.setattr(seed, "DEMO_COUNT", 100)
    call_command("seed_cemetery_productivity", verbosity=0)
    monkeypatch.setattr(seed, "DEMO_COUNT", 24)
    requests = Request.objects.filter(description__startswith=seed.MARKER)
    request_type = ContentType.objects.get_for_model(Request)
    last = requests.get(description=seed.marker(100))
    execution = OfferingExecution.objects.get(subject_type=request_type, subject_id=last.pk)
    note = ExecutionNote.objects.create(execution=execution, body="Preserve me")
    kept_ids = set(
        requests.filter(
            description__in={seed.marker(i) for i in seed.retained_legacy_indices()}
        ).values_list("pk", flat=True)
    )
    with pytest.raises(CommandError, match="reduce-legacy"):
        call_command("seed_cemetery_productivity", verbosity=0)
    call_command("seed_cemetery_productivity", "--reduce-legacy", verbosity=0)
    assert set(requests.values_list("pk", flat=True)) == kept_ids
    assert ExecutionNote.objects.filter(pk=note.pk, execution=execution).exists()
    executions = OfferingExecution.objects.filter(
        subject_type=request_type, subject_id__in=kept_ids
    )
    assert executions.count() == 24
    assert (
        executions.filter(
            tasks__status=TaskStatus.DONE,
            tasks__completed_at__gt=F("tasks__deadline"),
        )
        .distinct()
        .count()
        >= 6
    )
    call_command("seed_cemetery_productivity", verbosity=0)
    assert requests.count() == 24


def test_seeded_superuser_can_navigate_without_operational_participation(seeded, client):
    from django.urls import reverse

    from apps.incidents.views import IncidentCreateForm
    from apps.offerings.execution import eligible_people
    from apps.offerings.models import OfferingStep
    from apps.services.views import ServiceCreateForm

    admin = _user("admin")
    person = admin.person
    assert admin.is_superuser and admin.is_active
    assert not person.active
    assert not person.memberships.exists()
    assert not person.service_actor_links.exists()

    grouped_step = OfferingStep.objects.filter(
        offering__service__name="Cemitérios", responsible_role__isnull=False
    ).first()
    assert grouped_step is not None
    assert person not in eligible_people(grouped_step)
    ungrouped_step = grouped_step
    ungrouped_step.responsible_role = None
    assert person not in eligible_people(ungrouped_step)
    assert (
        not IncidentCreateForm(user=admin)
        .fields["assigned_to"]
        .queryset.filter(pk=person.pk)
        .exists()
    )
    assert (
        not ServiceCreateForm(user=admin)
        .fields["service_manager"]
        .queryset.filter(pk=person.pk)
        .exists()
    )

    client.force_login(admin)
    for url_name in ("dashboard", "services:index", "requests:index", "offerings:tasks"):
        assert client.get(reverse(url_name)).status_code == 200
    call_command("seed_default_data", verbosity=0)
    person.refresh_from_db()
    assert not person.active
    assert not person.memberships.exists()


def test_seed_preserves_existing_superuser_participation_settings(seeded):
    from apps.access.models import Role
    from apps.organizations.models import Organization

    person = _user("admin").person
    person.active = True
    person.save(update_fields=["active"])
    membership = OrganizationMembership.objects.create(
        person=person,
        organization=Organization.objects.get(code="torres-vedras"),
        role=Role.objects.get(code="OPERATOR"),
    )
    call_command("seed_default_data", verbosity=0)
    person.refresh_from_db()
    membership.refresh_from_db()
    assert person.active
    assert membership.active
    assert person.memberships.count() == 1


def test_seed_does_not_duplicate_executions_after_time_changes(seeded, monkeypatch):
    from datetime import timedelta

    from apps.common.management.commands import seed_default_data
    from apps.offerings.models import OfferingExecution

    before = OfferingExecution.objects.count(), Request.objects.count()
    monkeypatch.setattr(seed_default_data, "NOW", seed_default_data.NOW + timedelta(days=1))
    call_command("seed_default_data", verbosity=0)
    assert (OfferingExecution.objects.count(), Request.objects.count()) == before


def test_seed_with_versioned_offering_preserves_draft(seeded):
    from apps.offerings.models import ServiceOffering

    offering = ServiceOffering.objects.get(name="Limpar cemitério", version=1)
    draft = offering.new_version()
    before = list(draft.steps.values_list("pk", "name", "service_offering_id"))
    call_command("seed_default_data", verbosity=0)
    assert list(draft.steps.values_list("pk", "name", "service_offering_id")) == before


def test_seed_cemetery_request_answers_are_complete_and_do_not_overwrite_user_data(seeded, client):
    from django.contrib.contenttypes.models import ContentType

    from apps.offerings.models import OfferingExecution
    from apps.offerings.request_form import answers_form_for

    executions = OfferingExecution.objects.filter(
        offering__service__name="Cemitérios",
        subject_type=ContentType.objects.get_for_model(Request),
    ).select_related("offering")
    assert executions.count() == 6
    requests = [execution.subject for execution in executions]
    for request in requests:
        form = answers_form_for(request.offering)
        for field in request.offering.form_fields.all():
            assert field.key in request.form_data
            if field.field_type == "FILE":
                attachment = request.attachments.get(field_key=field.key)
                assert request.form_data[field.key]["attachment"] == attachment.pk
                assert attachment.original_name == "exemplo-demonstracao.pdf"
                with attachment.file.open("rb") as file:
                    content = file.read()
                assert content.startswith(b"%PDF-")
                assert "demonstração. Sem valor legal" in _pdf_text(content)
                assert attachment.size == len(content)
        assert form.specs
    funeral = next(
        request for request in requests if request.offering.name == "Realizar um funeral"
    )
    client.force_login(_user("p.lopes"))
    attachment = funeral.attachments.get()
    response = client.get(f"/requests/attachments/{attachment.pk}/")
    assert response.status_code == 200
    assert "demonstração. Sem valor legal" in _pdf_text(b"".join(response.streaming_content))
    original = {request.pk: request.form_data for request in requests}
    first = requests[0]
    first.form_data["user-edit"] = "preserved"
    first.save(update_fields=["form_data"])
    call_command("seed_default_data", verbosity=0)
    for request in requests:
        request.refresh_from_db()
        if request.pk == first.pk:
            assert request.form_data["user-edit"] == "preserved"
        else:
            assert request.form_data == original[request.pk]
        assert request.attachments.count() <= 1


def test_every_service_manager_has_a_scoped_membership(seeded):
    from apps.services.models import ServiceActor

    actors = ServiceActor.objects.filter(role__code="SERVICE_MANAGER", active=True)
    assert actors.exists()
    for actor in actors.select_related("service", "person"):
        assert OrganizationMembership.objects.filter(
            person=actor.person,
            organization=actor.service.organization,
            role__code__startswith="SERVICE_MANAGER_",
            active=True,
        ).exists(), f"{actor.person} has no membership for {actor.service.name}"


def test_p_lopes_manages_matacaes_cemeteries(seeded):
    membership = OrganizationMembership.objects.get(
        person__user__username="p.lopes", role__code="SERVICE_MANAGER_CEMETERIES"
    )
    assert membership.organization.name == "Santa Maria, São Pedro e Matacães"
    assert "Cemitérios" in _visible_service_names("p.lopes")


def test_cemeteries_has_active_operators_with_execution_access(seeded):
    from apps.access.models import Role
    from apps.offerings.execution import eligible_people
    from apps.offerings.models import OfferingStep, StepType
    from apps.services.models import Service, ServiceActor

    cemetery = Service.objects.get(
        name="Cemitérios", organization__name="Santa Maria, São Pedro e Matacães"
    )
    operator_role = Role.objects.get(code="OPERATOR")
    operator_usernames = {"p.nunes", "a.santos", "c.oliveira"}

    actors = ServiceActor.objects.filter(
        service=cemetery, role=operator_role, active=True, person__user__is_active=True
    ).select_related("person__user")
    assert {actor.person.user.username for actor in actors} == operator_usernames

    memberships = OrganizationMembership.objects.filter(
        person__user__username__in=operator_usernames,
        organization=cemetery.organization,
        role=operator_role,
        active=True,
    )
    assert {membership.person.user.username for membership in memberships} == operator_usernames

    task_step = OfferingStep.objects.filter(
        offering__service=cemetery,
        responsible_role=operator_role,
        step_type=StepType.TASK,
        service_offering__isnull=True,
    ).first()
    assert task_step is not None
    assert operator_usernames <= {person.user.username for person in eligible_people(task_step)}

    prepare = OfferingStep.objects.get(offering__name="Realizar um funeral", code="prepare")
    clean = OfferingStep.objects.get(offering__name="Limpar cemitério", code="clean")
    assert {person.user.username for person in eligible_people(prepare)} == {"a.santos"}
    assert {person.user.username for person in eligible_people(clean)} == {"c.oliveira"}


def test_operators_create_requests_only_for_their_services(seeded, client):
    from django.urls import reverse

    from apps.services.models import Service

    parish = "Santa Maria, São Pedro e Matacães"
    expected = {
        "a.santos": {"Cemitérios", "Espaço Público, Infraestruturas e Edifícios"},
        "c.oliveira": {"Cemitérios", "Limpeza Urbana e Espaços Verdes"},
    }
    for username, services in expected.items():
        user = _user(username)
        creatable = Service.objects.visible_to(user, "request.create")
        assert set(creatable.values_list("name", flat=True)) == services
        # The org-wide OPERATOR membership still lets them view every parish request.
        viewable = Service.objects.visible_to(user, "request.view")
        assert viewable.filter(organization__name=parish).count() > len(services)

        client.force_login(user)
        form = client.get(reverse("requests:create")).context["form"]
        assert set(form.fields["service"].queryset.values_list("name", flat=True)) == services

    assert OrganizationMembership.objects.filter(
        person__user__username="a.santos", role__code="OPERATOR_CEMETERIES", active=True
    ).exists()


def test_seeded_cemetery_executions_are_visible_consistent_and_idempotent(seeded, client):
    from apps.offerings.execution import eligible_people
    from apps.offerings.models import (
        ExecutionStatus,
        OfferingExecution,
        TaskActivity,
        TaskStatus,
    )
    from apps.people.models import PersonType

    executions = OfferingExecution.objects.filter(
        offering__service__name="Cemitérios",
        offering__service__organization__name="Santa Maria, São Pedro e Matacães",
    ).select_related("offering", "current_step", "created_by")
    assert executions.count() == 6
    assert set(executions.values_list("offering__name", flat=True)) == {
        "Limpar cemitério",
        "Realizar um funeral",
        "Realizar transladação",
    }
    assert set(executions.values_list("status", flat=True)) == {
        ExecutionStatus.RUNNING,
        ExecutionStatus.WAITING,
        ExecutionStatus.COMPLETED,
    }
    ids = set(executions.values_list("pk", flat=True))
    completed_steps = {
        "Limpar cemitério": ["plan", "clean", "verify"],
        "Realizar um funeral": ["validate", "assign_grave", "prepare", "burial", "register"],
        "Realizar transladação": [
            "validate",
            "approve",
            "schedule",
            "exhume",
            "transport",
            "register",
        ],
    }
    for execution in executions:
        assert execution.created_by.user.username == "p.lopes"
        assert (execution.completed_at is not None) == (
            execution.status == ExecutionStatus.COMPLETED
        )
        tasks = list(execution.tasks.select_related("step", "assigned_to").order_by("step__order"))
        assert tasks
        for task in tasks:
            assert task.assigned_to in eligible_people(task.step)
            assert task.step.offering == execution.offering
            assert (task.completed_at is not None) == (task.status == TaskStatus.DONE)
            activities = list(task.activities.select_related("actor").order_by("created_at", "pk"))
            assert activities[0].action == "created"
            assert activities[0].actor.full_name == "Sistema"
            assert activities[0].actor.person_type == PersonType.SYSTEM
            assert activities[0].actor.user is None
            assert all(activity.actor == task.assigned_to for activity in activities[1:])
        if execution.status == ExecutionStatus.COMPLETED:
            assert all(task.status == TaskStatus.DONE for task in tasks)
            assert [task.step.code for task in tasks] == completed_steps[execution.offering.name]
            assert all(
                list(task.activities.values_list("action", flat=True))
                == ["created", "assigned", "started", "completed"]
                for task in tasks
            )
        else:
            current_task = next(task for task in tasks if task.step == execution.current_step)
            assert current_task.status in (TaskStatus.IN_PROGRESS, TaskStatus.FAILED)
            assert list(current_task.activities.values_list("action", flat=True)) == [
                "created",
                "assigned",
                "started",
            ]
            assert [task.step.code for task in tasks if task.status == TaskStatus.DONE] == {
                "Limpar cemitério": ["plan"],
                "Realizar um funeral": ["validate"],
                "Realizar transladação": ["validate"],
            }[execution.offering.name]

    client.force_login(_user("p.lopes"))
    # Each execution opens on its request's page.
    assert all(
        client.get(f"/service-offerings/executions/{pk}/", follow=True).status_code == 200
        for pk in ids
    )
    detail = client.get(
        f"/service-offerings/executions/{executions.filter(status=ExecutionStatus.COMPLETED).first().pk}/",
        follow=True,
    ).content.decode()
    assert "Sistema" in detail

    first = executions.filter(status=ExecutionStatus.RUNNING).first()
    created_activity = first.tasks.get(step=first.current_step).activities.get(action="created")
    created_activity.actor = first.created_by
    created_activity.save(update_fields=["actor"])
    first.status = ExecutionStatus.WAITING
    first.save(update_fields=["status"])
    call_command("seed_default_data", verbosity=0)
    assert set(executions.values_list("pk", flat=True)) == ids
    first.refresh_from_db()
    assert first.status == ExecutionStatus.WAITING
    created_activity.refresh_from_db()
    assert created_activity.actor.full_name == "Sistema"
    assert sum(execution.tasks.count() for execution in executions) == 20
    assert TaskActivity.objects.filter(task__execution__in=executions).count() == 77


def test_seed_does_not_restore_tasks_after_execution_moves_to_another_step(seeded):
    from apps.offerings.execution import _enter
    from apps.offerings.models import ExecutionStatus, OfferingExecution, TaskStatus

    execution = OfferingExecution.objects.get(
        offering__service__name="Cemitérios",
        offering__name="Realizar transladação",
        status=ExecutionStatus.WAITING,
    )
    step = execution.offering.steps.get(code="transport")  # a manual step
    execution.tasks.all().delete()
    _enter(execution, step, execution.created_by)
    task = execution.tasks.get()
    assert task.status == TaskStatus.PENDING

    call_command("seed_default_data", verbosity=0)

    execution.refresh_from_db()
    assert execution.current_step == step
    assert execution.status == ExecutionStatus.RUNNING
    assert list(execution.tasks.values_list("pk", flat=True)) == [task.pk]
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    assert list(task.activities.values_list("action", flat=True)) == ["created"]


def test_service_manager_reach_is_limited_to_managed_services(seeded):
    user = _user("a.duarte")
    assert user_has_any_permission(user, ("request.view",))
    assert user_has_any_permission(user, ("offering.view",))

    names = _visible_service_names("a.duarte")
    assert "Waste Management" in names
    assert "Water Supply" not in names

    visible = Request.objects.visible_to(user, "request.view")
    assert visible.exists()
    assert not visible.exclude(service__name__in=names).exists()


def _main_path(offering):
    """Step names from Início to Fim following the SUCCESS transitions."""
    from apps.offerings.builder import steps_queryset
    from apps.offerings.models import StepType

    steps = list(steps_queryset(offering))
    current, names, seen = steps[0], [], set()
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        names.append(current.name)
        if current.step_type == StepType.END:
            break
        current = current.next_step
    return names


@pytest.mark.parametrize(
    "name, path",
    [
        (
            "Limpar cemitério",
            ["Início", "Planear limpeza", "Executar limpeza", "Verificar limpeza", "Fim"],
        ),
        (
            "Realizar um funeral",
            [
                "Início",
                "Validar documentação",
                "Atribuir sepultura",
                "Preparar sepultura",
                "Realizar inumação",
                "Registar inumação",
                "Fim",
            ],
        ),
        (
            "Realizar transladação",
            [
                "Início",
                "Validar requerimento",
                "Aprovar transladação",
                "Agendar exumação",
                "Realizar exumação",
                "Transportar restos mortais",
                "Registar transladação",
                "Fim",
            ],
        ),
    ],
)
def test_cemeteries_default_offerings(seeded, name, path):
    from apps.offerings.models import OfferingStatus, ServiceOffering, StepType

    offering = ServiceOffering.objects.get(service__name="Cemitérios", name=name)
    assert offering.status == OfferingStatus.ACTIVE
    assert offering.created_by.user.username == "p.lopes"
    steps = list(offering.steps.order_by("order"))
    assert steps[0].step_type == StepType.START
    assert steps[-1].step_type == StepType.END
    assert _main_path(offering) == path


def test_funeral_has_no_notification_step(seeded):
    """The requester is told by the request's status notification, not by a step."""
    from apps.offerings.models import OfferingStep, StepType

    funeral = OfferingStep.objects.filter(offering__name="Realizar um funeral")
    assert not funeral.filter(step_type=StepType.NOTIFY).exists()
    assert not funeral.filter(code="notify_missing_docs").exists()
    assert not funeral.get(code="validate").outgoing.filter(outcome="FAILURE").exists()
    assert [step.order for step in funeral.order_by("order")] == [10, 20, 30, 40, 50, 60, 70]


def test_reseeding_removes_the_obsolete_notification_step(seeded):
    from apps.common.demo_step_functions import apply_step_functions
    from apps.offerings.models import OfferingStep, OfferingTransition, StepType, TransitionOutcome
    from apps.services.models import Service

    service = Service.objects.get(name="Cemitérios")
    validate = OfferingStep.objects.get(offering__name="Realizar um funeral", code="validate")
    end = OfferingStep.objects.get(offering__name="Realizar um funeral", code="end")
    old = OfferingStep.objects.create(
        offering=validate.offering,
        code="notify_missing_docs",
        name="Notificar requerente",
        step_type=StepType.NOTIFY,
        order=65,
        message="x",
    )
    OfferingTransition.objects.create(
        offering=validate.offering,
        from_step=validate,
        to_step=old,
        outcome=TransitionOutcome.FAILURE,
    )
    OfferingTransition.objects.create(
        offering=validate.offering,
        from_step=old,
        to_step=end,
        outcome=TransitionOutcome.SUCCESS,
    )
    apply_step_functions(service)
    assert not OfferingStep.objects.filter(pk=old.pk).exists()
    assert not validate.outgoing.filter(outcome=TransitionOutcome.FAILURE).exists()


def test_every_seeded_offering_is_publishable(seeded):
    from apps.offerings.builder import validate_offering_graph
    from apps.offerings.models import ServiceOffering, StepType, TransitionOutcome

    for offering in ServiceOffering.objects.all():
        validate_offering_graph(offering)  # raises if a step is unreachable/stuck
        for step in offering.steps.exclude(step_type=StepType.END):
            assert step.outgoing.filter(outcome=TransitionOutcome.SUCCESS).count() == 1, (
                offering.name,
                step.name,
            )


def test_every_seeded_request_has_a_typed_offering_of_its_service(seeded):
    from django.contrib.contenttypes.models import ContentType

    from apps.offerings.models import OfferingExecution, ServiceOffering

    assert not ServiceOffering.objects.filter(offering_type__isnull=True).exists()
    request_type = ContentType.objects.get_for_model(Request)
    executions = OfferingExecution.objects.filter(subject_type=request_type)
    assert executions.count() == Request.objects.count()
    assert not OfferingExecution.objects.filter(subject_type__isnull=True).exists()
    for req in Request.objects.select_related("offering"):
        assert req.offering is not None, req.title
        assert req.offering.service_id == req.service_id, req.title
        assert executions.filter(subject_id=req.pk, offering=req.offering).count() == 1


def test_cemetery_steps_handed_to_other_parish_services(seeded):
    from apps.offerings.models import OfferingStep

    clean = OfferingStep.objects.get(offering__name="Limpar cemitério", code="clean")
    assert clean.service_offering.name == "Limpeza de espaço público"
    assert clean.service_offering.service.name == "Limpeza Urbana e Espaços Verdes"

    prepare = OfferingStep.objects.get(offering__name="Realizar um funeral", code="prepare")
    assert prepare.service_offering.name == "Manutenção de espaço público"
    assert prepare.service_offering.service.name == "Espaço Público, Infraestruturas e Edifícios"

    plan = OfferingStep.objects.get(offering__name="Limpar cemitério", code="plan")
    assert plan.service_offering is None
    assert plan.effective_service.name == "Cemitérios"


def test_cemetery_cleaning_is_on_request_and_monthly(seeded):
    from datetime import date

    from apps.offerings.models import ServiceOffering

    cleaning = ServiceOffering.objects.get(name="Limpar cemitério")
    assert cleaning.on_request and cleaning.on_schedule
    assert cleaning.recurrence_frequency == "MONTHLY" and cleaning.recurrence_month_day == 1
    assert cleaning.recurrence_interval == 1
    assert cleaning.recurrence_start == date(2026, 12, 1)
    assert cleaning.recurrence_end is None
    assert cleaning.next_occurrences(1, after=date(2026, 11, 12)) == [date(2026, 12, 1)]


def test_funeral_total_sla_counts_the_external_step(seeded):
    from apps.offerings.models import OfferingStep, ServiceOffering

    maintenance = ServiceOffering.objects.get(name="Manutenção de espaço público")
    prepare = OfferingStep.objects.get(offering__name="Realizar um funeral", code="prepare")
    assert prepare.is_external and prepare.responsible_role.code == "OPERATOR"
    assert prepare.sla_minutes == maintenance.sla_minutes == 2880  # 1d triage + 1d verify
    funeral = ServiceOffering.objects.get(name="Realizar um funeral")
    # validate 4h + assign 4h + prepare 2d + burial 0 + register 1d
    assert funeral.sla_minutes == 240 + 240 + 2880 + 0 + 1440
    assert all(o.sla_minutes is not None for o in ServiceOffering.objects.all())


def test_seeded_funeral_preparation_average_exceeds_its_two_day_sla(seeded):
    from datetime import timedelta

    from apps.offerings.models import ServiceOffering
    from apps.offerings.step_duration import add_step_averages

    offering = ServiceOffering.objects.get(name="Realizar um funeral", version=1)
    prepare = offering.steps.get(code="prepare")
    add_step_averages([prepare], offering)
    assert prepare.sla_minutes == 2 * 24 * 60
    assert prepare.average_duration > timedelta(days=2)


def test_every_seeded_offering_has_its_sla_and_service_slas_remain(seeded):
    from apps.metrics.models import SLA
    from apps.offerings.models import ServiceOffering

    for offering in ServiceOffering.objects.all():
        sla = SLA.objects.get(offering=offering)
        assert sla.target_minutes == offering.sla_minutes and sla.active
    # The service-level SLAs on Waste Management are still seeded.
    assert SLA.objects.filter(offering__isnull=True, service__name="Waste Management").count() == 2


def test_demo_citizen_lives_in_matacaes_and_can_use_the_portal(seeded, client):
    from django.urls import reverse

    user = _user("joana.ribeiro@example.pt")
    person = user.person
    assert person.person_type == "CITIZEN"
    assert person.home_organization.name == "Santa Maria, São Pedro e Matacães"
    assert not person.memberships.exists()
    assert client.login(username=user.username, password="cidadao123")
    body = client.get(reverse("citizen:home")).content.decode()
    assert "Santa Maria, São Pedro e Matacães" in body
    call_command("seed_default_data", verbosity=0)  # idempotent
    assert get_user_model().objects.filter(username=user.username).count() == 1


def test_parish_services_have_requestable_offerings_with_forms(seeded):
    from apps.offerings.models import OfferingStatus, ServiceOffering

    for service_name in (
        "Serviços Gerais",
        "Serviços Educativos",
        "Serviços Sociais e Associativismo",
    ):
        offerings = ServiceOffering.objects.filter(
            service__name=service_name, status=OfferingStatus.ACTIVE, on_request=True
        )
        assert offerings.count() >= 3, service_name
        for offering in offerings:
            assert offering.form_fields.exists(), offering.name
            assert offering.steps.filter(step_type="START").count() == 1


def test_demo_citizens_have_requests_visible_in_the_portal(seeded, client):
    from django.urls import reverse

    from apps.offerings.models import OfferingExecution

    citizen_requests = Request.objects.filter(requester__person_type="CITIZEN")
    assert citizen_requests.count() == 11
    assert citizen_requests.filter(attachments__isnull=False).exists()
    for request in citizen_requests:
        assert OfferingExecution.objects.filter(subject_id=request.pk).exists()

    assert client.login(username="sofia.carvalho@example.pt", password="cidadao123")
    body = client.get(reverse("citizen:requests"), {"state": "all"}).content.decode()
    assert "Transporte para a EB São Pedro" in body
    assert "Licença do Bobi" not in body  # António's
    request = citizen_requests.get(title="Transporte para a EB São Pedro")
    detail = client.get(reverse("citizen:request_detail", args=[request.pk])).content.decode()
    assert "Falta a declaração de matrícula atualizada." in detail

    call_command("seed_default_data", verbosity=0)  # idempotent
    assert Request.objects.filter(requester__person_type="CITIZEN").count() == 11


def _pdf_text(content):
    import pymupdf

    return "".join(page.get_text() for page in pymupdf.open(stream=content, filetype="pdf"))
