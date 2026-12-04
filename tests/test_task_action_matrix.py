"""Characterization matrix of ``task_action``: every action × task state × who acts.

The outcome of each case (the task's and execution's state afterwards, or the
error raised) is recorded in ``tests/fixtures/task_action_matrix.json``. The
test fails on any change, so a refactor of ``task_action`` keeps its behaviour
case by case. After an intended rule change, regenerate the file with

    TASK_ACTION_MATRIX_UPDATE=1 pytest tests/test_task_action_matrix.py

and review the diff. ``task_action`` is called directly (not through the view,
whose pause form would filter invalid input first).
"""

import json
import os
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.offerings.execution import start_request_execution, task_action
from apps.offerings.models import (
    OfferingStatus,
    OfferingStep,
    OfferingTask,
    OfferingTransition,
    ServiceOffering,
    StepType,
    TransitionOutcome,
)
from apps.requests.models import Request
from apps.services.models import ServiceActor

pytestmark = pytest.mark.django_db

FIXTURE = Path(__file__).parent / "fixtures" / "task_action_matrix.json"

STATES = ("pending", "assigned", "in_progress", "paused", "blocked", "function_waiting")
ACTORS = ("manager", "assignee", "colleague", "outsider")
ACTIONS = {
    "pause": {"reason": "VENDOR"},
    "pause_bad_reason": {"reason": "NOPE"},
    "pause_scheduled": {"reason": "SCHEDULED", "scheduled_for": "2099-01-01T10:00"},
    "pause_scheduled_missing": {"reason": "SCHEDULED", "scheduled_for": ""},
    "edit_pause": {"reason": "REQUESTER", "comment": "Changed"},
    "edit_pause_no_comment": {"reason": "REQUESTER", "comment": ""},
    "resume": {},
    "assign": {"assignee": "colleague"},
    "assign_same": {"assignee": "assignee"},
    "claim": {},
    "start": {},
    "complete": {},
    "fail": {},
    "retry": {},
    "branch": {},
    "unknown": {},
}


@pytest.fixture
def people(make_user, make_person, make_role, make_membership, org_tree, make_service):
    service = make_service(org_tree["parish_a"], "Matrix service")
    manager_role = make_role(
        permissions=["service.view", "offering.view", "offering.execute", "offering.manage"]
    )
    operator_role = make_role(permissions=["service.view", "offering.view", "offering.execute"])
    other_role = make_role(permissions=["service.view", "offering.view", "offering.execute"])
    out = {"service": service, "operator_role": operator_role}
    for name, role, actor_role in (
        ("manager", manager_role, None),
        ("assignee", operator_role, operator_role),
        ("colleague", operator_role, operator_role),
        ("outsider", other_role, None),
    ):
        user = make_user()
        person = make_person(user, name=name.title())
        make_membership(person, org_tree["parish_a"], role)
        if actor_role is not None:  # the step's group
            ServiceActor.objects.create(service=service, role=actor_role, person=person)
        out[name] = (user, person)
    return out


def _flow(people, function=False):
    """Start → work (group: operators; on error → fix) → End, and a running request."""
    people["count"] = people.get("count", 0) + 1
    offering = ServiceOffering.objects.create(
        service=people["service"], name=f"Matrix {people['count']}", status=OfferingStatus.ACTIVE
    )
    start = OfferingStep.objects.create(
        offering=offering, code="start", name="Start", step_type=StepType.START, order=10
    )
    work = OfferingStep.objects.create(
        offering=offering,
        code="work",
        name="Work",
        order=20,
        step_type=StepType.FUNCTION if function else StepType.APPROVAL,
        function="fill_form" if function else "",
        function_config={
            "fields": [
                {
                    "key": "q",
                    "label": "Q",
                    "field_type": "TEXT",
                    "required": False,
                    "help_text": "",
                    "options": [],
                    "document_type_id": None,
                }
            ]
        }
        if function
        else {},
        responsible_role=people["operator_role"],
    )
    fix = OfferingStep.objects.create(
        offering=offering,
        code="fix",
        name="Fix",
        step_type=StepType.TASK,
        order=30,
        is_error_step=True,
    )
    end = OfferingStep.objects.create(
        offering=offering, code="end", name="End", step_type=StepType.END, order=40
    )
    OfferingTransition.objects.create(offering=offering, from_step=start, to_step=work)
    OfferingTransition.objects.create(offering=offering, from_step=work, to_step=end)
    OfferingTransition.objects.create(
        offering=offering, from_step=work, to_step=fix, outcome=TransitionOutcome.FAILURE
    )
    OfferingTransition.objects.create(offering=offering, from_step=fix, to_step=end)
    request = Request.objects.create(
        service=people["service"], offering=offering, title="M", requester=people["manager"][1]
    )
    execution = start_request_execution(request, people["manager"][1])
    return execution.tasks.get(step=work)


