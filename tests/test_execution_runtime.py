from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from io import StringIO
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from apps.access.models import GrantScope, GrantScopeType, Permission, Role, RolePermission
from apps.notifications.models import Notification
from apps.offerings.execution import eligible_people, start_request_execution, task_action
from apps.offerings.models import (
    ExecutionNote,
    ExecutionStatus,
    OfferingExecution,
    OfferingStatus,
    OfferingStep,
    OfferingTask,
    OfferingTransition,
    PauseReason,
    ServiceOffering,
    StepType,
    TaskStatus,
    TransitionOutcome,
)
from apps.offerings.selectors import actionable_tasks
from apps.people.models import PersonType
from apps.requests.models import Request, RequestComment, RequestStatus
from apps.services.models import ServiceActor

pytestmark = pytest.mark.django_db


def start_assigned(task_id, user):
    """Start a task the way the rule demands: somebody eligible holds it first."""
    task = OfferingTask.objects.get(pk=task_id)
    if task.assigned_to_id is None and task.status == TaskStatus.PENDING:
        task_action(task_id, user, "claim")
    task_action(task_id, user, "start")


@pytest.fixture
def flow(make_user, make_person, make_role, make_membership, org_tree, make_service):
    user = make_user()
    actor = make_person(user, name="Worker")
    role = make_role(
        permissions=["service.view", "offering.view", "offering.execute", "offering.manage"]
    )
    make_membership(actor, org_tree["parish_a"], role)
    service = make_service(org_tree["parish_a"], "Cemetery")
    ServiceActor.objects.create(service=service, role=role, person=actor)
    offering = ServiceOffering.objects.create(
        service=service, name="Funeral", status=OfferingStatus.ACTIVE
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
        sla_minutes=60,
    )
    notify = OfferingStep.objects.create(
        offering=offering,
        code="notify",
        name="Notify",
        step_type=StepType.NOTIFY,
        order=30,
        message="Your request is ready.",
    )
    end = OfferingStep.objects.create(
        offering=offering, code="end", name="End", step_type=StepType.END, order=40
    )
    for source, target in [(start, work), (work, notify), (notify, end)]:
        OfferingTransition.objects.create(offering=offering, from_step=source, to_step=target)
    request = Request.objects.create(
        service=service, offering=offering, title="Example", requester=actor
    )
    return locals()


def test_request_status_follows_failure_retry_and_terminal_states(flow):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "fail")
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.FAILED
    task_action(task.pk, flow["user"], "retry")
    flow["request"].refresh_from_db()
    # The retried step has a new task nobody has started yet.
    assert flow["request"].status == RequestStatus.PENDING
    retried = execution.tasks.order_by("-pk").first()
    start_assigned(retried.pk, flow["user"])
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.IN_PROGRESS
    task_action(retried.pk, flow["user"], "pause", reason="VENDOR")
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.WAITING
    task_action(retried.pk, flow["user"], "resume")
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.IN_PROGRESS
    for execution_status, request_status in (
        (ExecutionStatus.PENDING, RequestStatus.NEW),
        (ExecutionStatus.FAILED, RequestStatus.FAILED),
        (ExecutionStatus.CANCELLED, RequestStatus.CANCELLED),
        (ExecutionStatus.COMPLETED, RequestStatus.DONE),
    ):
        execution.status = execution_status
        execution.save(update_fields=["status"])
        flow["request"].refresh_from_db()
        assert flow["request"].status == request_status


def test_offering_productivity_periods_versions_statuses_and_assignees(
    flow, client, make_person, make_user
):
    from django.utils.timezone import localtime

    from apps.offerings.productivity import offering_detail, offering_totals, period_start

    now = timezone.now()
    offering = flow["offering"]
    v2 = ServiceOffering.objects.create(
        service=flow["service"], name=offering.name, version=2, status=OfferingStatus.ACTIVE
    )
    old = OfferingExecution.objects.create(
        offering=offering,
        started_at=now - timedelta(days=20),
        completed_at=now - timedelta(days=1),
        status=ExecutionStatus.COMPLETED,
    )
    running = OfferingExecution.objects.create(
        offering=v2, started_at=now - timedelta(days=1), status=ExecutionStatus.RUNNING
    )
    waiting = OfferingExecution.objects.create(
        offering=offering,
        started_at=now - timedelta(days=2),
        status=ExecutionStatus.WAITING,
        current_step=flow["work"],
    )
    blocked = OfferingExecution.objects.create(
        offering=offering,
        started_at=now - timedelta(days=2),
        status=ExecutionStatus.WAITING,
        current_step=flow["work"],
    )
    OfferingTask.objects.create(execution=blocked, step=flow["work"], status=TaskStatus.FAILED)
    OfferingExecution.objects.create(
        offering=offering, started_at=now - timedelta(days=20), status=ExecutionStatus.RUNNING
    )
    worker = make_person(make_user(), name="Assignee")
    OfferingTask.objects.create(
        execution=old,
        step=flow["work"],
        status=TaskStatus.DONE,
        assigned_to=worker,
        completed_at=now - timedelta(hours=2),
    )
    old.tasks.get().activities.create(actor=flow["actor"], action="completed")
    OfferingTask.objects.create(
        execution=running,
        step=flow["work"],
        status=TaskStatus.DONE,
        completed_at=now - timedelta(hours=3),
    )
    OfferingTask.objects.create(
        execution=waiting,
        step=flow["notify"],
        status=TaskStatus.DONE,
        assigned_to=worker,
        completed_at=now - timedelta(hours=1),
    )
    executions = OfferingExecution.objects.filter(offering__service=flow["service"])
    row = offering_totals(executions, period_start("7", now), now).get()
    assert {k: row[k] for k in ("started", "completed", "running", "waiting", "failed")} == {
        "started": 3,
        "completed": 1,
        "running": 1,
        "waiting": 1,
        "failed": 1,
    }
    people, timeline = offering_detail(executions, period_start("7", now), now)
    assert {(p["assigned_to__full_name"], p["total"]) for p in people} == {
        ("Assignee", 1),
        (None, 1),
    }
    assert sum(day["started"] for day in timeline) == 3
    assert sum(day["completed"] for day in timeline) == 1
    assert all(day["day"] <= localtime(now).date() for day in timeline)
    assert offering_totals(executions, period_start("30", now), now).get()["started"] == 5


def test_offering_step_eligible_people_table_pagination_and_scope(
    flow, client, make_user, make_person, make_role, make_membership, make_service, org_tree
):
    service = make_service(org_tree["parish_b"], "Delegated")
    delegated = ServiceOffering.objects.create(service=service, name="Delegated offering")
    role = make_role(permissions=["offering.execute"])
    step = flow["work"]
    step.service_offering = delegated
    step.responsible_role = role
    step.save(update_fields=["service_offering", "responsible_role"])
    workers = []
    for i in range(12):
        person = make_person(make_user(), name=f"Worker {i:02d}")
        make_membership(person, org_tree["parish_b"], role)
        ServiceActor.objects.create(service=service, role=role, person=person)
        workers.append(person)
    outsider = make_person(make_user(), name="Not eligible")
    make_membership(outsider, org_tree["parish_a"], role)
    disabled = make_person(make_user(), name="Inactive")
    make_membership(disabled, org_tree["parish_b"], role)
    disabled.active = False
    disabled.save(update_fields=["active"])
    execution = OfferingExecution.objects.create(offering=flow["offering"])
    start = timezone.now() - timedelta(hours=8)
    for worker, hours in ((workers[0], 5), (workers[0], 1), (workers[10], 2)):
        task = OfferingTask.objects.create(
            execution=execution,
            step=step,
            assigned_to=worker,
            title="Completed",
            status=TaskStatus.DONE,
            started_at=start,
            completed_at=start + timedelta(hours=hours),
        )
        if hours == 5:
            for action, offset in (("paused", 1), ("resumed", 2), ("paused", 3), ("resumed", 4)):
                event = task.activities.create(action=action)
                type(event).objects.filter(pk=event.pk).update(
                    created_at=start + timedelta(hours=offset)
                )
    OfferingTask.objects.create(
        execution=execution,
        step=step,
        assigned_to=workers[0],
        title="Missing timestamps",
        status=TaskStatus.DONE,
    )
    invalid = OfferingTask.objects.create(
        execution=execution,
        step=step,
        assigned_to=workers[0],
        title="Invalid history",
        status=TaskStatus.DONE,
        started_at=start,
        completed_at=start + timedelta(hours=6),
    )
    event = invalid.activities.create(action="paused")
    type(event).objects.filter(pk=event.pk).update(created_at=start + timedelta(hours=1))
    OfferingTask.objects.create(
        execution=execution,
        step=step,
        assigned_to=workers[0],
        title="Running",
        status=TaskStatus.IN_PROGRESS,
        started_at=start,
    )
    other_version = ServiceOffering.objects.create(
        service=flow["service"], name=flow["offering"].name, version=2
    )
    other_step = OfferingStep.objects.create(
        offering=other_version, code=step.code, name="Other version", order=1
    )
    other_execution = OfferingExecution.objects.create(offering=other_version)
    OfferingTask.objects.create(
        execution=other_execution,
        step=other_step,
        assigned_to=workers[0],
        status=TaskStatus.DONE,
        started_at=start,
        completed_at=start + timedelta(hours=8),
    )

    client.force_login(flow["user"])
    url = reverse("offerings:detail", args=[flow["offering"].pk])
    response = client.get(url, {"step": step.pk})
    assert response.status_code == 200
    assert response.context["selected_step"] == step
    assert response.context["actors_context"]["paginator"].count == 12
    body = response.content.decode()
    assert "Eligible people · Work" in body
    assert "Worker 00" in body and "Worker 09" in body
    assert f'href="{reverse("people:detail", args=[workers[0].pk])}"' in body
    assert f"?step={step.pk}&person={workers[0].pk}" in body
    assert f"?step={step.pk}&person={workers[0].pk}&order=elapsed" in body
    assert 'id="person-tasks-panel"' in body
    # A second click on the same name or average closes the panel (matching keys).
    assert f'data-panel-key="{workers[0].pk}-recent"' in body
    assert f'data-panel-key="{workers[0].pk}-elapsed"' in body
    alice = response.context["actors_context"]["object_list"][0]
    assert alice.average_sample_count == 2
    task_history = client.get(alice.task_history_url)
    assert task_history.status_code == 200
    # The history link lists every completed task for this step and version
    # (not only the samples behind the averages); running tasks and other
    # versions stay out.
    assert {task.title for task in task_history.context["object_list"]} == {
        "Completed",
        "Missing timestamps",
        "Invalid history",
    }
    assert task_history.context["paginator"].count == 4
    assert all(task.status == TaskStatus.DONE for task in task_history.context["object_list"])
    assert alice.average_duration == timedelta(hours=2)
    assert alice.average_elapsed_duration == timedelta(hours=3)
    assert alice.average_pause_duration == timedelta(hours=1)
    empty_person = response.context["actors_context"]["object_list"][1]
    assert empty_person.average_sample_count == 0
    assert empty_person.average_duration is None
    assert all(
        header in body
        for header in (
            "Tasks",
            "Average active time",
            "Average elapsed time",
            "Average paused time",
        )
    )
    first_row = body.split(">Worker 00</a>", 1)[1].split("</tr>", 1)[0]
    assert all(value in first_row for value in ("2", "2h 0m 0s", "3h 0m 0s", "1h 0m 0s"))
    assert ">Completed tasks</" not in body
    assert ">4</td>" not in first_row
    empty_row = body.split(">Worker 01</a>", 1)[1].split("</tr>", 1)[0]
    assert empty_row.count("—") == 3
    assert "Worker 10" not in body and "Not eligible" not in body and "Inactive" not in body
    assert reverse("people:detail", args=[flow["actor"].pk]) not in body

    def person_tasks(**params):
        response = client.get(
            url, {"step": step.pk, "person": workers[0].pk, **params}, HTTP_HX_REQUEST="true"
        )
        assert response.status_code == 200
        return [task.title for task in response.context["tasks"]]

    # Clicking the name lists the latest tasks (any status, at most five).
    assert person_tasks() == [
        "Running",
        "Invalid history",
        "Missing timestamps",
        "Completed",
        "Completed",
    ]
    # Clicking an average lists the measured tasks, longest first.
    longest = client.get(
        url,
        {"step": step.pk, "person": workers[0].pk, "order": "elapsed"},
        HTTP_HX_REQUEST="true",
    ).context["tasks"]
    assert [task.elapsed_duration for task in longest] == [
        timedelta(hours=5),
        timedelta(hours=1),
    ]
    assert [task.paused_duration for task in longest] == [timedelta(hours=2), timedelta()]
    assert person_tasks(order="paused") == ["Completed", "Completed"]
    full_page = client.get(url, {"step": step.pk, "person": workers[0].pk}).content.decode()
    assert "Latest tasks · Worker 00" in full_page
    assert f'data-panel-key="{workers[0].pk}-recent">' in full_page
    for params in ({"order": "slowest"}, {"person": "x"}, {"person": flow["actor"].pk}):
        assert (
            client.get(
                url, {"step": step.pk, "person": workers[0].pk, **params}, HTTP_HX_REQUEST="true"
            ).status_code
            == 404
        )
    assert "Page 1 of 2" in body
    assert f"page=2&step={step.pk}" in body
    second_page = client.get(url, {"step": step.pk, "page": 2})
    assert second_page.context["actors_context"]["page_obj"].number == 2
    assert "Worker 10" in second_page.content.decode()
    page_worker = second_page.context["actors_context"]["object_list"][0]
    assert page_worker.average_sample_count == 1
    assert client.get(page_worker.task_history_url).context["paginator"].count == 1
    assert page_worker.average_duration == timedelta(hours=2)
    assert page_worker.average_pause_duration == timedelta()
    partial = client.get(url, {"step": step.pk, "page": 2}, HTTP_HX_REQUEST="true")
    assert partial.status_code == 200
    assert "<html" not in partial.content.decode()
    assert "Worker 10" in partial.content.decode() and "Worker 11" in partial.content.decode()
    assert "2h 0m 0s" in partial.content.decode()
    assert "Page 2 of 2" in partial.content.decode()
    translated = client.get(url, {"step": step.pk}, HTTP_ACCEPT_LANGUAGE="pt").content.decode()
    assert "Tarefas com tempos" not in translated
    assert response.context["actors_context"]["config"].columns[1].key == "average_sample_count"
    from django.utils.translation import override

    with override("pt"):
        assert str(response.context["actors_context"]["config"].columns[1].label) == "Tarefas"
    assert "A contagem e as médias usam tarefas concluídas com tempos válidos" in translated
    assert 'id="eligible_actors-wrap"' in partial.content.decode()
    assert (
        "Automatic steps do not have eligible executors."
        in client.get(url, {"step": flow["start"].pk}, HTTP_HX_REQUEST="true").content.decode()
    )
    foreign_step = OfferingStep.objects.create(
        offering=delegated, code="other", name="Other", order=1
    )
    for invalid in ("abc", "-1", "999999999999999999999999", str(foreign_step.pk)):
        assert client.get(url, {"step": invalid}, HTTP_HX_REQUEST="true").status_code == 404


