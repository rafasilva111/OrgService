"""The service task queue (Service Offerings › Service tasks)."""

from dataclasses import replace

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import (
    Case,
    CharField,
    Exists,
    OuterRef,
    Q,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.http import Http404
from django.utils.translation import gettext_lazy as _

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.mixins import user_has_permission_code
from apps.common.tables.config import Column, Filter, FilterKind, TableConfig
from apps.common.tables.filters import organization_column
from apps.common.tables.views import TableView
from apps.offerings.models import (
    OfferingTask,
    PauseReason,
    ServiceOffering,
    TaskActivity,
    TaskStatus,
)
from apps.offerings.selectors import (
    TASK_SCOPES,
    actionable_tasks,
    execution_visible_services,
    member_organizations,
    ongoing_service_tasks,
    pause_reason_choices,
    task_assignee_choices,
    task_role_choices,
    task_service_choices,
    task_services,
    task_step_choices,
)


class OfferingTaskListView(LoginRequiredMixin, BreadcrumbsMixin, TableView):
    model = OfferingTask
    template_name = "offerings/tasks.html"
    breadcrumb_title = _("Service tasks")
    table_config = TableConfig(
        key="offering_tasks",
        columns=[
            Column(
                "title",
                _("Task"),
                sortable=True,
                searchable=True,
                template="offerings/task_link.html",
            ),
            organization_column(
                key="responsible_organization_name",
                lookups=("responsible_organization_path",),
            ),
            Column(
                "responsible_service_name",
                _("Service"),
                sortable=True,
                searchable=True,
                filter=Filter(
                    FilterKind.CHOICE,
                    param="service",
                    lookup="responsible_service_id",
                    choices_callable=task_service_choices,
                ),
            ),
            Column(
                "status",
                _("Status"),
                sortable=True,
                filter=Filter(FilterKind.CHOICE, choices=TaskStatus.choices),
                template="offerings/task_status.html",
            ),
            Column("assigned_to.full_name", _("Assigned to"), sortable=True, searchable=True),
            Column("deadline", _("Deadline"), sortable=True, filter=Filter(FilterKind.DATERANGE)),
            Column("created_at", _("Created"), sortable=True, filter=Filter(FilterKind.DATERANGE)),
        ],
        default_sort="-created_at",
        caption=_("Service tasks"),
        empty_headline=_("No tasks in your services."),
    )
    service_filter_field = "responsible_service"

    def get_table_config(self):
        config = super().get_table_config()
        if getattr(self, "task_scope", None) not in TASK_SCOPES:
            return config
        # "My actionable tasks" are already narrowed to what I can execute, so
        # an assignee filter only makes sense on the wider tabs.
        assignee_columns = (
            [
                Column(
                    "assigned_to_id",
                    _("Assigned to"),
                    visible=False,
                    filter=Filter(
                        FilterKind.CHOICE,
                        param="assignee",
                        choices_callable=task_assignee_choices,
                    ),
                )
            ]
            if self.task_scope != "mine"
            else []
        )
        columns = [
            *config.columns,
            *assignee_columns,
            Column(
                "step.responsible_role_id",
                _("Responsible role"),
                visible=False,
                filter=Filter(
                    FilterKind.CHOICE,
                    param="role",
                    choices_callable=task_role_choices,
                ),
            ),
            Column(
                "step_id",
                _("Step"),
                visible=False,
                filter=Filter(
                    FilterKind.CHOICE,
                    param="step",
                    choices_callable=task_step_choices,
                ),
            ),
            Column(
                "pause_reason_match",
                _("Pause reason"),
                visible=False,
                filter=Filter(
                    FilterKind.CHOICE,
                    param="pause_reason",
                    choices_callable=lambda view: pause_reason_choices(),
                ),
            ),
        ]
        return replace(config, columns=columns)

    def get_queryset(self):
        requested_scope = self.request.GET.get("scope")
        self.task_scope = requested_scope if requested_scope in TASK_SCOPES else "mine"
        pause_reason = self.request.GET.get("pause_reason", "")
        if pause_reason and pause_reason not in dict(pause_reason_choices()):
            raise Http404
        for key in ("assignee", "role", "step"):
            value = self.request.GET.get(key, "")
            if value:
                try:
                    if not 0 < int(value) <= 9223372036854775807:
                        raise ValueError
                except ValueError as exc:
                    raise Http404 from exc
        # The header's selection pre-fills the filter drawer (choosing "All"
        # there opts out; explicit ?service=/?organization= links override it):
        # the personal and service tabs take service and organization, the
        # organization tab only the organization, and "All tasks" neither.
        self.use_header_scope = self.task_scope != "all"
        self.use_header_service_scope = self.task_scope in ("mine", "service")
        return super().get_queryset()

    def scope_tasks(self, scope):
        """Tasks behind a tab: current and past ones alike.

        Each wider tab contains the narrower ones: "All tasks" is everything I
        may view plus my service and personal tasks, and "my organization"
        narrows that to my organizations' subtrees.
        """
        user = self.request.user
        viewable = OfferingTask.objects.filter(
            execution__offering__in=ServiceOffering.objects.visible_to(user, "offering.view"),
            execution__offering__service__in=execution_visible_services(user),
        )
        if scope == "all":
            return OfferingTask.objects.filter(
                Q(pk__in=viewable)
                | Q(pk__in=self.scope_tasks("service"))
                | Q(pk__in=self.scope_tasks("mine"))
            )
        if scope == "organization":
            organizations = member_organizations(user)
            return self.scope_tasks("all").filter(
                Q(step__service_offering__service__organization__in=organizations)
                | Q(
                    step__service_offering__isnull=True,
                    step__offering__service__organization__in=organizations,
                )
            )
        tasks = ongoing_service_tasks(user) if scope == "service" else actionable_tasks(user)
        if scope == "mine":
            history = viewable.filter(assigned_to__user=user)
        else:
            services = task_services(user)
            history = viewable.filter(
                Q(step__service_offering__service__in=services)
                | Q(
                    step__service_offering__isnull=True,
                    step__offering__service__in=services,
                )
            )
        return OfferingTask.objects.filter(Q(pk__in=tasks) | Q(pk__in=history))

    def get_base_queryset(self):
        tasks = self.scope_tasks(self.task_scope)
        # "Paused at least once for <reason>": the annotation equals the
        # requested reason on matching tasks, so the drawer's choice filter can
        # select them. "OTHER" covers pauses without a known reason.
        pause_reason = self.request.GET.get("pause_reason", "")
        if pause_reason in dict(pause_reason_choices()):
            paused = TaskActivity.objects.filter(task=OuterRef("pk"), action="paused")
            paused = (
                paused.exclude(detail__in=PauseReason.values)
                if pause_reason == "OTHER"
                else paused.filter(detail=pause_reason)
            )
            tasks = tasks.annotate(
                pause_reason_match=Case(
                    When(Exists(paused), then=Value(pause_reason)),
                    default=Value(""),
                    output_field=CharField(),
                )
            )
        else:
            tasks = tasks.annotate(pause_reason_match=Value("", output_field=CharField()))
        return tasks.annotate(
            responsible_service_id=Coalesce(
                "step__service_offering__service_id", "step__offering__service_id"
            ),
            responsible_service_name=Coalesce(
                "step__service_offering__service__name", "step__offering__service__name"
            ),
            responsible_organization_name=Coalesce(
                "step__service_offering__service__organization__name",
                "step__offering__service__organization__name",
            ),
            responsible_organization_path=Coalesce(
                "step__service_offering__service__organization__path",
                "step__offering__service__organization__path",
            ),
        ).select_related("assigned_to")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = self.request.GET.copy()
        query.pop("scope", None)
        query.pop("page", None)
        context["task_scope"] = getattr(self, "task_scope", "mine")
        context["can_view_calendar"] = user_has_permission_code(self.request.user, "offering.view")
        context["task_scope_query"] = query.urlencode()
        context["task_preserved_filters"] = [
            (key, self.request.GET[key]) for key in ("scope",) if self.request.GET.get(key)
        ]
        return context
