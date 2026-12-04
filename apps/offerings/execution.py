"""Transactional execution and task lifecycle."""

import logging
from dataclasses import dataclass
from datetime import timedelta

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.common.mixins import user_has_scoped_permission
from apps.notifications.models import Notification
from apps.offerings.models import (
    PAUSABLE_REASONS,
    ExecutionNote,
    ExecutionStatus,
    OfferingExecution,
    OfferingStatus,
    OfferingTask,
    PauseReason,
    StepType,
    TaskActivity,
    TaskStatus,
    TransitionOutcome,
)
from apps.people.models import Person, get_system_person

ACTIVE = (ExecutionStatus.RUNNING, ExecutionStatus.WAITING)
#: Session key of a pause that failed, so its form opens with what was typed
#: (set by the task action view, read by the ``pause_draft`` template tag).
PAUSE_DRAFT = "pause_draft"
OPEN_TASK_STATUSES = (
    TaskStatus.PENDING,
    TaskStatus.ASSIGNED,
    TaskStatus.IN_PROGRESS,
    TaskStatus.WAITING,
    TaskStatus.FAILED,
)
logger = logging.getLogger(__name__)


def _actor(user):
    person = Person.objects.filter(user=user).first()
    if person is None:
        raise ValidationError(_("Your account must be linked to a person to perform this action."))
    return person


def eligible_people(step):
    service = step.effective_service
    people = Person.objects.filter(active=True, deleted_at__isnull=True, user__is_active=True)
    if step.responsible_role_id:
        if not step.responsible_role.active or step.responsible_role.deleted_at is not None:
            return []
        people = people.filter(
            service_actor_links__service=service,
            service_actor_links__role=step.responsible_role,
            service_actor_links__active=True,
        ).distinct()
    result = []
    for person in people.select_related("user").order_by("full_name"):
        if not user_has_scoped_permission(person.user, "offering.execute", service=service):
            continue
        result.append(person)
    return result


def _transition(step, outcome):
    transition = step.outgoing.select_related("to_step").filter(outcome=outcome).first()
    if transition is None or transition.to_step.offering_id != step.offering_id:
        raise ValidationError(_("This step has no valid transition for the chosen outcome."))
    return transition.to_step


def _activity(task, actor, action, detail="", *, pause_reason=None):
    TaskActivity.objects.create(
        task=task,
        actor=actor,
        action=action,
        detail=detail,
        pause_reason=pause_reason,
    )


def _enter(execution, step, actor):
    seen = set()
    while True:
        if step.offering_id != execution.offering_id:
            raise ValidationError(_("A transition points outside this offering."))
        execution.current_step = step
        if step.step_type == StepType.END:
            execution.status = ExecutionStatus.COMPLETED
            execution.completed_at = timezone.now()
            execution.save(update_fields=["current_step", "status", "completed_at", "updated_at"])
            if hasattr(execution, "scheduled_occurrence"):
                from apps.offerings.scheduling import notify_managers

                task = execution.tasks.order_by("-pk").first()
                if task is None:
                    raise ValidationError(_("A recurring execution must create at least one task."))
                notify_managers(
                    execution,
                    task,
                    _("Scheduled execution completed: %(name)s")
                    % {"name": execution.offering.name},
                )
            return
        if step.step_type in (StepType.START, StepType.NOTIFY):
            if step.pk in seen:
                raise ValidationError(_("The offering contains an automatic step cycle."))
            seen.add(step.pk)
            if step.step_type == StepType.NOTIFY:
                subject = execution.subject
                from apps.requests.models import Request

                if not isinstance(subject, Request) or not subject.requester_id or not step.message:
                    raise ValidationError(_("The notification requires a requester and a message."))
                now = timezone.now()
                task = OfferingTask.objects.create(
                    execution=execution,
                    step=step,
                    title=step.name,
                    status=TaskStatus.DONE,
                    started_at=now,
                    completed_at=now,
                )
                if hasattr(execution, "scheduled_occurrence"):
                    from apps.offerings.scheduling import notify_managers

                    notify_managers(execution, task, step.message)
                else:
                    from apps.notifications.notify import request_url_for

                    Notification.objects.create(
                        recipient=subject.requester,
                        task=task,
                        message=step.message,
                        url=request_url_for(subject.requester, subject),
                    )
                _activity(task, None, "notified")
            step = _transition(step, TransitionOutcome.SUCCESS)
            continue
        if step.step_type == StepType.FUNCTION:
            _start_function(execution, step)
            return
        if step.step_type not in (StepType.TASK, StepType.APPROVAL, StepType.GATEWAY):
            raise ValidationError(_("Unsupported execution step type."))
        now = timezone.now()
        task = OfferingTask.objects.create(
            execution=execution,
            step=step,
            title=step.name,
            deadline=now + timedelta(minutes=step.sla_minutes)
            if step.sla_minutes is not None
            else None,
        )
        _activity(task, get_system_person(), "created")
        execution.status = ExecutionStatus.RUNNING
        execution.save(update_fields=["current_step", "status", "updated_at"])
        return