def test_offering_productivity_period_boundaries_and_future_records(flow):
    from datetime import UTC, datetime

    from apps.offerings.productivity import offering_totals, period_start

    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    for started in (
        datetime(2026, 11, 6, 23, 59, tzinfo=UTC),
        datetime(2026, 11, 7, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 13, 12, 1, tzinfo=UTC),
    ):
        OfferingExecution.objects.create(
            offering=flow["offering"], started_at=started, status=ExecutionStatus.RUNNING
        )
    executions = OfferingExecution.objects.filter(offering=flow["offering"])
    with timezone.override("UTC"):
        for period, count in (("7", 1), ("30", 2), ("90", 2), ("year", 2)):
            assert (
                offering_totals(executions, period_start(period, now), now).get()["started"]
                == count
            )


def test_offering_productivity_view_removed(flow, client):
    client.force_login(flow["user"])
    assert client.get("/service-offerings/productivity/").status_code == 404
    assert "Offering productivity" not in client.get(reverse("offerings:index")).content.decode()
    detail = client.get(reverse("offerings:detail", args=[flow["offering"].pk])).content.decode()
    assert "Offering productivity" not in detail


def test_pause_and_resume_preserve_task_history_and_request_state(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    start_assigned(task.pk, flow["user"])
    task.refresh_from_db()
    started, deadline = task.started_at, task.deadline
    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])
    action_url = reverse("offerings:task_action", args=[task.pk])
    body = client.get(url).content.decode()
    assert 'value="pause"' in body and "Waiting for vendor" in body
    badge = body.split("data-task-status", 1)[1].split("</span>", 1)[0]
    assert "In Progress" in badge and "bg-blue-50" in badge  # the status is a badge
    assert body.index('name="action" value="complete"') < body.index('id="pause-form-')
    assert (
        client.post(
            action_url,
            {
                "action": "pause",
                "reason": PauseReason.VENDOR,
                "next": url,
            },
        ).url
        == url
    )
    task.refresh_from_db()
    execution.refresh_from_db()
    flow["request"].refresh_from_db()
    assert task.status == TaskStatus.WAITING
    assert execution.status == ExecutionStatus.WAITING
    assert flow["request"].status == RequestStatus.WAITING
    assert task.started_at == started and task.deadline == deadline
    assert task.completed_at is None
    assert task.activities.get(action="paused").detail == PauseReason.VENDOR
    assert not execution.notes.exists()
    assert actionable_tasks(flow["user"]).filter(pk=task.pk).exists()
    body = client.get(url).content.decode()
    assert "Waiting for vendor" in body
    header = body.split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert ">Waiting</span>" in header and "Assigned to: Worker" in header
    assert 'value="resume"' in body and 'value="complete"' in body
    call_command("backfill_execution_tasks", verbosity=0)
    assert execution.tasks.count() == 1
    assert client.post(action_url, {"action": "resume", "next": url}).url == url
    task.refresh_from_db()
    execution.refresh_from_db()
    flow["request"].refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert task.started_at == started and task.deadline == deadline
    assert execution.status == ExecutionStatus.RUNNING
    assert flow["request"].status == RequestStatus.IN_PROGRESS
    task_action(task.pk, flow["user"], "pause", reason=PauseReason.VENDOR)
    task_action(task.pk, flow["user"], "resume")
    assert list(
        task.activities.filter(action__in=["paused", "resumed"]).values_list("action", flat=True)
    ) == ["paused", "resumed", "paused", "resumed"]
    task_action(task.pk, flow["user"], "complete")
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "invalid",
        PauseReason.COMMENT,
    ],
)
def test_pause_rejects_invalid_input_without_side_effects(flow, reason):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    with pytest.raises(ValidationError):
        task_action(task.pk, flow["user"], "pause", reason=reason)
    task.refresh_from_db()
    execution.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert execution.status == ExecutionStatus.RUNNING
    assert not task.activities.filter(action="paused").exists()
    assert not execution.notes.exists()


def test_paused_task_can_be_finished_without_resuming_first(flow):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "pause", reason=PauseReason.VENDOR)

    task_action(task.pk, flow["user"], "complete")

    task.refresh_from_db()
    execution.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert list(task.activities.values_list("action", flat=True)) == [
        "created",
        "assigned",
        "started",
        "paused",
        "resumed",
        "completed",
    ]
    assert execution.status == ExecutionStatus.COMPLETED


def test_pause_permissions_for_assignee_and_manager(
    flow, make_user, make_person, make_role, make_membership, client
):
    executor_role = make_role(permissions=["service.view", "offering.view", "offering.execute"])
    worker = make_person(make_user(), name="Assignee")
    other = make_person(make_user(), name="Other worker")
    for person in (worker, other):
        make_membership(person, flow["org_tree"]["parish_a"], executor_role)
    # Operators of the step's group may pause a colleague's task: keep «other» outside
    # the group by giving the step a role only the assignee holds.
    group_role = make_role()
    flow["work"].responsible_role = group_role
    flow["work"].save(update_fields=["responsible_role"])
    ServiceActor.objects.create(service=flow["service"], role=group_role, person=worker)
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=worker.pk)
    start_assigned(task.pk, worker.user)
    with pytest.raises(PermissionDenied):
        task_action(task.pk, other.user, "pause", reason=PauseReason.APPROVAL)
    client.force_login(other.user)
    assert (
        "Pause task"
        not in client.get(
            reverse("offerings:execution_detail", args=[execution.pk]), follow=True
        ).content.decode()
    )
    task_action(task.pk, worker.user, "pause", reason=PauseReason.APPROVAL)
    with pytest.raises(PermissionDenied):
        task_action(task.pk, other.user, "resume")
    task_action(task.pk, worker.user, "resume")
    task_action(task.pk, flow["user"], "pause", reason=PauseReason.REQUESTER)
    task_action(task.pk, flow["user"], "resume")


def test_pause_visible_to_delegated_assignee_and_manager_without_execute(
    flow, make_user, make_person, make_role, make_membership, client
):
    worker = make_person(make_user(), name="Worker only")
    manager = make_person(make_user(), name="Manager only")
    for person, permission in ((worker, "offering.execute"), (manager, "offering.manage")):
        role = make_role(permissions=["service.view", permission])
        make_membership(person, flow["org_tree"]["parish_a"], role)
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=worker.pk)
    start_assigned(task.pk, worker.user)
    task_action(task.pk, manager.user, "pause", reason=PauseReason.APPROVAL)
    client.force_login(worker.user)
    response = client.get(reverse("offerings:execution_detail", args=[execution.pk]))
    assert response.status_code == 200
    assert b'value="resume"' in response.content
    task_action(task.pk, worker.user, "resume")
    task_action(task.pk, worker.user, "pause", reason=PauseReason.VENDOR)
    task_action(task.pk, manager.user, "resume")


def test_cannot_start_a_second_execution_for_request(flow):
    start_request_execution(flow["request"], flow["actor"])
    with pytest.raises(ValidationError, match="already has an execution"):
        start_request_execution(flow["request"], flow["actor"])


def test_rebuild_requests_preserves_executions_tasks_and_other_subjects(flow):
    from apps.incidents.models import Incident
    from apps.offerings.request_link import attach_missing_requests

    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    RequestComment.objects.create(request=flow["request"], body="Old demo")
    incident = Incident.objects.create(service=flow["service"], title="Keep incident")
    other = OfferingExecution.objects.create(offering=flow["offering"], subject=incident)
    unattached = OfferingExecution.objects.create(
        offering=flow["offering"], created_by=flow["actor"], status=ExecutionStatus.COMPLETED
    )
    with pytest.raises(CommandError):
        call_command("rebuild_execution_requests")
    call_command("rebuild_execution_requests", confirm_delete_all_requests=True, verbosity=0)
    execution.refresh_from_db()
    other.refresh_from_db()
    unattached.refresh_from_db()
    assert not Request.objects.filter(pk=flow["request"].pk).exists()
    assert not RequestComment.objects.exists()
    assert execution.tasks.filter(pk=task.pk).exists()
    assert execution.subject.offering == flow["offering"]
    assert execution.subject.requester == flow["actor"]
    assert execution.subject.status == RequestStatus.PENDING  # nobody has started its task yet
    assert unattached.subject.status == RequestStatus.DONE
    assert other.subject == incident
    assert Incident.objects.filter(pk=incident.pk).exists()
    before = Request.objects.count()
    attach_missing_requests()
    assert Request.objects.count() == before


