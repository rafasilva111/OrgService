"""Queries about service tasks and executions, shared by views and other apps
(who sees which tasks and executions, the steps of an execution, its log).

Not views: other apps import these directly (requests, incidents, dashboard,
citizen portal, WebSocket consumer)."""

from django.contrib.contenttypes.models import ContentType
from django.db.models import (
    Avg,
    DurationField,
    F,
    Q,
)
from django.utils.translation import gettext_lazy as _

from apps.common.mixins import (
    user_has_permission_code,
    user_has_scoped_permission,
    visible_services,
)
from apps.offerings.forms import ExecutionNoteForm
from apps.offerings.models import (
    PAUSABLE_REASONS,
    ExecutionNote,
    ExecutionStatus,
    OfferingExecution,
    OfferingStep,
    OfferingTask,
    PauseReason,
    StepType,
    TaskActivity,
    TaskStatus,
)


def execution_visible_services(user):
    from apps.services.models import Service

    return visible_services(user).filter(pk__in=Service.objects.visible_to(user, "offering.view"))


def task_services(user):
    from apps.services.models import Service

    return Service.objects.visible_to(user, "offering.execute") | Service.objects.visible_to(
        user, "offering.manage"
    )


TASK_SCOPES = ("mine", "service", "organization", "all")


def member_organizations(user):
    """Organizations (with their subtrees) where the user holds an active membership."""
    from apps.organizations.models import Organization, OrganizationMembership

    if getattr(user, "is_superuser", False):
        return Organization.objects.alive()
    paths = OrganizationMembership.objects.filter(
        person__user=user,
        person__active=True,
        person__deleted_at__isnull=True,
        active=True,
        organization__active=True,
        organization__deleted_at__isnull=True,
    ).values_list("organization__path", flat=True)
    subtree = Q(pk__in=[])
    for path in set(paths):
        subtree |= Q(path__descendants=path)
    return Organization.objects.alive().filter(subtree)


def pause_reason_choices():
    return [*PauseReason.choices, ("OTHER", _("Other or unspecified"))]


def step_task_filters(step):
    """Task list filters that drill down from a step page to its tasks."""
    service = step.service_offering.service if step.service_offering_id else step.offering.service
    return {
        "scope": "all",
        "organization": service.organization_id,
        "service": service.pk,
        "step": step.pk,
    }


def task_service_choices(view):
    return [
        (str(service.pk), service.name)
        for service in task_services(view.request.user).order_by("name")
    ]


def actionable_tasks(user):
    """Ongoing tasks the user may act on. The filter is built once per request
    (it costs three queries); each call still returns a fresh queryset."""
    from apps.common.permission_cache import request_memo

    visible = request_memo(("actionable_tasks_q", user.pk), lambda: _actionable_filter(user))
    return ongoing_service_tasks(user).filter(visible)


def _actionable_filter(user):
    from apps.people.models import Person
    from apps.services.models import Service, ServiceActor

    managed = Service.objects.visible_to(user, "offering.manage")
    executable = Service.objects.visible_to(user, "offering.execute")
    person = Person.objects.filter(user=user, active=True, deleted_at__isnull=True).first()

    def service_filter(services):
        return Q(step__service_offering__service__in=services) | Q(
            step__service_offering__isnull=True, step__offering__service__in=services
        )

    visible = service_filter(managed)
    if person is not None:
        executable_ids = set(executable.values_list("pk", flat=True))
        groups = set(
            ServiceActor.objects.filter(
                person=person,
                service_id__in=executable_ids,
                active=True,
                role__active=True,
                role__deleted_at__isnull=True,
            ).values_list("service_id", "role_id")
        )
        visible |= service_filter(executable) & (
            Q(assigned_to=person) | Q(assigned_to__isnull=True, step__responsible_role__isnull=True)
        )
        for service_id, role_id in groups:
            visible |= service_filter([service_id]) & Q(
                step__responsible_role_id=role_id, assigned_to__isnull=True
            )
    return visible


def ongoing_service_tasks(user):
    services = task_services(user)
    service_filter = Q(step__service_offering__service__in=services) | Q(
        step__service_offering__isnull=True, step__offering__service__in=services
    )
    return OfferingTask.objects.filter(
        execution__status__in=(ExecutionStatus.RUNNING, ExecutionStatus.WAITING),
        execution__current_step_id=F("step_id"),
        status__in=(
            TaskStatus.PENDING,
            TaskStatus.ASSIGNED,
            TaskStatus.IN_PROGRESS,
            TaskStatus.WAITING,
            TaskStatus.FAILED,
        ),
    ).filter(service_filter)


def task_assignee_choices(view):
    from apps.people.models import Person

    return [
        (str(pk), name)
        for pk, name in Person.objects.filter(
            pk__in=view.get_base_queryset().values("assigned_to_id")
        )
        .order_by("full_name", "pk")
        .values_list("pk", "full_name")
    ]