def _start_function(execution, step):
    """Start a FUNCTION step: a running task, and its function queued once the
    transaction commits (so it sees everything saved with it, e.g. uploads).

    Raises:
        ValidationError: If the step's function is not registered.
    """
    from apps.offerings.functions import get_function

    function = get_function(step.function)
    if function is None:
        raise ValidationError(_("This step's function is not available."))
    now = timezone.now()
    deadline = now + timedelta(minutes=step.sla_minutes) if step.sla_minutes is not None else None
    execution.status = ExecutionStatus.RUNNING
    if function.manual:
        # Nothing runs by itself: the step waits for a person of its group now.
        task = OfferingTask.objects.create(
            execution=execution,
            step=step,
            title=step.name,
            status=TaskStatus.PENDING,
            deadline=deadline,
            result={
                "function": step.function,
                "ok": True,
                "awaits_person": True,
                "summary": str(function.waiting_summary),
            },
        )
        _activity(task, get_system_person(), "awaiting_validation")
        # «Executar agendamento»: the appointments the step before scheduled move here.
        from apps.offerings.functions.create_appointment import hand_over_appointments

        if hand_over_appointments(execution, task):
            _activity(task, get_system_person(), "appointments_received")
        execution.save(update_fields=["current_step", "status", "updated_at"])
        return
    task = OfferingTask.objects.create(
        execution=execution,
        step=step,
        title=step.name,
        status=TaskStatus.IN_PROGRESS,
        started_at=now,
        deadline=deadline,
    )
    _activity(task, get_system_person(), "function_started", step.function)
    execution.save(update_fields=["current_step", "status", "updated_at"])
    transaction.on_commit(lambda: _dispatch_function(task.pk))


def _dispatch_function(task_id):
    """Queue a FUNCTION task's function on Celery.

    If the broker cannot be reached the error is logged and recorded on the task
    (``queue_failed``); the task stays running so a manager can restart the
    step. It never falls back to running inline in the web request.
    """
    from kombu.exceptions import OperationalError

    from apps.offerings.tasks import run_step_function

    try:
        run_step_function.delay(task_id)
    except OperationalError as exc:
        logger.error("Could not queue step function for task %s: %s", task_id, exc)
        task = OfferingTask.objects.filter(pk=task_id).first()
        if task is not None:
            _activity(task, get_system_person(), "queue_failed", str(exc)[:255])


@transaction.atomic
def run_function_task(task_id):
    """Run a FUNCTION task's function and move the execution on.

    Success follows the step's normal transition (or, when the function needs a
    person, waits for one on its validation page). Failure follows the error
    branch; without one, or when the failure is ``blocked`` (a service is down),
    the task is blocked and a manager decides. A crash is a failure, never a
    silent success.

    Idempotent: a task that is no longer running, or no longer the current
    step, is left alone.

    Returns:
        The task, or ``None`` when there was nothing to run.
    """
    from apps.offerings.functions import FunctionResult, get_function

    task = (
        OfferingTask.objects.select_for_update(of=("self",))
        .select_related("step", "execution")
        .filter(pk=task_id)
        .first()
    )
    if task is None or task.status != TaskStatus.IN_PROGRESS:
        return None
    execution = OfferingExecution.objects.select_for_update().get(pk=task.execution_id)
    if execution.current_step_id != task.step_id or execution.status not in ACTIVE:
        return None
    step = task.step
    function = get_function(step.function)
    if function is None:
        result = FunctionResult(False, "This step's function is not available.")
    else:
        try:
            result = function.run(task)
        except Exception as exc:  # a crash is a failure, never a silent success
            logger.exception("Step function %s crashed on task %s", step.function, task_id)
            result = FunctionResult(
                False, "The function crashed: %(error)s", {"params": {"error": str(exc)[:500]}}
            )
    system = get_system_person()
    task.result = result.as_json(step.function)
    task.completed_at = timezone.now()
    if result.ok and result.awaits_person and function and function.validation_url_name:
        # The step's group finishes it on the function's page (complete_validation).
        task.status = TaskStatus.PENDING
        task.completed_at = None
        task.save(update_fields=["status", "result", "completed_at", "updated_at"])
        _activity(task, system, "function_succeeded")
        _activity(task, system, "awaiting_validation")
        return task
    if result.ok:
        task.status = TaskStatus.DONE
        task.save(update_fields=["status", "result", "completed_at", "updated_at"])
        _activity(task, system, "function_succeeded")
        _enter(execution, _transition(step, TransitionOutcome.SUCCESS), system)
        return task
    _activity(task, system, "function_failed")
    error_branch = step.outgoing.filter(outcome=TransitionOutcome.FAILURE).exists()
    if error_branch and not result.blocked:
        task.status = TaskStatus.DONE
        task.save(update_fields=["status", "result", "completed_at", "updated_at"])
        _enter(execution, _transition(step, TransitionOutcome.FAILURE), system)
    else:
        task.status = TaskStatus.FAILED
        task.save(update_fields=["status", "result", "completed_at", "updated_at"])
        execution.status = ExecutionStatus.WAITING
        execution.save(update_fields=["status", "updated_at"])
    return task