def test_request_and_execution_detail_links_respect_permissions(flow, client):
    client.force_login(flow["user"])
    request_url = reverse("requests:detail", args=[flow["request"].pk])
    no_execution = client.get(request_url).content.decode()
    assert 'class="space-y-6 xl:w-[calc((100%-1.5rem)/2)]"' in no_execution
    execution = start_request_execution(flow["request"], flow["actor"])
    execution_url = reverse("offerings:execution_detail", args=[execution.pk])
    with_execution = client.get(request_url).content.decode()
    # The execution is shown on the request page: it does not link to itself.
    assert execution_url not in with_execution
    assert f"#{execution.pk}" in with_execution
    assert "grid items-start gap-6 xl:grid-cols-2" in with_execution
    assert 'class="space-y-6 xl:w-[calc((100%-1.5rem)/2)]"' not in with_execution
    # Whoever sees the request is taken there from the execution's URL.
    assert client.get(execution_url).url == request_url


def test_request_detail_shows_execution_final_deadline_when_available(flow, client):
    from django.utils.formats import date_format

    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])
    assert "Final deadline" not in client.get(url).content.decode()

    execution = start_request_execution(flow["request"], flow["actor"])
    response = client.get(url)
    deadline = execution.started_at + timedelta(hours=1)
    assert response.context["final_deadline"] == deadline
    header = response.content.decode().split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert "Final deadline" in header
    assert date_format(timezone.localtime(deadline), "SHORT_DATETIME_FORMAT") in header
    execution_response = client.get(
        reverse("offerings:execution_detail", args=[execution.pk]), follow=True
    )
    assert execution_response.context["final_deadline"] == deadline
    assert "Prazo final" in client.get(url, HTTP_ACCEPT_LANGUAGE="pt").content.decode()

    flow["work"].sla_minutes = None
    flow["work"].save(update_fields=["sla_minutes"])
    response = client.get(url)
    assert response.context["final_deadline"] is None
    assert "Final deadline" not in response.content.decode()
    flow["work"].sla_minutes = 60
    flow["work"].save(update_fields=["sla_minutes"])
    execution.started_at = None
    execution.save(update_fields=["started_at"])
    assert "Final deadline" not in client.get(url).content.decode()


def test_end_step_shows_completed_execution_elapsed_average_and_complete_sla(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    client.force_login(flow["user"])
    urls = (
        reverse("offerings:execution_detail", args=[execution.pk]),
        reverse("requests:detail", args=[flow["request"].pk]),
    )

    def end_section(url, **extra):
        body = client.get(url, follow=True, **extra).content.decode()
        return body.split(">End</p>", 1)[1].split("</li>", 1)[0]

    assert "Average elapsed time: —" in end_section(urls[0])
    assert "Total SLA: 1h" in end_section(urls[0])

    start = timezone.now() - timedelta(days=2)
    for hours in (2, 6):
        OfferingExecution.objects.create(
            offering=flow["offering"],
            status=ExecutionStatus.COMPLETED,
            started_at=start,
            completed_at=start + timedelta(hours=hours),
        )
    for status, started, completed in (
        (ExecutionStatus.COMPLETED, None, start),
        (ExecutionStatus.COMPLETED, start, start - timedelta(hours=1)),
        (ExecutionStatus.RUNNING, start, start + timedelta(hours=20)),
    ):
        OfferingExecution.objects.create(
            offering=flow["offering"], status=status, started_at=started, completed_at=completed
        )
    other_version = ServiceOffering.objects.create(
        service=flow["service"], name=flow["offering"].name, version=2
    )
    OfferingExecution.objects.create(
        offering=other_version,
        status=ExecutionStatus.COMPLETED,
        started_at=start,
        completed_at=start + timedelta(hours=100),
    )
    for url in urls:
        section = end_section(url)
        assert "Average elapsed time: 4h 0m 0s" in section
        assert "Total SLA: 1h" in section
        pt_body = client.get(url, HTTP_ACCEPT_LANGUAGE="pt", follow=True).content.decode()
        assert "Tempo médio decorrido: 4h 0m 0s" in pt_body
        assert "SLA total: 1h" in pt_body

    flow["work"].sla_minutes = 0
    flow["work"].save(update_fields=["sla_minutes"])
    assert "Total SLA: 0min" in end_section(urls[0])
    flow["work"].sla_minutes = None
    flow["work"].save(update_fields=["sla_minutes"])
    assert "Total SLA: —" in end_section(urls[0])
    flow["work"].sla_minutes = 60
    flow["work"].save(update_fields=["sla_minutes"])
    OfferingTransition.objects.filter(from_step=flow["notify"]).delete()
    assert "Total SLA: —" in end_section(urls[0])


def test_only_requester_in_request_header_links_to_person(flow, client):
    from apps.people.models import get_system_person

    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    ExecutionNote.objects.create(
        execution=execution, task=task, author=flow["user"], body="A linked comment"
    )
    RequestComment.objects.create(
        request=flow["request"], author=flow["actor"], body="A historical comment"
    )
    client.force_login(flow["user"])
    person_url = reverse("people:detail", args=[flow["actor"].pk])
    system_url = reverse("people:detail", args=[get_system_person().pk])
    assert client.get(person_url).status_code == 200
    body = client.get(reverse("requests:detail", args=[flow["request"].pk])).content.decode()
    header, rest = body.split("</dl>", 1)
    assert (
        f'<a href="{person_url}" class="font-medium text-indigo-600 '
        'hover:text-indigo-800">Worker</a>'
    ) in header
    assert f'href="{person_url}"' not in rest
    assert f'href="{system_url}"' not in body
    body = client.get(reverse("offerings:execution_detail", args=[execution.pk])).content.decode()
    assert f'href="{person_url}"' not in body
    assert f'href="{system_url}"' not in body
    flow["actor"].deleted_at = timezone.now()
    flow["actor"].save(update_fields=["deleted_at"])
    flow["user"].is_superuser = True
    flow["user"].save(update_fields=["is_superuser"])
    response = client.get(reverse("requests:detail", args=[flow["request"].pk]))
    assert response.status_code == 200
    assert f'href="{person_url}"' not in response.content.decode()
    assert "Worker" in response.content.decode()


def test_request_detail_shows_steps_and_allows_current_task_action(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])
    body = client.get(url).content.decode()
    assert ">Work</p>" in body
    assert "Current step" in body
    header = body.split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert "Current step</dt>" in header
    assert ">Work " in header
    assert ">Pending</span>" in header
    assert "Assigned to: Unassigned" in header
    assert f'name="next" value="{url}"' in body
    # Nobody holds it yet: there is no «Start», and starting is refused.
    assert 'value="start"' not in body
    client.post(
        reverse("offerings:task_action", args=[task.pk]), {"action": "start", "next": url}
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "assign", "assignee": flow["actor"].pk, "next": url},
    )
    assert 'value="start"' in client.get(url).content.decode()
    response = client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "start", "next": url},
    )
    assert response.status_code == 302 and response.url == url
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    body = client.get(url).content.decode()
    assert 'value="complete"' in body
    header = body.split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert ">In Progress</span>" in header
    client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "complete", "next": url},
    )
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.DONE
    body = client.get(url).content.decode()
    assert ">End</p>" in body
    header = body.split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert ">End</dd>" in header


def test_request_current_step_summary_uses_latest_active_visit(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    first = execution.tasks.get()
    OfferingTask.objects.create(
        execution=execution,
        step=flow["work"],
        title="Latest visit",
        status=TaskStatus.ASSIGNED,
        assigned_to=flow["actor"],
    )
    client.force_login(flow["user"])
    response = client.get(reverse("requests:detail", args=[flow["request"].pk]))
    header = response.content.decode().split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert first.status == TaskStatus.PENDING
    assert ">Assigned</span>" in header and "Assigned to: Worker" in header


def test_request_execution_log_displays_activities_and_posts_notes(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])
    body = client.get(url).content.decode()
    assert 'id="execution-log"' in body
    assert "Task history records" in body
    assert "Created" in body.split('id="execution-log"', 1)[1]
    assert ">Timeline</h2>" not in body
    response = client.post(url, {"kind": "COMMENT", "body": "  A request note <script>  "})
    assert response.status_code == 302 and response.url == f"{url}#execution-log"
    note = execution.notes.get()
    assert note.body == "A request note <script>"
    assert note.kind == ExecutionNote.Kind.COMMENT
    assert note.task == task and note.author == flow["user"]
    body = client.get(url).content.decode()
    assert "A request note &lt;script&gt;" in body
    assert (
        "A request note &lt;script&gt;"
        in client.get(
            reverse("offerings:execution_detail", args=[execution.pk]), follow=True
        ).content.decode()
    )


def test_request_execution_log_keeps_existing_request_comments(flow, client):
    start_request_execution(flow["request"], flow["actor"])
    RequestComment.objects.create(request=flow["request"], body="Existing request comment")
    client.force_login(flow["user"])
    body = client.get(reverse("requests:detail", args=[flow["request"].pk])).content.decode()
    assert 'id="execution-log"' in body
    assert "Existing request comment" in body
    log = body.split('id="execution-log"', 1)[1]
    assert "Comments" in log
    assert ">Timeline</h2>" not in body