def task_step_choices(view):
    """Steps of the listed tasks, labelled "<offering> v<version> · <step>".

    A delegated step is labelled with its delegated offering: the workers it is
    delegated to must not learn the parent offering's name.
    """
    steps = OfferingStep.objects.filter(
        pk__in=view.get_base_queryset().values("step_id")
    ).select_related("offering", "service_offering")
    choices = []
    for step in steps:
        offering = step.service_offering or step.offering
        label = f"{offering.name} v{step.offering.version} · {step.name}"
        choices.append((str(step.pk), label, (offering.name.casefold(), step.order, step.pk)))
    return [(pk, label) for pk, label, _key in sorted(choices, key=lambda choice: choice[2])]


def task_role_choices(view):
    from apps.access.models import Role

    return [
        (str(pk), name)
        for pk, name in Role.objects.filter(
            pk__in=view.get_base_queryset().values("step__responsible_role_id")
        )
        .order_by("name", "pk")
        .values_list("pk", "name")
    ]


def visible_executions(user):
    from apps.requests.models import Request

    owner_access = Q(pk__in=[])
    if user_has_permission_code(user, "offering.view"):
        owner_access = Q(offering__service__in=execution_visible_services(user))
    delegated_access = Q(pk__in=actionable_tasks(user).values("execution_id"))
    requester_access = Q(
        subject_type=ContentType.objects.get_for_model(Request),
        subject_id__in=Request.objects.filter(
            requester__user=user, requester__active=True, requester__deleted_at__isnull=True
        ).values("pk"),
    )
    return OfferingExecution.objects.filter(
        owner_access | delegated_access | requester_access
    ).select_related("offering", "offering__service", "created_by", "current_step")


def execution_is_requester(execution, user):
    from apps.requests.models import Request

    return execution.subject_type_id == ContentType.objects.get_for_model(Request).pk and (
        Request.objects.filter(
            pk=execution.subject_id,
            requester__user=user,
            requester__active=True,
            requester__deleted_at__isnull=True,
        ).exists()
    )


def execution_delegated_only(execution, user):
    return not (
        user_has_permission_code(user, "offering.view")
        and execution_visible_services(user).filter(pk=execution.offering.service_id).exists()
        or execution_is_requester(execution, user)
    )


def _step_statistics(steps, execution):
    """Average durations on each step, and on the End step the average elapsed
    time of completed executions and the total SLA (owning-service viewers)."""
    from apps.offerings.deadlines import complete_path_sla_minutes
    from apps.offerings.step_duration import add_step_averages

    add_step_averages(steps, execution.offering)
    end_steps = [step for step in steps if step.step_type == StepType.END]
    if not end_steps:
        return
    average = OfferingExecution.objects.filter(
        offering=execution.offering,
        status=ExecutionStatus.COMPLETED,
        started_at__isnull=False,
        completed_at__gte=F("started_at"),
    ).aggregate(average=Avg(F("completed_at") - F("started_at"), output_field=DurationField()))[
        "average"
    ]
    total_sla = complete_path_sla_minutes(execution.offering)
    for step in end_steps:
        step.show_execution_summary = True
        step.average_execution_elapsed = average
        step.total_sla_minutes = total_sla


def _task_permissions(task, execution, user, actor_id):
    """What ``user`` may do on ``task`` (flags read by the steps panel), plus
    its history, outcomes and state."""
    from apps.offerings.execution import eligible_people

    task.history = list(task.activities.select_related("actor").exclude(action="pause_edited"))
    service = task.step.effective_service
    eligible = eligible_people(task.step)
    eligible_ids = {person.pk for person in eligible}
    task.can_execute = user_has_scoped_permission(user, "offering.execute", service=service) and (
        not task.assigned_to_id or task.assigned_to_id == actor_id
    )
    task.can_manage = user_has_scoped_permission(user, "offering.manage", service=service)
    in_group = actor_id in eligible_ids
    task.can_pause_resume = (
        task.can_manage
        or in_group
        or (
            task.can_execute and task.assigned_to_id is not None and task.assigned_to_id == actor_id
        )
    )
    task.can_complete = task.can_execute or task.can_manage
    # Start: its assignee, or — for a task assigned to someone else — a
    # manager or an operator of the step's group (it stays assigned).
    task.can_start = task.can_execute or (
        task.assigned_to_id is not None and (task.can_manage or in_group)
    )
    task.eligible = (
        [person for person in eligible if person.pk != task.assigned_to_id]
        if task.can_manage
        else []
    )
    task.can_claim = (
        task.can_execute
        and task.status == TaskStatus.PENDING
        and task.assigned_to_id is None
        and actor_id in eligible_ids
    )
    task.is_current = execution.current_step_id == task.step_id and task.status not in (
        TaskStatus.DONE,
        TaskStatus.CANCELLED,
    )
    task.outcomes = list(task.step.outgoing.select_related("to_step").all())
    # FUNCTION steps: the broker could not be reached since the function started.
    task.queue_failed = task.status == TaskStatus.IN_PROGRESS and any(
        event.action == "queue_failed" for event in task.history
    )