def awaiting_validation(task) -> bool:
    """A FUNCTION task whose automatic part is done and that waits for a person
    of the step's group on the function's page (unclaimed, or claimed/assigned).
    A manual function («Preencher formulário») always waits for one, even on a
    task created before the step became one."""
    if task.step.step_type != StepType.FUNCTION:
        return False
    if task.status in (TaskStatus.PENDING, TaskStatus.ASSIGNED) and (task.result or {}).get(
        "awaits_person"
    ):
        return True
    from apps.offerings.functions import get_function

    function = get_function(task.step.function)
    return bool(function and function.manual) and task.status in (
        TaskStatus.PENDING,
        TaskStatus.ASSIGNED,
        TaskStatus.IN_PROGRESS,
    )


def can_manage_appointments(task, user) -> bool:
    """May ``user`` schedule, cancel and confirm a «Criar agendamento» task
    without being its assignee? Holders of ``appointment.manage`` on its service."""
    return bool(getattr(user, "is_authenticated", False)) and user_has_scoped_permission(
        user, "appointment.manage", service=task.step.effective_service
    )


def can_validate(task, user) -> bool:
    """May ``user`` validate and complete this task? Someone of the step's group
    (``eligible_people``), a manager of its service, or — for a function that
    needs an assignee (scheduling) — a holder of ``appointment.manage``."""
    if not getattr(user, "is_authenticated", False):
        return False
    service = task.step.effective_service
    if user_has_scoped_permission(user, "offering.manage", service=service):
        return True
    from apps.offerings.functions import get_function

    function = get_function(task.step.function)
    if function is not None and function.requires_assignee and can_manage_appointments(task, user):
        return True
    return any(person.user_id == user.pk for person in eligible_people(task.step))


@transaction.atomic  # it locks the execution row (select_for_update)
def wait_on_function(task, actor, reason):
    """A FUNCTION task that waits for a person now waits for something else (e.g. a
    manager's approval of its appointment): *Waiting* with a pause record whose
    reason is ``reason`` (a ``PauseReason``), so the task, the request («A aguardar»),
    the pause statistics and productivity show why. The execution waits too.

    Nobody resumes it by hand: ``task_action`` refuses manual actions on FUNCTION
    steps, and only manual tasks show «Retomar»; :func:`resume_function` does it
    (e.g. once the appointment is approved or cancelled)."""
    if task.status not in (TaskStatus.PENDING, TaskStatus.ASSIGNED):
        return
    task.status = TaskStatus.WAITING
    task.save(update_fields=["status", "updated_at"])
    _activity(task, actor, "paused", reason)  # like a pause: the reason is the detail
    execution = OfferingExecution.objects.select_for_update().get(pk=task.execution_id)
    if execution.status == ExecutionStatus.RUNNING:
        execution.status = ExecutionStatus.WAITING
        execution.save(update_fields=["status", "updated_at"])


@transaction.atomic  # it locks the execution row (select_for_update)
def resume_function(task, actor):
    """Back from :func:`wait_on_function`: waiting for its person again (assigned,
    or pending when nobody has it)."""
    if task.status != TaskStatus.WAITING:
        return
    task.status = TaskStatus.ASSIGNED if task.assigned_to_id else TaskStatus.PENDING
    task.save(update_fields=["status", "updated_at"])
    _activity(task, actor, "resumed")
    execution = OfferingExecution.objects.select_for_update().get(pk=task.execution_id)
    if execution.status == ExecutionStatus.WAITING:
        execution.status = ExecutionStatus.RUNNING
        execution.save(update_fields=["status", "updated_at"])


@transaction.atomic
def complete_validation(task_id, user, outcome=TransitionOutcome.SUCCESS):
    """A person of the step's group completes a FUNCTION task that awaited them:
    it is assigned to them (unless someone already has it), done, and the
    execution follows the normal path — or, with ``outcome=FAILURE`` (a
    rejection), the step's error branch.

    Raises:
        PermissionDenied: ``user`` is not of the step's group nor a manager.
        ValidationError: The task is not waiting, is no longer the current step,
            or something is still missing.
    """
    from apps.offerings.functions import get_function

    task = (
        OfferingTask.objects.select_for_update(of=("self",))
        .select_related("step__offering__service", "step__service_offering__service", "execution")
        .get(pk=task_id)
    )
    execution = OfferingExecution.objects.select_for_update().get(pk=task.execution_id)
    if not can_validate(task, user):
        raise PermissionDenied
    if (
        not awaiting_validation(task)
        or execution.current_step_id != task.step_id
        or execution.status not in ACTIVE
    ):
        raise ValidationError(_("This step is not waiting for a validation."))
    function = get_function(task.step.function)
    actor = _actor(user)
    missing = function.ready_to_complete(task) if function else []
    if missing:
        raise ValidationError([_(m) for m in missing])
    rejected = outcome == TransitionOutcome.FAILURE
    if rejected and not task.step.outgoing.filter(outcome=TransitionOutcome.FAILURE).exists():
        raise ValidationError(_("This step has no error branch to follow."))
    task.assigned_to = task.assigned_to if task.assigned_to_id else actor
    task.status = TaskStatus.DONE
    task.started_at = task.started_at or timezone.now()
    task.completed_at = timezone.now()
    task.save(update_fields=["assigned_to", "status", "started_at", "completed_at", "updated_at"])
    _activity(task, actor, "rejected" if rejected else "validated")
    _enter(execution, _transition(task.step, outcome), actor)
    return task