def test_execution_log_shows_all_entry_types_newest_first(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    activity = task.activities.get(action="created")
    note = ExecutionNote.objects.create(
        execution=execution, task=task, author=flow["user"], body="Recent note"
    )
    comment = RequestComment.objects.create(
        request=flow["request"], author=flow["actor"], body="Old request comment"
    )
    now = timezone.now()
    type(activity).objects.filter(pk=activity.pk).update(created_at=now - timedelta(minutes=2))
    ExecutionNote.objects.filter(pk=note.pk).update(created_at=now - timedelta(minutes=1))
    RequestComment.objects.filter(pk=comment.pk).update(created_at=now - timedelta(minutes=3))

    client.force_login(flow["user"])
    for url in (
        reverse("requests:detail", args=[flow["request"].pk]),
        reverse("offerings:execution_detail", args=[execution.pk]),
    ):
        response = client.get(url, follow=True)  # the execution's URL leads to the request
        assert response.status_code == 200
        entries = response.context["log_entries"]
        assert [(type(entry), entry.pk) for entry in entries] == [
            (ExecutionNote, note.pk),
            (type(activity), activity.pk),
            (RequestComment, comment.pk),
        ]
        log = response.content.decode().split('id="execution-log"', 1)[1]
        assert log.index("Recent note") < log.index("Created") < log.index("Old request comment")
        assert log.count('bg-blue-50 text-blue-700 ring-blue-600/20">Comments</span>') == 2
        assert 'ring-zinc-500/20">System</span>' not in log  # the actor's name is enough
        assert 'bg-zinc-100 text-zinc-600 ring-zinc-500/20">Created</span>' in log


@pytest.mark.parametrize("body", ["", "  ", "x" * 4001])
def test_request_execution_log_rejects_invalid_notes(flow, client, body):
    execution = start_request_execution(flow["request"], flow["actor"])
    client.force_login(flow["user"])
    response = client.post(
        reverse("requests:detail", args=[flow["request"].pk]),
        {"kind": "COMMENT", "body": body},
    )
    assert response.status_code == 400
    assert response.context["note_form"].errors["body"]
    assert not execution.notes.exists()


def test_request_without_visible_execution_cannot_post_note(flow, client, make_user, make_person):
    execution = start_request_execution(flow["request"], flow["actor"])
    viewer = make_user()
    person = make_person(viewer)
    flow["request"].requester = person
    flow["request"].save(update_fields=["requester"])
    person.active = False
    person.save(update_fields=["active"])
    client.force_login(viewer)
    assert (
        client.post(
            reverse("requests:detail", args=[flow["request"].pk]),
            {"kind": "COMMENT", "body": "No"},
        ).status_code
        == 404
    )
    assert not execution.notes.exists()


def test_request_view_permission_alone_does_not_expose_execution_log(
    flow, client, make_user, make_person, make_role, make_membership
):
    execution = start_request_execution(flow["request"], flow["actor"])
    viewer = make_user()
    role = make_role(permissions=["request.view"])
    make_membership(make_person(viewer), flow["org_tree"]["parish_a"], role)
    client.force_login(viewer)
    url = reverse("requests:detail", args=[flow["request"].pk])
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert 'id="execution-log"' not in body
    header = body.split('<dl class="grid gap-x-8', 1)[1].split("</dl>", 1)[0]
    assert "Current step</dt>" in header and ">—</dd>" in header
    assert ">Work</dd>" not in header
    assert "Final deadline" not in header
    assert client.post(url, {"kind": "COMMENT", "body": "No access"}).status_code == 404
    assert not execution.notes.exists()


def test_incident_detail_shows_existing_execution_steps_and_actions(flow, client):
    from apps.incidents.models import Incident

    perm, _ = Permission.objects.get_or_create(
        code="incident.view", defaults={"label": "View incident", "module": "incident"}
    )
    flow["role"].permissions.add(perm, through_defaults={"active": True})
    incident = Incident.objects.create(service=flow["service"], title="Incident")
    execution = OfferingExecution.objects.create(
        offering=flow["offering"],
        subject=incident,
        current_step=flow["work"],
        status=ExecutionStatus.RUNNING,
    )
    task = OfferingTask.objects.create(
        execution=execution,
        step=flow["work"],
        title="Repair",
        assigned_to=flow["actor"],
        status=TaskStatus.ASSIGNED,
    )
    client.force_login(flow["user"])
    url = reverse("incidents:detail", args=[incident.pk])
    body = client.get(url).content.decode()
    assert "Repair" in body
    assert "grid items-start gap-6 xl:grid-cols-2" in body
    assert "Average active time: No reliable completed tasks" in body
    assert "Maximum time: 1h" in body
    request_execution = start_request_execution(flow["request"], flow["actor"])
    request_body = client.get(
        reverse("requests:detail", args=[flow["request"].pk])
    ).content.decode()
    assert request_execution and "Average active time: No reliable completed tasks" in request_body
    assert "Maximum time: 1h" in request_body
    assert 'value="start"' in body
    response = client.post(
        reverse("offerings:task_action", args=[task.pk]), {"action": "start", "next": url}
    )
    assert response.url == url
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    other = Incident.objects.create(service=flow["service"], title="No execution")
    other_body = client.get(reverse("incidents:detail", args=[other.pk])).content.decode()
    assert "Task history records the people" not in other_body
    assert 'class="space-y-6 xl:w-[calc((100%-1.5rem)/2)]"' in other_body


def test_requester_sees_steps_but_cannot_operate_tasks(flow, client, make_user, make_person):
    requester = make_person(make_user(), name="Requester")
    flow["request"].requester = requester
    flow["request"].save(update_fields=["requester"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(requester.user)
    url = reverse("requests:detail", args=[flow["request"].pk])
    body = client.get(url).content.decode()
    assert ">Work</p>" in body
    assert "Average active time" not in body
    assert "Average elapsed time" not in body
    assert "Total SLA" not in body
    assert 'value="start"' not in body
    assert (
        client.post(
            reverse("offerings:task_action", args=[task.pk]), {"action": "start"}
        ).status_code
        == 403
    )


def test_task_action_rejects_external_redirect(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(flow["user"])
    response = client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "start", "next": "https://example.com/"},
    )
    assert response.url == reverse("offerings:execution_detail", args=[execution.pk])


def test_incident_viewer_without_execution_access_does_not_see_steps(
    flow, client, make_user, make_person, make_role, make_membership
):
    from apps.incidents.models import Incident

    incident = Incident.objects.create(service=flow["service"], title="Incident")
    execution = OfferingExecution.objects.create(
        offering=flow["offering"],
        subject=incident,
        current_step=flow["work"],
        status=ExecutionStatus.RUNNING,
    )
    OfferingTask.objects.create(execution=execution, step=flow["work"], title="Private work")
    viewer = make_user()
    viewer_role = make_role(permissions=["incident.view"])
    make_membership(make_person(viewer), flow["org_tree"]["parish_a"], viewer_role)
    client.force_login(viewer)
    response = client.get(reverse("incidents:detail", args=[incident.pk]))
    assert response.status_code == 200
    assert "Private work" not in response.content.decode()
    assert client.get(reverse("offerings:execution_detail", args=[execution.pk])).status_code == 404


def test_only_a_manager_completes_a_task_assigned_to_another_person(
    flow, client, make_user, make_person, make_role, make_membership
):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = make_person(make_user(), name="Assignee")
    task.status = TaskStatus.IN_PROGRESS
    task.save(update_fields=["assigned_to", "status"])

    # An executor who is neither the assignee nor a manager cannot.
    colleague = make_person(make_user(), name="Colleague")
    role = make_role(permissions=["service.view", "offering.view", "offering.execute"])
    make_membership(colleague, flow["org_tree"]["parish_a"], role)
    with pytest.raises(ValidationError):
        task_action(task.pk, colleague.user, "complete")
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS

    # The manager sees «Complete task» and can.
    client.force_login(flow["user"])
    body = client.get(reverse("requests:detail", args=[flow["request"].pk])).content.decode()
    assert ">Work</p>" in body
    assert 'value="complete"' in body and ">Complete task</button>" in body
    assert (
        client.post(
            reverse("offerings:task_action", args=[task.pk]), {"action": "complete"}
        ).status_code
        == 302
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.DONE


def test_linked_requests_cannot_be_closed_independently(flow, client):
    permission, _ = Permission.objects.get_or_create(
        code="request.close", defaults={"label": "Close", "module": "request"}
    )
    flow["role"].permissions.add(permission, through_defaults={"active": True})
    start_request_execution(flow["request"], flow["actor"])
    client.force_login(flow["user"])
    response = client.post(
        reverse("requests:index"),
        {"action": "mark_closed", "ids": [flow["request"].pk]},
        follow=True,
    )
    assert response.status_code == 200
    assert "cannot be closed independently" in response.content.decode()
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.PENDING  # nobody has started its task yet


def test_group_claim_controls_and_lifecycle(
    flow, client, make_user, make_person, make_role, make_membership
):
    flow["work"].responsible_role = flow["role"]
    flow["work"].save(update_fields=["responsible_role"])
    outsider = make_user()
    outsider_person = make_person(outsider, name="Other group")
    outsider_role = make_role(permissions=["service.view", "offering.view", "offering.execute"])
    make_membership(outsider_person, flow["org_tree"]["parish_a"], outsider_role)
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(outsider)
    assert not actionable_tasks(outsider).filter(pk=task.pk).exists()
    assert actionable_tasks(flow["user"]).filter(pk=task.pk).exists()
    with pytest.raises(PermissionDenied):
        task_action(task.pk, outsider, "claim")
    with pytest.raises(ValidationError, match="Select an eligible person"):
        task_action(task.pk, flow["user"], "start")

    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])  # where the execution is shown
    body = client.get(url).content.decode()
    assert ">Claim task</button>" in body
    controls = body.split('<div class="flex flex-wrap items-center gap-2">')[-1].split("</div>", 1)[
        0
    ]
    assert 'name="assignee" required' in controls
    assert 'value="assign"' in controls and 'value="claim"' in controls
    # Assign and claim, plus «Restart step» on the right of the same row.
    assert controls.count("<form ") == 3 and 'value="restart"' in controls
    assert ">Start</button>" not in body
    task_action(task.pk, flow["user"], "claim")
    task.refresh_from_db()
    assert task.assigned_to == flow["actor"]
    assert task.status == TaskStatus.ASSIGNED
    assert task.activities.filter(action="claimed", actor=flow["actor"]).count() == 1
    with pytest.raises(ValidationError, match="already been claimed"):
        task_action(task.pk, flow["user"], "claim")
    body = client.get(url).content.decode()
    assert ">Claim task</button>" not in body
    assert ">Start</button>" in body
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED


def test_service_actor_can_claim_with_scoped_execution_permission(
    flow, make_user, make_person, make_role, make_membership, make_service
):
    worker = make_person(make_user(), name="Service manager")
    group = make_role()
    scoped_role = make_role(permissions=["service.view", "offering.execute"])
    make_membership(worker, flow["org_tree"]["parish_a"], scoped_role)
    ServiceActor.objects.create(service=flow["service"], role=group, person=worker)
    flow["work"].responsible_role = group
    flow["work"].save(update_fields=["responsible_role"])
    task = start_request_execution(flow["request"], flow["actor"]).tasks.get()
    assert actionable_tasks(worker.user).filter(pk=task.pk).exists()
    task_action(task.pk, worker.user, "claim")
    assert not actionable_tasks(flow["user"]).filter(pk=task.pk, assigned_to=flow["actor"]).exists()
    other_service = make_service(flow["org_tree"]["parish_a"], "Other service")
    flow["offering"].service = other_service
    flow["offering"].save(update_fields=["service"])
    task.refresh_from_db()
    assert worker not in eligible_people(task.step)


def test_group_requires_direct_actor_but_preserves_existing_assignment(
    flow, make_user, make_person, make_role, make_membership, make_service
):
    service = make_service(flow["org_tree"]["parish_a"], "Delegated")
    delegated = ServiceOffering.objects.create(service=service, name="Delegated")
    role = make_role(permissions=["service.view", "offering.execute"])
    worker = make_person(make_user(), name="Member only")
    make_membership(worker, flow["org_tree"]["parish_a"], role)
    step = flow["work"]
    step.service_offering = delegated
    step.responsible_role = role
    step.save(update_fields=["service_offering", "responsible_role"])
    task = start_request_execution(flow["request"], flow["actor"]).tasks.get()

    assert worker not in eligible_people(step)
    assert not actionable_tasks(worker.user).filter(pk=task.pk).exists()
    with pytest.raises(PermissionDenied):
        task_action(task.pk, worker.user, "claim")
    with pytest.raises(ValidationError, match="eligible"):
        task_action(task.pk, flow["user"], "assign", assignee_id=worker.pk)

    link = ServiceActor.objects.create(service=service, role=role, person=worker)
    assert worker in eligible_people(step)
    assert actionable_tasks(worker.user).filter(pk=task.pk).exists()
    task_action(task.pk, worker.user, "claim")
    link.active = False
    link.save(update_fields=["active"])
    assert worker not in eligible_people(step)
    assert actionable_tasks(worker.user).filter(pk=task.pk).exists()
    start_assigned(task.pk, worker.user)
    task_action(task.pk, worker.user, "complete")


def test_group_actor_requires_matching_role_service_and_active_permission(
    flow, make_user, make_person, make_role, make_membership, make_service
):
    role = make_role(permissions=["offering.execute"])
    other_role = make_role()
    other_service = make_service(flow["org_tree"]["parish_a"], "Other")
    worker = make_person(make_user(), name="Worker")
    membership = make_membership(worker, flow["org_tree"]["parish_a"], role)
    step = flow["work"]
    step.responsible_role = role
    step.save(update_fields=["responsible_role"])
    ServiceActor.objects.create(service=other_service, role=role, person=worker)
    ServiceActor.objects.create(service=flow["service"], role=other_role, person=worker)
    assert worker not in eligible_people(step)
    link = ServiceActor.objects.create(service=flow["service"], role=role, person=worker)
    assert worker in eligible_people(step)
    for obj, field in (
        (link, "active"),
        (worker, "active"),
        (worker.user, "is_active"),
        (role, "active"),
        (membership, "active"),
    ):
        setattr(obj, field, False)
        obj.save(update_fields=[field])
        assert worker not in eligible_people(step)
        setattr(obj, field, True)
        obj.save(update_fields=[field])
    step.responsible_role = None
    link.active = False
    link.save(update_fields=["active"])
    assert worker in eligible_people(step)


def test_service_manager_execution_grant_stays_scoped(make_service, org_tree):
    from django.apps import apps

    call_command("seed_rbac", verbosity=0)
    base = Role.objects.get(code="SERVICE_MANAGER")
    assert base.rolepermissions.filter(permission__code="offering.execute", active=True).exists()
    service = make_service(org_tree["parish_a"])
    clone = Role.objects.create(code="SERVICE_MANAGER_TEST", name="Scoped", is_system=True)
    unscoped = Role.objects.create(code="SERVICE_MANAGER_NO_SCOPE", name="Unscoped", is_system=True)
    view_grant = RolePermission.objects.create(
        role=clone, permission=Permission.objects.get(code="service.view")
    )
    GrantScope.objects.create(
        role_permission=view_grant, scope_type=GrantScopeType.SPECIFIC_SERVICE, service=service
    )
    migration = import_module("apps.access.migrations.0006_service_manager_task_execution")
    migration.grant_service_manager_task_execution(apps, None)
    grant = clone.rolepermissions.get(permission__code="offering.execute")
    assert list(grant.grant_scopes.values_list("scope_type", "service_id")) == [
        (GrantScopeType.SPECIFIC_SERVICE, service.pk)
    ]
    assert not unscoped.rolepermissions.filter(permission__code="offering.execute").exists()


def test_execution_advances_and_notifies_with_action_history(flow):
    execution = start_request_execution(flow["request"], flow["actor"])
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.PENDING  # nobody has started its task yet
    task = execution.tasks.get()
    assert task.step == flow["work"] and task.status == TaskStatus.PENDING
    assert abs((task.deadline - timezone.now() - timedelta(hours=1)).total_seconds()) < 5
    assert flow["actor"] in eligible_people(flow["work"])
    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.DONE
    assert execution.current_step == flow["end"]
    assert execution.completed_at is not None
    activities = list(task.activities.select_related("actor").order_by("created_at", "pk"))
    assert [activity.action for activity in activities] == [
        "created",
        "assigned",
        "started",
        "completed",
    ]
    assert activities[0].actor.full_name == "Sistema"
    assert activities[0].actor.person_type == PersonType.SYSTEM
    assert activities[0].actor.user is None
    assert all(activity.actor == flow["actor"] for activity in activities[1:])
    assert Notification.objects.get(task__execution=execution).recipient == flow["actor"]
    assert execution.tasks.filter(step=flow["notify"], status=TaskStatus.DONE).exists()
    with pytest.raises(ValidationError):
        task_action(task.pk, flow["user"], "complete")


def test_assignment_controls_and_duplicate_assignment(
    flow, client, make_user, make_person, make_membership
):
    other = make_person(make_user(), name="Another worker")
    make_membership(other, flow["org_tree"]["parish_a"], flow["role"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    client.force_login(flow["user"])
    url = reverse("requests:detail", args=[flow["request"].pk])  # where the execution is shown

    before = client.get(url).content.decode()
    assert ">Assign</button>" in before
    assert ">Reassign</summary>" not in before

    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    with pytest.raises(ValidationError, match="already assigned"):
        task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    assert task.activities.filter(action="assigned").count() == 1

    assigned = client.get(url).content.decode()
    assert ">Assign</button>" not in assigned
    assert ">Reassign</summary>" not in assigned
    assert 'action" value="assign"' in assigned
    assert "inline-flex flex-wrap items-center gap-2" in assigned
    assert ">Start</button>" in assigned
    assert f'<option value="{flow["actor"].pk}">' not in assigned
    assert f'<option value="{other.pk}">Another worker</option>' in assigned

    response = client.post(
        reverse("offerings:task_action", args=[task.pk]),
        {"action": "assign", "assignee": flow["actor"].pk},
        follow=True,
    )
    assert "This task is already assigned to that person." in response.content.decode()
    assert task.activities.filter(action="assigned").count() == 1

    task_action(task.pk, flow["user"], "assign", assignee_id=other.pk)
    task.refresh_from_db()
    assert task.assigned_to == other
    assert task.activities.filter(action="assigned").count() == 2
    # A manager may start a task assigned to someone else.
    assert ">Start</button>" in client.get(url).content.decode()
    client.force_login(other.user)
    # The other worker does not see the request: the execution's own page is shown.
    other_page = client.get(reverse("offerings:execution_detail", args=[execution.pk]))
    assert other_page.status_code == 200
    assert ">Start</button>" in other_page.content.decode()
    start_assigned(task.pk, other.user)
    with pytest.raises(ValidationError, match="already assigned"):
        task_action(task.pk, flow["user"], "assign", assignee_id=other.pk)
    assert task.activities.filter(action="assigned").count() == 2


def test_assignment_control_hidden_when_no_other_eligible_person(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
    client.force_login(flow["user"])
    body = client.get(reverse("requests:detail", args=[flow["request"].pk])).content.decode()
    assert ">Assign</button>" not in body
    assert ">Reassign</summary>" not in body
    assert ">Start</button>" in body


def test_failure_retry_and_error_branch_preserve_visits(flow):
    OfferingTransition.objects.create(
        offering=flow["offering"],
        from_step=flow["work"],
        to_step=flow["notify"],
        outcome=TransitionOutcome.FAILURE,
        order=20,
    )
    execution = start_request_execution(flow["request"], flow["actor"])
    first = execution.tasks.get()
    start_assigned(first.pk, flow["user"])
    task_action(first.pk, flow["user"], "fail")
    first.refresh_from_db()
    failed_at = first.completed_at
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.WAITING
    task_action(first.pk, flow["user"], "retry")
    first.refresh_from_db()
    assert first.completed_at == failed_at
    second = execution.tasks.exclude(pk=first.pk).get()
    assert second.step == first.step
    start_assigned(second.pk, flow["user"])
    task_action(second.pk, flow["user"], "fail")
    task_action(second.pk, flow["user"], "branch")
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED
    assert Notification.objects.filter(task__execution=execution).count() == 1


def test_notification_stored_for_person_without_account(flow, make_person):
    recipient = make_person(name="No login")
    flow["request"].requester = recipient
    flow["request"].save(update_fields=["requester"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    assert Notification.objects.get(task__execution=execution).recipient == recipient


def test_requester_can_see_own_execution_and_notes_but_not_operate_tasks(
    flow, client, make_user, make_person
):
    user = make_user()
    person = make_person(user)
    flow["request"].requester = person
    flow["request"].save(update_fields=["requester"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    ExecutionNote.objects.create(
        execution=execution,
        task=task,
        author=flow["user"],
        body="Internal note",
        kind=ExecutionNote.Kind.WORK_NOTE,
    )
    client.force_login(user)
    request_url = reverse("requests:detail", args=[flow["request"].pk])
    execution_url = reverse("offerings:execution_detail", args=[execution.pk])
    assert client.get(request_url).status_code == 200
    assert client.get(execution_url).url == request_url  # shown on their request
    response = client.get(request_url)
    assert response.status_code == 200
    assert "Internal note" not in response.content.decode()
    assert [value for value, _ in response.context["note_form"].fields["kind"].choices] == [
        ExecutionNote.Kind.COMMENT
    ]
    assert (
        client.post(
            execution_url, {"kind": "WORK_NOTE", "body": "Requester private note"}
        ).status_code
        == 400
    )
    assert not ExecutionNote.objects.filter(body="Requester private note").exists()
    assert (
        client.post(execution_url, {"kind": "COMMENT", "body": "Requester comment"}).status_code
        == 302
    )
    requester_body = client.get(execution_url, follow=True).content.decode()
    assert "Requester comment" in requester_body
    assert "Internal note" not in requester_body
    assert ExecutionNote.objects.filter(execution=execution, author=user).exists()
    assert (
        client.post(
            reverse("offerings:task_action", args=[task.pk]), {"action": "start"}
        ).status_code
        == 403
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING


def test_missing_recipient_blocks_delivery_without_losing_task(flow):
    flow["request"].requester = None
    flow["request"].save(update_fields=["requester"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    with pytest.raises(ValidationError):
        task_action(task.pk, flow["user"], "complete")
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert not Notification.objects.exists()


def test_notification_read_is_person_scoped(flow, client, make_user, make_person):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    notification = Notification.objects.get()
    other = make_user()
    make_person(other)
    client.force_login(other)
    assert (
        client.post(reverse("notifications:read", args=[notification.pk])).status_code
        == 404
    )
    assert (
        "Your request is ready."
        not in client.get(reverse("notifications:list")).content.decode()
    )
    client.force_login(flow["user"])
    assert (
        "Your request is ready." in client.get(reverse("notifications:list")).content.decode()
    )
    assert (
        client.post(reverse("notifications:read", args=[notification.pk])).status_code
        == 302
    )
    notification.refresh_from_db()
    assert notification.read_at is not None


def test_permissions_and_duplicate_actions(flow, make_user, make_person):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    outsider = make_user()
    make_person(outsider)
    with pytest.raises(PermissionDenied):
        start_assigned(task.pk, outsider)
    start_assigned(task.pk, flow["user"])
    with pytest.raises(ValidationError):
        start_assigned(task.pk, flow["user"])
    assert task.activities.filter(action="started").count() == 1


def test_backfill_current_step_only_and_is_idempotent(flow):
    execution = OfferingExecution.objects.create(
        offering=flow["offering"], current_step=flow["work"], status=ExecutionStatus.RUNNING
    )
    output = StringIO()
    call_command("backfill_execution_tasks", stdout=output)
    call_command("backfill_execution_tasks", stdout=output)
    task = execution.tasks.get()
    assert task.step == flow["work"] and task.started_at is None and task.deadline is None
    assert task.activities.count() == 0


def test_new_request_automatically_starts_execution(flow, client):
    client.force_login(flow["user"])
    permission, _ = Permission.objects.get_or_create(
        code="request.create", defaults={"label": "Create request"}
    )
    flow["role"].permissions.add(permission, through_defaults={"active": True})
    response = client.post(
        reverse("requests:create"),
        {"service": flow["service"].pk, "offering": flow["offering"].pk, "title": "New request"},
    )
    assert response.status_code == 302
    req = Request.objects.get(title="New request")
    execution = OfferingExecution.objects.get(subject_id=req.pk, offering=flow["offering"])
    assert execution.tasks.get().step == flow["work"]


def test_gateway_choice_and_loop_create_new_visits(flow):
    work = flow["work"]
    work.step_type = StepType.GATEWAY
    work.save(update_fields=["step_type"])
    OfferingTransition.objects.create(
        offering=flow["offering"],
        from_step=work,
        to_step=work,
        outcome=TransitionOutcome.FAILURE,
        order=20,
    )
    execution = start_request_execution(flow["request"], flow["actor"])
    first = execution.tasks.get()
    start_assigned(first.pk, flow["user"])
    task_action(first.pk, flow["user"], "complete", outcome=TransitionOutcome.FAILURE)
    second = execution.tasks.exclude(pk=first.pk).get()
    assert second.step == first.step
    assert second.status == TaskStatus.PENDING
    start_assigned(second.pk, flow["user"])
    task_action(second.pk, flow["user"], "complete", outcome=TransitionOutcome.SUCCESS)
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED


def test_invalid_graph_rolls_back_request(flow, client):
    Permission.objects.get_or_create(code="request.create", defaults={"label": "Create request"})
    flow["role"].permissions.add(
        Permission.objects.get(code="request.create"), through_defaults={"active": True}
    )
    flow["start"].delete()
    client.force_login(flow["user"])
    response = client.post(
        reverse("requests:create"),
        {
            "service": flow["service"].pk,
            "offering": flow["offering"].pk,
            "title": "Invalid graph",
        },
    )
    assert response.status_code == 200
    assert "exactly one start step" in response.content.decode()
    assert not Request.objects.filter(title="Invalid graph").exists()


def test_automatic_cycle_rolls_back_completion(flow):
    OfferingTransition.objects.filter(from_step=flow["notify"]).update(to_step=flow["notify"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    with pytest.raises(ValidationError, match="automatic step cycle"):
        task_action(task.pk, flow["user"], "complete")
    task.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert execution.tasks.count() == 1
    assert not Notification.objects.exists()


def test_delegated_worker_sees_only_current_task(
    flow, client, make_service, make_user, make_person, make_role, make_membership, org_tree
):
    external_service = make_service(org_tree["parish_b"], "External")
    external_offering = ServiceOffering.objects.create(
        service=external_service, name="External offering"
    )
    flow["work"].service_offering = external_offering
    flow["work"].responsible_role = None
    flow["work"].save(update_fields=["service_offering", "responsible_role"])
    execution = start_request_execution(flow["request"], flow["actor"])
    worker = make_user()
    worker_person = make_person(worker, name="External worker")
    role = make_role(permissions=["offering.execute", "organization.view"])
    make_membership(worker_person, org_tree["parish_b"], role)
    ServiceActor.objects.create(service=external_service, role=role, person=worker_person)
    flow["work"].responsible_role = role
    flow["work"].save(update_fields=["responsible_role"])
    client.force_login(worker)
    task_url = reverse("offerings:tasks")
    task = execution.tasks.get()
    client.force_login(flow["user"])
    detail_url = reverse("offerings:execution_detail", args=[execution.pk])
    assert client.post(detail_url, {"kind": "COMMENT", "body": "Owner message"}).status_code == 302
    assert ExecutionNote.objects.get(body="Owner message").task == task
    old_task = OfferingTask.objects.create(
        execution=execution, step=flow["notify"], title="Private step", status=TaskStatus.DONE
    )
    ExecutionNote.objects.create(
        execution=execution, task=old_task, author=flow["user"], body="Private old note"
    )
    ExecutionNote.objects.create(
        execution=execution, author=flow["user"], body="Private general note"
    )
    client.force_login(worker)
    response = client.get(task_url, {"service": external_service.pk})
    assert list(response.context["object_list"]) == [task]
    assert "External" in response.content.decode()
    assert "Funeral" not in response.content.decode()
    assert not list(client.get(task_url, {"service": flow["service"].pk}).context["object_list"])
    assert list(
        client.get(task_url, {"organization": org_tree["parish_b"].pk}).context["object_list"]
    ) == [task]
    body = client.get(reverse("offerings:execution_detail", args=[execution.pk])).content.decode()
    assert "Work" in body
    assert "Your request is ready." not in body
    assert ">Notify</p>" not in body
    assert "Funeral" not in body
    assert "Example" not in body
    assert "Owner message" in body
    assert "Private old note" not in body
    assert "Private general note" not in body
    assert "Private step" not in body
    assert "Average active time" not in body
    request_viewer = make_role(permissions=["request.view"])
    make_membership(worker_person, org_tree["parish_a"], request_viewer)
    request_body = client.get(
        reverse("requests:detail", args=[flow["request"].pk])
    ).content.decode()
    assert ">Work</p>" in request_body
    assert "Average active time" not in request_body
    assert "Maximum time" not in request_body
    assert "Private step" not in request_body
    assert ">Notify</p>" not in request_body
    assert "Final deadline" not in request_body
    assert ">Claim task</button>" in request_body
    log = request_body.split('id="execution-log"', 1)[1]
    assert "Owner message" in log
    assert "Private old note" not in log and "Private general note" not in log
    request_url = reverse("requests:detail", args=[flow["request"].pk])
    assert client.post(request_url, {"kind": "WORK_NOTE", "body": "Request team message"}).url == (
        f"{request_url}#execution-log"
    )
    assert ExecutionNote.objects.get(body="Request team message").task == task
    assert (
        client.post(detail_url, {"kind": "WORK_NOTE", "body": "Related team message"}).status_code
        == 302
    )
    assert ExecutionNote.objects.get(body="Related team message").task == task
    # With request.view the worker now sees the request: the execution URL leads there.
    assert client.get(detail_url).url == request_url
    assert "Related team message" in client.get(detail_url, follow=True).content.decode()
    client.force_login(flow["user"])
    assert "Related team message" not in client.get(detail_url, follow=True).content.decode()
    client.force_login(worker)
    assert ">Claim task</button>" in client.get(detail_url, follow=True).content.decode()
    task_action(task.pk, worker, "claim")
    start_assigned(task.pk, worker)


def test_service_task_assignee_and_role_filters(
    flow, client, make_user, make_person, make_role, make_service, org_tree
):
    worker = make_person(make_user(), name="Second worker")
    other_role = make_role()
    flow["work"].responsible_role = flow["role"]
    flow["work"].save(update_fields=["responsible_role"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = flow["actor"]
    task.save(update_fields=["assigned_to"])
    other_step = OfferingStep.objects.create(
        offering=flow["offering"], code="other", name="Other", responsible_role=other_role
    )
    other_execution = OfferingExecution.objects.create(
        offering=flow["offering"], current_step=other_step, status=ExecutionStatus.RUNNING
    )
    other_task = OfferingTask.objects.create(
        execution=other_execution, step=other_step, assigned_to=worker
    )
    inaccessible_service = make_service(org_tree["parish_b"], "Hidden")
    hidden_offering = ServiceOffering.objects.create(service=inaccessible_service, name="Hidden")
    hidden_role = make_role()
    hidden_step = OfferingStep.objects.create(
        offering=hidden_offering, responsible_role=hidden_role
    )
    hidden_execution = OfferingExecution.objects.create(
        offering=hidden_offering, current_step=hidden_step, status=ExecutionStatus.RUNNING
    )
    OfferingTask.objects.create(execution=hidden_execution, step=hidden_step, assigned_to=worker)
    client.force_login(flow["user"])
    url = reverse("offerings:tasks")
    response = client.get(url, {"scope": "service"})
    assert set(response.context["object_list"]) == {task, other_task}
    filters = {item["param"]: item for item in response.context["table_filters"]}
    assert {str(flow["actor"].pk), str(worker.pk)} <= {
        key for key, _ in filters["assignee"]["choices"]
    }
    assert str(hidden_role.pk) not in {key for key, _ in filters["role"]["choices"]}
    assert list(
        client.get(url, {"scope": "service", "assignee": worker.pk}).context["object_list"]
    ) == [other_task]
    assert list(
        client.get(url, {"scope": "service", "role": flow["role"].pk}).context["object_list"]
    ) == [task]
    assert not list(
        client.get(url, {"scope": "service", "role": hidden_role.pk}).context["object_list"]
    )
    assert not list(
        client.get(
            url, {"scope": "service", "assignee": worker.pk, "role": flow["role"].pk}
        ).context["object_list"]
    )
    assert client.get(url, {"scope": "service", "role": "bad"}).status_code == 404
    assert any(item["param"] == "role" for item in client.get(url).context["table_filters"])


def test_task_table_navigation_search_filters_sort_and_pagination(
    flow, client, make_service, org_tree
):
    permission, _ = Permission.objects.get_or_create(
        code="organization.view", defaults={"label": "View organization"}
    )
    flow["role"].permissions.add(permission, through_defaults={"active": True})
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.title = "Alpha work"
    task.assigned_to = flow["actor"]
    task.save(update_fields=["title", "assigned_to"])
    for i in range(27):
        extra_execution = OfferingExecution.objects.create(
            offering=flow["offering"], current_step=flow["work"], status=ExecutionStatus.RUNNING
        )
        OfferingTask.objects.create(
            execution=extra_execution, step=flow["work"], title=f"Work {i:02d}"
        )
    client.force_login(flow["user"])
    url = reverse("offerings:tasks")
    response = client.get(url)
    assert response.status_code == 200
    assert response.context["paginator"].count == 28
    assert len(response.context["object_list"]) == 10
    assert "Page 1 of 3" in response.content.decode()
    group = next(
        group for group in response.context["nav_groups"] if group["label"] == "Service Offerings"
    )
    urls = [item["url"] for item in group["items"]]
    assert urls.index(url) == urls.index(reverse("offerings:index")) + 1
    assert 'id="offering_tasks-wrap"' in response.content.decode()
    assert (
        reverse("offerings:execution_detail", args=[execution.pk])
        in client.get(url, {"q": "Alpha"}).content.decode()
    )
    assert list(client.get(url, {"q": "Worker"}).context["object_list"]) == [task]
    assert client.get(url, {"status": "ASSIGNED"}).context["paginator"].count == 0
    assert client.get(url, {"status": "PENDING"}).context["paginator"].count == 28
    assert client.get(url, {"service": flow["service"].pk}).context["paginator"].count == 28
    assert (
        client.get(url, {"organization": org_tree["parish_a"].pk}).context["paginator"].count == 28
    )
    assert client.get(url, {"sort": "title", "page": 1}).context["object_list"][0] == task
    last_page = client.get(url, {"page": 3}, HTTP_HX_REQUEST="true")
    assert len(last_page.context["object_list"]) == 8
    assert "Page 3 of 3" in last_page.content.decode()
    assert client.get(url, {"created_at__from": "2099-01-01"}).context["paginator"].count == 0
    partial = client.get(url, {"q": "Alpha"}, HTTP_HX_REQUEST="true")
    assert partial.context["partial"]
    assert "<html" not in partial.content.decode()
    other_service = make_service(org_tree["parish_a"], "Other")
    assert client.get(url, {"service": other_service.pk}).context["paginator"].count == 0
    client.logout()
    assert client.get(url).status_code == 302


def test_task_table_can_show_all_ongoing_tasks_in_authorized_services(
    flow, client, make_user, make_person, make_role, make_membership, make_service, org_tree
):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = flow["actor"]
    task.save(update_fields=["assigned_to"])
    delegated_service = make_service(org_tree["parish_a"], "Delegated service")
    task.step.service_offering = ServiceOffering.objects.create(
        service=delegated_service, name="Delegated offering"
    )
    task.step.save(update_fields=["service_offering"])

    viewer = make_user()
    viewer_person = make_person(viewer, name="Service viewer")
    viewer_role = make_role(permissions=["service.view", "offering.execute"])
    make_membership(viewer_person, flow["service"].organization, viewer_role)
    client.force_login(viewer)

    url = reverse("offerings:tasks")
    session = client.session
    session["service_context"] = {
        "pk": flow["service"].pk,
        "role": viewer_role.code,
    }
    session.save()
    mine = client.get(url)
    assert mine.status_code == 200
    assert mine.context["paginator"].count == 0
    assert "All tasks in my service" in mine.content.decode()

    # The header's service pre-fills the filter, so the delegated task only
    # appears once the user widens the Service filter to "All".
    assert not list(client.get(url, {"scope": "service"}).context["object_list"])
    service_tasks = client.get(url, {"scope": "service", "service": ""})
    assert service_tasks.status_code == 200
    assert list(service_tasks.context["object_list"]) == [task]
    assert service_tasks.context["task_scope"] == "service"
    assert "?scope=service" in service_tasks.content.decode()
    assert service_tasks.context["object_list"][0].responsible_service_id == delegated_service.pk


def test_backfill_does_not_infer_completion(flow):
    execution = OfferingExecution.objects.create(
        offering=flow["offering"], current_step=flow["work"], status=ExecutionStatus.WAITING
    )
    call_command("backfill_execution_tasks", stdout=StringIO())
    task = execution.tasks.get()
    assert task.status == TaskStatus.PENDING
    assert task.started_at is None and task.completed_at is None
    task_action(task.pk, flow["user"], "resume")
    execution.refresh_from_db()
    assert execution.status == ExecutionStatus.RUNNING


def test_recurring_execution_waits_for_previous_and_notifies_manager(flow):
    from datetime import date

    from apps.offerings.models import ScheduledOccurrence
    from apps.offerings.scheduling import process_offering
    from apps.people.models import PersonType

    offering = flow["offering"]
    offering.on_schedule = True
    offering.recurrence_frequency = "MONTHLY"
    offering.recurrence_interval = 1
    offering.recurrence_month_day = 1
    offering.recurrence_start = date(2026, 1, 1)
    offering.save()
    manager_role = Role.objects.create(code="SERVICE_MANAGER", name="Service Manager")
    ServiceActor.objects.create(service=flow["service"], person=flow["actor"], role=manager_role)

    first = process_offering(offering.pk, date(2026, 1, 1))
    assert first.subject.requester.person_type == PersonType.SYSTEM
    assert first.created_by.person_type == PersonType.SYSTEM
    started = Notification.objects.get(task__execution=first, recipient=flow["actor"])
    # The manager can open the run the notification is about.
    execution_url = reverse("offerings:execution_detail", args=[first.pk])
    assert started.url == execution_url
    assert started.target_url == execution_url
    assert process_offering(offering.pk, date(2026, 1, 1)) is None
    assert process_offering(offering.pk, date(2026, 2, 1)) is None
    assert ScheduledOccurrence.objects.filter(execution__isnull=True).count() == 1
    assert process_offering(offering.pk, date(2026, 3, 1)) is None
    assert ScheduledOccurrence.objects.filter(execution__isnull=True).count() == 1

    task = first.tasks.get()
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    first.refresh_from_db()
    assert first.status == ExecutionStatus.COMPLETED
    assert Notification.objects.filter(task__execution=first, recipient=flow["actor"]).count() == 3
    second = process_offering(offering.pk, date(2026, 3, 1))
    assert second is not None
    assert ScheduledOccurrence.objects.get(execution=second).scheduled_date == date(2026, 2, 1)
    assert process_offering(offering.pk, date(2026, 3, 1)) is None
    assert ScheduledOccurrence.objects.count() == 2


def test_recurring_execution_does_not_backfill_missed_dates(flow):
    from datetime import date

    from apps.offerings.models import ScheduledOccurrence
    from apps.offerings.scheduling import process_offering

    offering = flow["offering"]
    offering.on_schedule = True
    offering.recurrence_frequency = "MONTHLY"
    offering.recurrence_month_day = 1
    offering.recurrence_start = date(2026, 1, 1)
    offering.save()
    assert process_offering(offering.pk, date(2026, 1, 2)) is None
    # 1 January is not run late; only the next date (1 February) is planned.
    assert list(ScheduledOccurrence.objects.values_list("scheduled_date", "execution")) == [
        (date(2026, 2, 1), None)
    ]


def _monthly(flow, lead_days):
    from datetime import date

    offering = flow["offering"]
    offering.on_schedule = True
    offering.recurrence_frequency = "MONTHLY"
    offering.recurrence_month_day = 1
    offering.recurrence_start = date(2026, 1, 1)
    offering.recurrence_lead_days = lead_days
    offering.save()
    manager_role = Role.objects.create(code="SERVICE_MANAGER", name="Service Manager")
    ServiceActor.objects.create(service=flow["service"], person=flow["actor"], role=manager_role)
    return offering


def test_recurring_request_is_created_ahead_and_started_on_its_date(flow):
    from datetime import date

    from apps.offerings.models import ScheduledOccurrence
    from apps.offerings.scheduling import process_offering
    from apps.requests.models import Request, RequestStatus

    offering = _monthly(flow, 30)
    before = set(Request.objects.values_list("pk", flat=True))
    assert process_offering(offering.pk, date(2025, 12, 1)) is None  # 31 days ahead: not yet
    assert not ScheduledOccurrence.objects.exists()
    assert process_offering(offering.pk, date(2025, 12, 2)) is None  # 30 days ahead
    occurrence = ScheduledOccurrence.objects.get()
    planned = occurrence.request
    assert occurrence.scheduled_date == date(2026, 1, 1) and occurrence.execution is None
    assert planned.status == RequestStatus.SCHEDULED and planned.offering == offering
    assert set(Request.objects.values_list("pk", flat=True)) - before == {planned.pk}
    assert process_offering(offering.pk, date(2025, 12, 20)) is None  # still one, not started
    assert ScheduledOccurrence.objects.count() == 1

    execution = process_offering(offering.pk, date(2026, 1, 1))
    planned.refresh_from_db()
    assert execution.subject_id == planned.pk  # the same request, now running
    assert planned.status != RequestStatus.SCHEDULED
    assert set(Request.objects.values_list("pk", flat=True)) - before == {planned.pk}


def test_recurring_request_on_the_day_when_lead_is_zero(flow):
    from datetime import date

    from apps.offerings.models import ScheduledOccurrence
    from apps.offerings.scheduling import process_offering

    offering = _monthly(flow, 0)
    assert process_offering(offering.pk, date(2025, 12, 31)) is None
    assert not ScheduledOccurrence.objects.exists()
    assert process_offering(offering.pk, date(2026, 1, 1)) is not None


def test_planned_request_cancelled_when_the_schedule_changes_or_stops(flow):
    from datetime import date

    from apps.offerings.models import OfferingStatus, ScheduledOccurrence
    from apps.offerings.scheduling import cancel_orphan_planned, process_offering
    from apps.requests.models import RequestStatus

    offering = _monthly(flow, 30)
    process_offering(offering.pk, date(2025, 12, 10))
    first = ScheduledOccurrence.objects.get().request
    offering.recurrence_month_day = 5  # now on the 5th: 1 January is no longer a date
    offering.save()
    process_offering(offering.pk, date(2025, 12, 10))
    first.refresh_from_db()
    assert first.status == RequestStatus.CANCELLED
    occurrence = ScheduledOccurrence.objects.get()
    assert occurrence.scheduled_date == date(2026, 1, 5)

    offering.status = OfferingStatus.DEPRECATED  # no active version any more
    offering.save()
    cancel_orphan_planned()
    assert not ScheduledOccurrence.objects.exists()
    assert occurrence.request.__class__.objects.get(pk=occurrence.request_id).status == (
        RequestStatus.CANCELLED
    )


def test_planned_request_cancelled_by_hand_skips_its_date(flow):
    from datetime import date

    from apps.offerings.models import ScheduledOccurrence
    from apps.offerings.scheduling import process_offering
    from apps.requests.models import RequestStatus

    offering = _monthly(flow, 30)
    process_offering(offering.pk, date(2025, 12, 10))
    planned = ScheduledOccurrence.objects.get().request
    planned.status = RequestStatus.CANCELLED
    planned.save()
    assert process_offering(offering.pk, date(2026, 1, 1)) is None  # skipped
    assert ScheduledOccurrence.objects.get().execution is None
    # The next date is planned as usual.
    process_offering(offering.pk, date(2026, 1, 5))
    assert ScheduledOccurrence.objects.order_by("scheduled_date").last().scheduled_date == date(
        2026, 2, 1
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_claim_and_start_create_only_one_activity(
    flow, make_user, make_person, make_membership
):
    flow["work"].responsible_role = flow["role"]
    flow["work"].save(update_fields=["responsible_role"])
    other = make_person(make_user(), name="Other worker")
    make_membership(other, flow["org_tree"]["parish_a"], flow["role"])
    ServiceActor.objects.create(service=flow["service"], role=flow["role"], person=other)
    task = start_request_execution(flow["request"], flow["actor"]).tasks.get()
    barrier = Barrier(2)

    def attempt(user):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            task_action(task.pk, user, "claim")
            return "claimed"
        except ValidationError:
            return "rejected"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [flow["user"], other.user]))
    assert sorted(results) == ["claimed", "rejected"]
    assert task.activities.filter(action="claimed").count() == 1

    task.refresh_from_db()
    barrier = Barrier(2)

    def start(_):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            start_assigned(task.pk, task.assigned_to.user)
            return "started"
        except ValidationError:
            return "rejected"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, range(2)))
    assert sorted(results) == ["rejected", "started"]
    assert task.activities.filter(action="started").count() == 1


def test_task_table_mine_scope_filters(flow, client, make_role):
    flow["work"].responsible_role = flow["role"]
    flow["work"].save(update_fields=["responsible_role"])
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = flow["actor"]
    task.save(update_fields=["assigned_to"])
    other_role = make_role()
    client.force_login(flow["user"])

    url = reverse("offerings:tasks")
    mine = [item["param"] for item in client.get(url).context["table_filters"]]
    service = [
        item["param"] for item in client.get(url, {"scope": "service"}).context["table_filters"]
    ]
    assert "assignee" not in mine
    assert [param for param in service if param != "assignee"] == mine
    for scope in ({}, {"scope": "mine"}):

        def tasks(**filters):
            return list(client.get(url, {**scope, **filters}).context["object_list"])

        assert tasks(service=flow["service"].pk) == [task]
        assert tasks(role=flow["role"].pk) == [task]
        assert tasks(role=other_role.pk) == []
        assert tasks(status=TaskStatus.DONE) == []


def test_task_tables_prefill_header_service_and_organization(
    flow, client, make_service, make_role, make_membership, org_tree
):
    org_viewer = make_role(permissions=["organization.view"])
    make_membership(flow["actor"], flow["service"].organization, org_viewer)
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = flow["actor"]
    task.save(update_fields=["assigned_to"])
    other_service = make_service(flow["service"].organization, "Other header service")
    client.force_login(flow["user"])
    url = reverse("offerings:tasks")

    session = client.session
    session["service_context"] = {"pk": flow["service"].pk, "role": flow["role"].code}
    session.save()
    for params in ({}, {"scope": "mine"}):
        response = client.get(url, params)
        drawer = {item["param"]: item["value"] for item in response.context["table_filters"]}
        assert drawer["service"] == str(flow["service"].pk)
        assert drawer["organization"] == str(flow["service"].organization.pk)
        assert "assignee" not in drawer
        assert list(response.context["object_list"]) == [task]

    session["service_context"] = {"pk": other_service.pk, "role": flow["role"].code}
    session.save()
    assert list(client.get(url).context["object_list"]) == []
    # Choosing "All" in the drawer opts out of the header selection.
    assert list(client.get(url, {"service": ""}).context["object_list"]) == [task]
    # "All tasks in my service" is pre-filled the same way.
    session["service_context"] = {"pk": flow["service"].pk, "role": flow["role"].code}
    session.save()
    service_view = client.get(url, {"scope": "service"})
    assert list(service_view.context["object_list"]) == [task]
    drawer = {item["param"]: item["value"] for item in service_view.context["table_filters"]}
    assert drawer["service"] == str(flow["service"].pk)
    assert drawer["organization"] == str(flow["service"].organization.pk)
    session["service_context"] = {"pk": other_service.pk, "role": flow["role"].code}
    session.save()
    assert list(client.get(url, {"scope": "service"}).context["object_list"]) == []
    assert list(client.get(url, {"scope": "service", "service": ""}).context["object_list"]) == [
        task
    ]


def test_task_tabs_nest_and_prefill_header_per_tab(
    flow, client, make_user, make_person, make_role, make_membership, make_service, org_tree
):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    other_service = make_service(flow["service"].organization, "Other header service")
    viewer = make_user()
    viewer_person = make_person(viewer, name="Offering viewer")
    make_membership(
        viewer_person,
        flow["service"].organization,
        make_role(permissions=["service.view", "offering.view", "organization.view"]),
    )
    client.force_login(viewer)
    url = reverse("offerings:tasks")

    def tasks(**params):
        return list(client.get(url, params).context["object_list"])

    # Only allowed to view offerings: nothing to execute, yet the task is
    # listed under "my organization" and "all tasks".
    assert tasks(scope="mine") == [] and tasks(scope="service") == []
    assert tasks(scope="organization") == [task]
    assert tasks(scope="all") == [task]

    session = client.session
    session["service_context"] = {"pk": other_service.pk, "role": "x"}
    session.save()

    def drawer(scope):
        response = client.get(url, {"scope": scope})
        return {item["param"]: item["value"] for item in response.context["table_filters"]}

    # The organization tab ignores the header's service pick; "all" ignores both.
    assert drawer("service")["service"] == str(other_service.pk)
    assert drawer("organization")["service"] == ""
    assert drawer("all")["service"] == "" and drawer("all")["organization"] == ""
    assert tasks(scope="organization") == [task]
    assert tasks(scope="all") == [task]


def test_step_drill_down_uses_all_tasks_tab_filters(flow, client):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    task.assigned_to = flow["actor"]
    task.status = TaskStatus.DONE
    task.save(update_fields=["assigned_to", "status"])
    client.force_login(flow["user"])
    response = client.get(
        reverse("offerings:detail", args=[flow["offering"].pk]), {"step": flow["work"].pk}
    )
    person = next(
        person
        for person in response.context["actors_context"]["object_list"]
        if person.pk == flow["actor"].pk
    )
    query = QueryDict(person.task_history_url.split("?", 1)[1])
    assert query.dict() == {
        "scope": "all",
        "organization": str(flow["service"].organization_id),
        "service": str(flow["service"].pk),
        "step": str(flow["work"].pk),
        "status": TaskStatus.DONE,
        "assignee": str(flow["actor"].pk),
    }
    history = client.get(person.task_history_url)
    assert list(history.context["object_list"]) == [task]
    drawer = {item["param"]: item for item in history.context["table_filters"]}
    assert drawer["step"]["value"] == str(flow["work"].pk)
    assert (str(flow["work"].pk), "Funeral v1 · Work") in drawer["step"]["choices"]


def _ready_notification(flow):
    execution = start_request_execution(flow["request"], flow["actor"])
    task = execution.tasks.get()
    start_assigned(task.pk, flow["user"])
    task_action(task.pk, flow["user"], "complete")
    return Notification.objects.get()


def test_header_bell_opens_a_dropdown_with_the_unread_badge(flow, client):
    _ready_notification(flow)
    client.force_login(flow["user"])
    body = client.get(reverse("notifications:list")).content.decode()
    assert 'id="notif-badge"' in body
    assert reverse("notifications:dropdown") in body

    panel = client.get(reverse("notifications:dropdown")).content.decode()
    assert "Your request is ready." in panel
    assert 'id="notif-badge" hx-swap-oob="true"' in panel
    assert reverse("notifications:read_all") in panel


def test_dropdown_only_lists_own_notifications(flow, client, make_user, make_person):
    _ready_notification(flow)
    other = make_user()
    make_person(other)
    client.force_login(other)
    panel = client.get(reverse("notifications:dropdown")).content.decode()
    assert "Your request is ready." not in panel


def test_mark_read_from_dropdown_returns_the_refreshed_panel(flow, client):
    notification = _ready_notification(flow)
    client.force_login(flow["user"])
    response = client.post(
        reverse("notifications:read", args=[notification.pk]), HTTP_HX_REQUEST="true"
    )
    assert response.status_code == 200
    assert reverse("notifications:read", args=[notification.pk]) not in (
        response.content.decode()
    )
    notification.refresh_from_db()
    assert notification.read_at is not None


def test_mark_all_read_only_touches_own_notifications(flow, client, make_user, make_person):
    notification = _ready_notification(flow)
    other = make_user()
    make_person(other)
    client.force_login(other)
    client.post(reverse("notifications:read_all"))
    notification.refresh_from_db()
    assert notification.read_at is None

    client.force_login(flow["user"])
    response = client.post(reverse("notifications:read_all"), {"next": "/requests/"})
    assert response.status_code == 302 and response.url == "/requests/"
    notification.refresh_from_db()
    assert notification.read_at is not None


def test_mark_read_ignores_an_external_next(flow, client):
    notification = _ready_notification(flow)
    client.force_login(flow["user"])
    response = client.post(
        reverse("notifications:read", args=[notification.pk]),
        {"next": "https://evil.example/"},
    )
    assert response.url == reverse("notifications:list")


def test_task_notification_links_to_the_request_or_falls_back_to_its_execution(flow):
    notification = _ready_notification(flow)
    assert notification.target_url == reverse("requests:detail", args=[flow["request"].pk])
    notification.url = ""  # rows from before links were stored
    assert notification.target_url == reverse(
        "offerings:execution_detail", args=[notification.task.execution_id]
    )


# ------------------------------------------------ status change → notifications
def _status_notifications(person):
    return list(
        Notification.objects.filter(recipient=person, kind="STATUS").order_by("pk")
    )


def test_status_change_notifies_the_requester_and_the_people_assigned(
    flow, make_user, make_person, django_capture_on_commit_callbacks
):
    citizen = make_person(make_user("citizen"), name="Citizen", person_type=PersonType.CITIZEN)
    flow["request"].requester = citizen
    flow["request"].save(update_fields=["requester"])

    with django_capture_on_commit_callbacks(execute=True):
        execution = start_request_execution(flow["request"], flow["actor"])
    # New → In progress is the start: the requester already got the receipt.
    assert not Notification.objects.filter(kind="STATUS").exists()

    task = execution.tasks.get()
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
        start_assigned(task.pk, flow["user"])
        task_action(task.pk, flow["user"], "pause", reason=PauseReason.VENDOR)
    waiting = _status_notifications(citizen)
    assert [n.status for n in waiting] == [RequestStatus.WAITING]
    assert waiting[0].text == "Example: status changed to Waiting"
    assert waiting[0].url == reverse("citizen:request_detail", args=[flow["request"].pk])
    assert waiting[0].read_at is None and waiting[0].task_id is None
    # The person assigned to the task is involved too, and gets the staff page.
    worker = _status_notifications(flow["actor"])
    assert [n.status for n in worker] == [RequestStatus.WAITING]
    assert worker[0].url == reverse("requests:detail", args=[flow["request"].pk])

    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "resume")
        task_action(task.pk, flow["user"], "complete")  # → notify step → End
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.DONE
    assert [n.status for n in _status_notifications(citizen)] == [
        RequestStatus.WAITING,
        RequestStatus.IN_PROGRESS,
        RequestStatus.DONE,
    ]
    assert _status_notifications(citizen)[-1].text == "Example: status changed to Done"


def test_status_change_is_not_notified_when_nothing_changes_or_it_is_muted(
    flow, django_capture_on_commit_callbacks
):
    from apps.notifications.notify import notifications_muted

    with django_capture_on_commit_callbacks(execute=True):
        execution = start_request_execution(flow["request"], flow["actor"])
        execution.save(update_fields=["status"])  # same status: same request status
    assert not Notification.objects.filter(kind="STATUS").exists()
    task = execution.tasks.get()
    with django_capture_on_commit_callbacks(execute=True):
        start_assigned(task.pk, flow["user"])  # Pendente -> Em curso: routine, not notified
    assert not Notification.objects.filter(kind="STATUS").exists()
    with notifications_muted(), django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "pause", reason="VENDOR")
    flow["request"].refresh_from_db()
    assert flow["request"].status == RequestStatus.WAITING
    assert not Notification.objects.filter(kind="STATUS").exists()


def test_notifications_are_pushed_to_their_recipients_sockets(
    flow, make_user, make_person, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.notifications import live

    citizen = make_person(make_user("citizen"), name="Citizen", person_type=PersonType.CITIZEN)
    flow["request"].requester = citizen
    flow["request"].save(update_fields=["requester"])
    sent = []
    monkeypatch.setattr(live, "_send_to_users", lambda user_ids: sent.append(set(user_ids)))
    with django_capture_on_commit_callbacks(execute=True):
        execution = start_request_execution(flow["request"], flow["actor"])
    sent.clear()
    task = execution.tasks.get()
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
        start_assigned(task.pk, flow["user"])
        task_action(task.pk, flow["user"], "pause", reason=PauseReason.VENDOR)
    assert {citizen.user_id, flow["actor"].user_id} in sent
    # A step's own message (a notification created one by one) is pushed as well.
    sent.clear()
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "resume")
        task_action(task.pk, flow["user"], "complete")
    assert any(citizen.user_id in users for users in sent)


def test_reaching_the_end_tells_everybody_involved_without_a_notification_step(
    flow, make_user, make_person, django_capture_on_commit_callbacks
):
    """The seeded funeral has no «Notificar requerente» step: the request becoming
    *Resolved* is what messages the requester and the people who worked on it."""
    citizen = make_person(make_user("citizen"), name="Citizen", person_type=PersonType.CITIZEN)
    flow["request"].requester = citizen
    flow["request"].save(update_fields=["requester"])
    OfferingTransition.objects.filter(from_step=flow["work"]).update(to_step=flow["end"])
    flow["notify"].delete()  # work → End directly

    with django_capture_on_commit_callbacks(execute=True):
        execution = start_request_execution(flow["request"], flow["actor"])
        task = execution.tasks.get()
        task_action(task.pk, flow["user"], "assign", assignee_id=flow["actor"].pk)
        start_assigned(task.pk, flow["user"])
    with django_capture_on_commit_callbacks(execute=True):
        task_action(task.pk, flow["user"], "complete")

    execution.refresh_from_db()
    flow["request"].refresh_from_db()
    assert execution.status == ExecutionStatus.COMPLETED
    assert flow["request"].status == RequestStatus.DONE
    assert not Notification.objects.filter(kind="MESSAGE").exists()  # no step message
    for person in (citizen, flow["actor"]):
        resolved = Notification.objects.filter(recipient=person, kind="STATUS").last()
        assert resolved.status == RequestStatus.DONE
        assert resolved.text == "Example: status changed to Done"
        assert resolved.read_at is None