def _set_state(people, state):
    """A fresh task in ``state``, reached through the engine itself."""
    manager = people["manager"][0]
    assignee_user, assignee = people["assignee"]
    task = _flow(people, function=state == "function_waiting")
    if state in ("pending", "function_waiting"):
        return task
    task_action(task.pk, manager, "assign", assignee_id=assignee.pk)
    if state == "assigned":
        return task
    task_action(task.pk, assignee_user, "start")
    if state == "paused":
        task_action(task.pk, manager, "pause", reason="VENDOR")
    elif state == "blocked":
        task_action(task.pk, assignee_user, "fail")
    return task


def _outcome(task_id):
    task = OfferingTask.objects.select_related("execution__current_step", "assigned_to").get(
        pk=task_id
    )
    execution = task.execution
    return {
        "task": task.status,
        "assigned_to": task.assigned_to.full_name if task.assigned_to else None,
        "execution": execution.status,
        "current_step": execution.current_step.code if execution.current_step else None,
        "activities": list(task.activities.order_by("pk").values_list("action", flat=True)),
        "tasks": list(execution.tasks.order_by("pk").values_list("step__code", "status")),
    }


def _run(people, state, actor, action):
    task = _set_state(people, state)
    params = dict(ACTIONS[action])
    kwargs = {k: params[k] for k in ("reason", "comment", "scheduled_for") if k in params}
    if "assignee" in params:
        kwargs["assignee_id"] = people[params["assignee"]][1].pk
    name = {
        "pause_bad_reason": "pause",
        "pause_scheduled": "pause",
        "pause_scheduled_missing": "pause",
        "edit_pause_no_comment": "edit_pause",
        "assign_same": "assign",
        "unknown": "unknown_action",
    }.get(action, action)
    try:
        task_action(task.pk, people[actor][0], name, **kwargs)
    except PermissionDenied:
        return {"error": "PermissionDenied"}
    except ValidationError as exc:
        return {"error": "ValidationError", "messages": [str(m) for m in exc.messages]}
    outcome = _outcome(task.pk)
    # Names are per-test fixtures; record roles instead.
    names = {people[a][1].full_name: a for a in ACTORS}
    outcome["assigned_to"] = names.get(outcome["assigned_to"], outcome["assigned_to"])
    outcome["tasks"] = [list(t) for t in outcome["tasks"]]
    return outcome


def test_task_action_matrix(people):
    results = {}
    for state in STATES:
        for action in ACTIONS:
            for actor in ACTORS:
                results[f"{state} | {action} | {actor}"] = _run(people, state, actor, action)
    if os.environ.get("TASK_ACTION_MATRIX_UPDATE"):
        FIXTURE.write_text(json.dumps(results, indent=1, ensure_ascii=False, sort_keys=True))
        pytest.skip("matrix fixture regenerated")
    expected = json.loads(FIXTURE.read_text())
    changed = {k: (expected.get(k), v) for k, v in results.items() if expected.get(k) != v}
    assert not changed, json.dumps(changed, indent=1, ensure_ascii=False)[:6000]
    assert set(expected) == set(results)