def _cancel_appointments(tasks, reason=""):
    """Appointments of reset tasks («Criar agendamento», a pause's date…) still to
    happen are cancelled, never lost; ``reason`` is kept as their cancellation text."""
    from apps.requests.models import Appointment, AppointmentStatus

    changes = {"status": AppointmentStatus.CANCELLED, "updated_at": timezone.now()}
    if reason:
        changes["cancellation_text"] = reason
    Appointment.objects.filter(
        task__in=tasks,
        status__in=(
            AppointmentStatus.PENDING_APPROVAL,
            AppointmentStatus.SCHEDULED,
            AppointmentStatus.IN_PROGRESS,
        ),
    ).update(**changes)


#: Run on the tasks a restart deletes, before they are deleted.
RESTART_HOOKS = [_cancel_appointments]


@transaction.atomic
def restart_step(task_id, user):
    """Run a task's step again (managers only).

    The step may be the current one or one that already ran. Its earlier
    task(s), the open task(s) and every task of the steps that ran after it are
    deleted (they run again when the flow reaches them), then the step is
    entered afresh: a new task for people, or the function queued again. Notes
    on deleted tasks are kept (detached) and a work note records the restart.

    Raises:
        PermissionDenied: If the user cannot manage the step's offering.
        ValidationError: If the execution has finished or the step is Start/End.
    """
    from django.db.models import Q

    task = OfferingTask.objects.select_related(
        "step__offering__service", "step__service_offering__service"
    ).get(pk=task_id)
    execution = OfferingExecution.objects.select_for_update().get(pk=task.execution_id)
    step = task.step
    if not user_has_scoped_permission(user, "offering.manage", service=step.effective_service):
        raise PermissionDenied
    if execution.status not in ACTIVE:
        raise ValidationError(_("This execution has finished; its steps cannot be restarted."))
    if step.step_type in (StepType.START, StepType.END):
        raise ValidationError(_("This step cannot be restarted."))
    actor = _actor(user)
    first_run = (
        execution.tasks.filter(step=step).order_by("pk").values_list("pk", flat=True).first()
        or task.pk
    )
    doomed = list(
        execution.tasks.select_for_update(of=("self",))
        .filter(
            Q(status__in=OPEN_TASK_STATUSES)
            | Q(step=step)
            | Q(pk__gt=first_run)
            | Q(step__order__gt=step.order)
        )
        .select_related("step")
        .order_by("pk")
    )
    ExecutionNote.objects.filter(task__in=doomed).update(task=None)
    for hook in RESTART_HOOKS:
        hook(doomed)
    removed = ", ".join(f"{t.step.name} ({t.get_status_display()})" for t in doomed)
    OfferingTask.objects.filter(pk__in=[t.pk for t in doomed]).delete()
    ExecutionNote.objects.create(
        execution=execution,
        author=user,
        kind=ExecutionNote.Kind.WORK_NOTE,
        body=_("Step “%(step)s” restarted. Deleted tasks: %(tasks)s.")
        % {"step": step.name, "tasks": removed or "—"},
    )
    _enter(execution, step, actor)
    return execution


@transaction.atomic
def start_request_execution(request_obj, actor):
    from django.contrib.contenttypes.models import ContentType

    from apps.requests.models import Request

    Request.objects.select_for_update().get(pk=request_obj.pk)
    if OfferingExecution.objects.filter(
        subject_type=ContentType.objects.get_for_model(Request), subject_id=request_obj.pk
    ).exists():
        raise ValidationError(_("This request already has an execution."))
    offering = request_obj.offering
    if offering.status != OfferingStatus.ACTIVE or not offering.on_request:
        raise ValidationError(_("This offering is not available for requests."))
    starts = list(offering.steps.filter(step_type=StepType.START)[:2])
    if len(starts) != 1:
        raise ValidationError(_("This offering must have exactly one start step."))
    return _start(request_obj, offering, starts[0], actor)


def _start(request_obj, offering, start, actor):
    execution = OfferingExecution.objects.create(
        offering=offering,
        subject=request_obj,
        created_by=actor,
        status=ExecutionStatus.RUNNING,
        started_at=timezone.now(),
    )
    _enter(execution, start, actor)
    return execution