def _mark_inline_restart(task, execution, steps):
    """A step's current task shows «Restart step» in its row of buttons, on the
    right (instead of under the step): mark the step object the template iterates.
    Manual and automatic (function) steps alike."""
    if (
        task.is_current
        and task.can_manage
        and task.step.step_type
        in (StepType.TASK, StepType.APPROVAL, StepType.GATEWAY, StepType.FUNCTION)
        and execution.status in (ExecutionStatus.RUNNING, ExecutionStatus.WAITING)
    ):
        for shown in steps:
            if shown.pk == task.step_id:
                shown.inline_restart = True


def execution_step_tasks(execution, user, delegated_only):
    """``[(step, [task, …])]`` for an execution's steps panel: every step in
    order (only the current one for delegated workers), each with its tasks
    annotated with what ``user`` may do on them."""
    from apps.people.models import Person

    actor_id = Person.objects.filter(user=user).values_list("pk", flat=True).first()
    steps = list(execution.offering.steps.order_by("order", "pk"))
    tasks = execution.tasks.select_related("step", "assigned_to").order_by(
        "step__order", "started_at", "pk"
    )
    if delegated_only:
        tasks = tasks.filter(pk__in=actionable_tasks(user).values("pk"))
        steps = [execution.current_step] if execution.current_step else []
    if execution_visible_services(user).filter(pk=execution.offering.service_id).exists():
        _step_statistics(steps, execution)
    tasks_by_step = {step.pk: [] for step in steps}
    for task in tasks:
        if task.step_id not in tasks_by_step:
            steps.append(task.step)
            tasks_by_step[task.step_id] = []
        tasks_by_step[task.step_id].append(task)
        _task_permissions(task, execution, user, actor_id)
        _mark_inline_restart(task, execution, steps)
    return [(step, tasks_by_step[step.pk]) for step in steps]


def execution_subject_context(user, subject, return_url, *, include_log=False):
    execution = (
        visible_executions(user)
        .filter(subject_type=ContentType.objects.get_for_model(subject), subject_id=subject.pk)
        # The latest: a request moved to another version keeps its cancelled ones.
        .order_by("-created_at", "-pk")
        .first()
    )
    if execution is None:
        return {}
    delegated_only = execution_delegated_only(execution, user)
    step_tasks = execution_step_tasks(execution, user, delegated_only)
    current_task = max(
        (
            task
            for step, tasks in step_tasks
            if step.pk == execution.current_step_id
            for task in tasks
            if task.status
            in (
                TaskStatus.PENDING,
                TaskStatus.ASSIGNED,
                TaskStatus.IN_PROGRESS,
                TaskStatus.WAITING,
                TaskStatus.FAILED,
            )
        ),
        key=lambda task: task.pk,
        default=None,
    )
    context = {
        "execution": execution,
        "delegated_only": delegated_only,
        "step_tasks": step_tasks,
        "show_step_averages": any(
            getattr(step, "show_average_duration", False) for step, _ in step_tasks
        ),
        "current_task": current_task,
        "task_return_url": return_url,
        "pause_reasons": PAUSABLE_REASONS,
    }
    if include_log:
        context["log_entries"] = execution_log_entries(execution, user, delegated_only)
        context["note_form"] = ExecutionNoteForm(
            allow_work_notes=not execution_is_requester(execution, user)
        )
    return context


def execution_log_entries(execution, user, delegated_only):
    from apps.people.models import user_display_name

    notes = execution.notes.select_related("author", "author__person", "task")
    activities = TaskActivity.objects.filter(task__execution=execution).select_related(
        "actor", "task"
    )
    if delegated_only:
        visible_tasks = actionable_tasks(user).filter(execution=execution)
        notes = notes.filter(task__in=visible_tasks)
        activities = activities.filter(task__in=visible_tasks)
    if execution_is_requester(execution, user):
        notes = notes.exclude(kind=ExecutionNote.Kind.WORK_NOTE)

    entries = [*notes, *activities]
    from apps.requests.models import Request, RequestComment

    if execution.subject_type_id == ContentType.objects.get_for_model(Request).pk:
        comments = RequestComment.objects.filter(request_id=execution.subject_id).select_related(
            "author"
        )
        for comment in comments:
            comment.message_type = ExecutionNote.Kind.COMMENT.label
            comment.author_display = comment.author.full_name if comment.author else "—"
        entries.extend(comments)

    for entry in entries:
        if isinstance(entry, ExecutionNote):
            entry.message_type = entry.get_kind_display()
            entry.author_display = user_display_name(entry.author)
    return sorted(entries, key=lambda entry: (entry.created_at, entry.pk), reverse=True)