#: Executions that are over: moving the request to another offering leaves them alone.
FINISHED_EXECUTION_STATUSES = (
    ExecutionStatus.COMPLETED,
    ExecutionStatus.FAILED,
    ExecutionStatus.CANCELLED,
)


@transaction.atomic
def restart_request_execution(request_obj, offering, actor):
    """Move a request to another offering (or version) and start its plan over.

    The running execution is cancelled with its open tasks (kept in the history
    as «Cancelled: request moved to another offering»), and a new one starts at
    ``offering``'s Start step. The request's answers and files are kept.

    Args:
        request_obj: The ``Request``.
        offering: The ``ServiceOffering`` version to run: active or an older
            (deprecated) version, available on request.
        actor: The ``Person`` who moved it.

    Returns:
        The new ``OfferingExecution``.

    Raises:
        ValidationError: The offering is a draft, not available on request, or
            its plan has no single Start step.
    """
    from django.contrib.contenttypes.models import ContentType

    from apps.requests.models import Request

    if offering.status not in (OfferingStatus.ACTIVE, OfferingStatus.DEPRECATED):
        raise ValidationError(_("Only published versions can run requests."))
    if not offering.on_request:
        raise ValidationError(_("This offering is not available for requests."))
    starts = list(offering.steps.filter(step_type=StepType.START)[:2])
    if len(starts) != 1:
        raise ValidationError(_("This offering must have exactly one start step."))
    Request.objects.select_for_update().get(pk=request_obj.pk)
    now = timezone.now()
    running = OfferingExecution.objects.filter(
        subject_type=ContentType.objects.get_for_model(Request), subject_id=request_obj.pk
    ).exclude(status__in=FINISHED_EXECUTION_STATUSES)
    detail = f"{offering.name} v{offering.version}"[:255]
    # Its plan starts over: appointments still to happen are cancelled with it.
    _cancel_appointments(
        OfferingTask.objects.filter(execution__in=running),
        _("Request moved to %(offering)s.") % {"offering": detail},
    )
    for execution in running:
        for task in execution.tasks.filter(status__in=OPEN_TASK_STATUSES):
            task.status = TaskStatus.CANCELLED
            task.save(update_fields=["status", "updated_at"])
            _activity(task, actor, "offering_changed", detail)
        execution.status = ExecutionStatus.CANCELLED
        execution.completed_at = now
        execution.save(update_fields=["status", "completed_at", "updated_at"])
    request_obj.offering = offering
    request_obj.service = offering.service
    request_obj.save(update_fields=["offering", "service", "updated_at"])
    return _start(request_obj, offering, starts[0], actor)


@transaction.atomic
def _pause_appointment(task, execution, actor, starts_at):
    """The scheduled date of a pause, as an appointment of the execution's subject
    (request, incident, problem or change): shown under its «Process data»."""
    from apps.requests.models import Appointment, AppointmentParticipant

    appointment = Appointment.objects.create(
        subject_type_id=execution.subject_type_id,
        subject_id=execution.subject_id,
        task=task,
        kind=Appointment.Kind.PAUSE,
        title=task.step.name,
        starts_at=starts_at,
        created_by=actor,
    )
    if actor is not None:
        AppointmentParticipant.objects.create(
            appointment=appointment, person=actor, is_creator=True
        )
    return appointment


def parse_scheduled_for(raw):
    """The scheduled date of a pause «Waiting for a scheduled date»: required, not in the past.

    ``raw`` is a datetime or an ``<input type="datetime-local">`` value (local time).
    """
    from datetime import datetime

    value = raw
    if isinstance(raw, str):
        value = (
            forms.DateTimeField(
                input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"]
            ).to_python(raw.strip())
            if raw.strip()
            else None
        )
    if not isinstance(value, datetime):
        raise ValidationError(_("Choose the scheduled date."))
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    if value < timezone.now() - timedelta(minutes=1):
        raise ValidationError(_("The scheduled date cannot be in the past."))
    return value


# ----------------------------------------------------------------- task actions
#: Task states still open (the current step's task is one of them).
_OPEN_STATES = (
    TaskStatus.PENDING,
    TaskStatus.ASSIGNED,
    TaskStatus.IN_PROGRESS,
    TaskStatus.WAITING,
    TaskStatus.FAILED,
)
#: Actions where operators of the step's group count (``_ActionContext.in_group``).
_GROUP_ACTIONS = ("start", "pause", "edit_pause", "resume")


@dataclass
class _ActionContext:
    """What a task action works on: the locked task and execution, who acts and
    what they may do on the step's service."""

    task: OfferingTask
    execution: OfferingExecution
    user: object
    actor: Person
    can_manage: bool
    can_execute: bool
    in_group: bool


# Who may run an action (checked before anything else, raising PermissionDenied).
def _managers(ctx):
    return ctx.can_manage


def _executors(ctx):
    return ctx.can_execute


def _pausers(ctx):
    """Managers, the step's group, and the task's assignee."""
    return (
        ctx.can_manage
        or ctx.in_group
        or (ctx.can_execute and ctx.task.assigned_to_id == ctx.actor.pk)
    )


def _resumers(ctx):
    """A paused task: like pausing. Any other waiting task: managers."""
    return _pausers(ctx) if ctx.task.status == TaskStatus.WAITING else ctx.can_manage


@dataclass(frozen=True)
class _ActionRule:
    """One action: who may run it, whether it is allowed while the execution
    waits for a decision, whether it applies to an automatic (FUNCTION) step,
    and what it does."""

    who: object
    run: object
    when_waiting: bool = False
    on_function_step: bool = False


def _validate_pause(ctx, reason, scheduled_for):
    if reason not in {value for value, _ in PAUSABLE_REASONS}:
        raise ValidationError(_("Choose a valid pause reason."))
    if reason != PauseReason.SCHEDULED:
        return None
    scheduled = parse_scheduled_for(scheduled_for)
    if not ctx.execution.subject_type_id:
        raise ValidationError(_("This task has no record to schedule a date on."))
    return scheduled


def _do_pause(ctx, *, reason=None, scheduled_for=None, **_kw):
    task, execution = ctx.task, ctx.execution
    if execution.status != ExecutionStatus.RUNNING or task.status != TaskStatus.IN_PROGRESS:
        raise ValidationError(_("This task cannot be paused."))
    scheduled = _validate_pause(ctx, reason, scheduled_for)
    task.status = TaskStatus.WAITING
    task.save(update_fields=["status", "updated_at"])
    _activity(task, ctx.actor, "paused", reason)
    if scheduled:
        _pause_appointment(task, execution, ctx.actor, scheduled)
    execution.status = ExecutionStatus.WAITING
    execution.save(update_fields=["status", "updated_at"])


def _cancel_pause_appointment(appointment, comment):
    from apps.requests.models import AppointmentStatus

    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancellation_text = comment
    appointment.save(update_fields=["status", "cancellation_text", "updated_at"])


def _do_edit_pause(ctx, *, reason=None, comment=None, scheduled_for=None, **_kw):
    task, execution = ctx.task, ctx.execution
    if execution.status != ExecutionStatus.WAITING or task.status != TaskStatus.WAITING:
        raise ValidationError(_("This task cannot have its pause edited."))
    if reason not in {value for value, _ in PAUSABLE_REASONS}:
        raise ValidationError(_("Choose a valid pause reason."))
    comment = (comment or "").strip()
    if not comment:
        raise ValidationError(_("A comment is required to edit a pause."))
    if len(comment) > 4000:
        raise ValidationError(_("The comment must not exceed 4000 characters."))
    scheduled = _validate_pause(ctx, reason, scheduled_for)
    pause = task.current_pause
    if pause is None:
        raise ValidationError(_("This task has no active pause."))
    appointment = task.pause_appointment
    pause.detail = reason
    pause.save(update_fields=["detail", "updated_at"])
    if scheduled:
        if appointment is None:
            _pause_appointment(task, execution, ctx.actor, scheduled)
        elif timezone.localtime(appointment.starts_at) != scheduled:
            _cancel_pause_appointment(appointment, comment)
            _pause_appointment(task, execution, ctx.actor, scheduled)
    elif appointment:
        _cancel_pause_appointment(appointment, comment)
    _activity(task, ctx.actor, "pause_edited", comment, pause_reason=reason)


def _do_resume(ctx, **_kw):
    task, execution = ctx.task, ctx.execution
    if execution.status != ExecutionStatus.WAITING or task.status not in (
        TaskStatus.PENDING,
        TaskStatus.WAITING,
    ):
        raise ValidationError(_("This task cannot be resumed."))
    if task.status == TaskStatus.WAITING:
        task.status = TaskStatus.IN_PROGRESS
        task.save(update_fields=["status", "updated_at"])
    execution.status = ExecutionStatus.RUNNING
    execution.save(update_fields=["status", "updated_at"])
    _activity(task, ctx.actor, "resumed")


def _do_assign(ctx, *, assignee_id=None, **_kw):
    task = ctx.task
    if task.status not in (TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS):
        raise ValidationError(_("This task cannot be assigned now."))
    person = next((p for p in eligible_people(task.step) if str(p.pk) == str(assignee_id)), None)
    if person is None:
        raise ValidationError(_("Choose an eligible person."))
    if task.assigned_to_id == person.pk:
        raise ValidationError(_("This task is already assigned to that person."))
    task.assigned_to = person
    if task.status != TaskStatus.IN_PROGRESS:
        task.status = TaskStatus.ASSIGNED
    task.save(update_fields=["assigned_to", "status", "updated_at"])
    _activity(task, ctx.actor, "assigned", person.full_name)


def _do_claim(ctx, **_kw):
    # Any eligible person may take an unassigned task (a group's or the service's).
    task = ctx.task
    if task.status != TaskStatus.PENDING or task.assigned_to_id is not None:
        raise ValidationError(_("This task has already been claimed or assigned."))
    if ctx.actor.pk not in {person.pk for person in eligible_people(task.step)}:
        raise PermissionDenied
    task.assigned_to = ctx.actor
    task.status = TaskStatus.ASSIGNED
    task.save(update_fields=["assigned_to", "status", "updated_at"])
    _activity(task, ctx.actor, "claimed")


def _do_start(ctx, **_kw):
    # Only an assigned task starts. One assigned to someone else may be started by a
    # manager or an operator of the step's group; it stays assigned to its person.
    task = ctx.task
    on_behalf = task.assigned_to_id and task.assigned_to_id != ctx.actor.pk
    if not task.assigned_to_id:
        raise ValidationError(_("Select an eligible person before starting this task."))
    if task.status not in (TaskStatus.PENDING, TaskStatus.ASSIGNED) or (
        on_behalf and not (ctx.can_manage or ctx.in_group)
    ):
        raise ValidationError(_("This task cannot be started by you."))
    task.status = TaskStatus.IN_PROGRESS
    task.started_at = timezone.now()
    task.save(update_fields=["status", "started_at", "updated_at"])
    _activity(task, ctx.actor, "started")


def _check_finishable(ctx, *, from_pause):
    """Its assignee completes or fails it; a manager may do it for them. Only a
    task in progress — or, when completing, a paused one."""
    task = ctx.task
    allowed = (
        (TaskStatus.IN_PROGRESS, TaskStatus.WAITING) if from_pause else (TaskStatus.IN_PROGRESS,)
    )
    if task.status not in allowed or (
        task.assigned_to_id and task.assigned_to_id != ctx.actor.pk and not ctx.can_manage
    ):
        raise ValidationError(_("This task cannot be completed by you."))


def _do_complete(ctx, *, outcome=None, **_kw):
    task, execution = ctx.task, ctx.execution
    _check_finishable(ctx, from_pause=True)
    if task.status == TaskStatus.WAITING:  # completing a paused task resumes it first
        if execution.status != ExecutionStatus.WAITING:
            raise ValidationError(_("This task cannot be completed by you."))
        task.status = TaskStatus.IN_PROGRESS
        task.save(update_fields=["status", "updated_at"])
        execution.status = ExecutionStatus.RUNNING
        execution.save(update_fields=["status", "updated_at"])
        _activity(task, ctx.actor, "resumed")
    chosen = outcome if task.step.step_type == StepType.GATEWAY else TransitionOutcome.SUCCESS
    if chosen not in TransitionOutcome.values:
        raise ValidationError(_("Choose a valid transition."))
    target = _transition(task.step, chosen)
    task.status = TaskStatus.DONE
    if task.completed_at is None:
        task.completed_at = timezone.now()
    task.save(update_fields=["status", "completed_at", "updated_at"])
    _activity(task, ctx.actor, "completed", chosen)
    _enter(execution, target, ctx.actor)


def _do_fail(ctx, **_kw):
    task, execution = ctx.task, ctx.execution
    _check_finishable(ctx, from_pause=False)
    task.status = TaskStatus.FAILED
    task.completed_at = timezone.now()
    task.save(update_fields=["status", "completed_at", "updated_at"])
    execution.status = ExecutionStatus.WAITING
    execution.save(update_fields=["status", "updated_at"])
    _activity(task, ctx.actor, "failed")


def _decide(ctx, action, target):
    """A manager's decision on a blocked task: run the step again or follow
    its error branch."""
    task, execution = ctx.task, ctx.execution
    if task.status != TaskStatus.FAILED or execution.status != ExecutionStatus.WAITING:
        raise ValidationError(_("This task is not awaiting a decision."))
    target = target(task)
    task.status = TaskStatus.CANCELLED
    if task.completed_at is None:
        task.completed_at = timezone.now()
    task.save(update_fields=["status", "completed_at", "updated_at"])
    _activity(task, ctx.actor, action)
    _enter(execution, target, ctx.actor)


def _do_retry(ctx, **_kw):
    _decide(ctx, "retry", lambda task: task.step)


def _do_branch(ctx, **_kw):
    _decide(ctx, "branch", lambda task: _transition(task.step, TransitionOutcome.FAILURE))


def _do_unknown(ctx, **_kw):
    raise ValidationError(_("Unknown task action."))


#: Every task action, in one place: who may run it and when.
ACTIONS = {
    "pause": _ActionRule(who=_pausers, run=_do_pause),
    "edit_pause": _ActionRule(who=_pausers, run=_do_edit_pause, when_waiting=True),
    "resume": _ActionRule(who=_resumers, run=_do_resume, when_waiting=True),
    "assign": _ActionRule(who=_managers, run=_do_assign),
    "claim": _ActionRule(who=_executors, run=_do_claim),
    "start": _ActionRule(who=_executors, run=_do_start),
    "complete": _ActionRule(who=_executors, run=_do_complete, when_waiting=True),
    "fail": _ActionRule(who=_executors, run=_do_fail),
    "retry": _ActionRule(who=_managers, run=_do_retry, when_waiting=True, on_function_step=True),
    "branch": _ActionRule(who=_managers, run=_do_branch, when_waiting=True, on_function_step=True),
}
#: Any other action name: executors get «Unknown task action» after the common checks.
_UNKNOWN_ACTION = _ActionRule(who=_executors, run=_do_unknown)


@transaction.atomic
def task_action(
    task_id,
    user,
    action,
    *,
    assignee_id=None,
    outcome=None,
    reason=None,
    comment=None,
    scheduled_for=None,
):
    """Run ``action`` on a task (see ``ACTIONS`` for who may run what, and when).

    Checks, in this order: the user may act on the step's service at all
    (``PermissionDenied``), the rule's ``who`` (``PermissionDenied``), the task
    is the current step's latest open task, an automatic step only takes the
    actions that apply to it, and a waiting execution only the ones allowed
    while it waits (``ValidationError``); then the action's own checks and effects.
    ``restart`` is delegated to ``restart_step``.
    """
    if action == "restart":
        return restart_step(task_id, user)
    execution_id = OfferingTask.objects.values_list("execution_id", flat=True).get(pk=task_id)
    execution = OfferingExecution.objects.select_for_update().get(pk=execution_id)
    task = (
        OfferingTask.objects.select_for_update(of=("self",))
        .select_related("step__offering__service", "step__service_offering__service")
        .get(pk=task_id)
    )
    service = task.step.effective_service
    can_manage = user_has_scoped_permission(user, "offering.manage", service=service)
    can_execute = user_has_scoped_permission(user, "offering.execute", service=service)
    if not can_manage and not can_execute:
        raise PermissionDenied
    actor = _actor(user)
    # Operators of the step's group (``eligible_people``) may start a colleague's
    # task and pause or resume it, like its assignee and the managers.
    in_group = (
        can_execute
        and action in _GROUP_ACTIONS
        and actor.pk in {person.pk for person in eligible_people(task.step)}
    )
    ctx = _ActionContext(task, execution, user, actor, can_manage, can_execute, in_group)
    rule = ACTIONS.get(action, _UNKNOWN_ACTION)
    if not rule.who(ctx):
        raise PermissionDenied
    if execution.status not in ACTIVE or execution.current_step_id != task.step_id:
        raise ValidationError(_("This task is no longer the current step."))
    latest = (
        execution.tasks.filter(step_id=task.step_id, status__in=_OPEN_STATES)
        .order_by("-pk")
        .first()
    )
    if latest is None or latest.pk != task.pk:
        raise ValidationError(_("This task is no longer the current step."))
    if (
        task.step.step_type == StepType.FUNCTION
        and not rule.on_function_step
        # A function waiting for a person (e.g. «Criar agendamento») is taken by one.
        and not (action in ("claim", "assign") and awaiting_validation(task))
    ):
        raise ValidationError(_("This step runs automatically."))
    if execution.status == ExecutionStatus.WAITING and not rule.when_waiting:
        raise ValidationError(_("This execution is waiting for a manager decision."))
    return rule.run(
        ctx,
        assignee_id=assignee_id,
        outcome=outcome,
        reason=reason,
        comment=comment,
        scheduled_for=scheduled_for,
    )


@transaction.atomic
def add_execution_note(execution, user, body, *, kind=ExecutionNote.Kind.COMMENT, subject=None):
    """Add a note (comment or work note) to an execution, on its current open
    task. Only for people who see the execution; work notes not for its
    requester. With ``subject``, the execution must be that record's."""
    from django.contrib.contenttypes.models import ContentType
    from django.http import Http404
    from django.shortcuts import get_object_or_404

    from apps.offerings.selectors import execution_is_requester, visible_executions

    OfferingExecution.objects.select_for_update().get(pk=execution.pk)
    execution = get_object_or_404(visible_executions(user), pk=execution.pk)
    if subject is not None and (
        execution.subject_type_id != ContentType.objects.get_for_model(subject).pk
        or execution.subject_id != subject.pk
    ):
        raise Http404
    if kind == ExecutionNote.Kind.WORK_NOTE and execution_is_requester(execution, user):
        raise PermissionDenied
    task = None
    if execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.WAITING):
        task = (
            execution.tasks.filter(
                step_id=execution.current_step_id,
                status__in=(
                    TaskStatus.PENDING,
                    TaskStatus.ASSIGNED,
                    TaskStatus.IN_PROGRESS,
                    TaskStatus.WAITING,
                    TaskStatus.FAILED,
                ),
            )
            .order_by("-pk")
            .first()
        )
    return ExecutionNote.objects.create(
        execution=execution,
        task=task,
        author=user,
        body=body,
        kind=kind,
    )
