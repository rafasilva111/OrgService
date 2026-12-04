"""Service offerings: the list, the calendar of scheduled runs and an offering's detail."""

from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib.contenttypes.models import ContentType
from django.core.paginator import Paginator
from django.db.models import (
    Avg,
    DurationField,
    F,
    Q,
)
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.dialogs import DialogChoice, choice_dialog
from apps.common.durations import humanize_minutes
from apps.common.mixins import (
    PermissionRequiredMixin,
    ScopedDetailView,
    selected_service_pk,
    visible_services,
)
from apps.common.tables.config import Column, Filter, FilterKind, TableConfig
from apps.common.tables.filters import service_column
from apps.common.tables.views import TableView
from apps.common.templatetags.ui import pill_class
from apps.offerings.builder import (
    annotate_flow,
    steps_queryset,
)
from apps.offerings.forms import (
    manageable_services,
)
from apps.offerings.models import (
    ExecutionStatus,
    OfferingStatus,
    OfferingStep,
    OfferingTask,
    ServiceOffering,
    ServiceOfferingType,
    TaskStatus,
)
from apps.offerings.request_form import (
    answers_form_for,
)
from apps.offerings.selectors import execution_visible_services, step_task_filters


def offering_type_choices(view):
    return [(str(t.pk), t.name) for t in ServiceOfferingType.objects.order_by("name")]


ACTIVE_STATUS_CHOICES = tuple(
    c for c in OfferingStatus.choices if c[0] != OfferingStatus.DEPRECATED
)


EDITOR_MODES = ("form", "flow")


def editor_mode(value):
    """The builder's editor: ``form`` (step list, the default) or ``flow`` (flowchart)."""
    return value if value in EDITOR_MODES else "form"


def editor_url(url, mode):
    return f"{url}?editor=flow" if editor_mode(mode) == "flow" else url


def editor_dialog(url):
    """Choice dialog «Form or flowchart?» before opening the builder at ``url``.

    The same config serves the «New version» form, which posts the chosen value
    as ``editor`` instead of following the ``href``.
    """
    return choice_dialog(
        _("How do you want to build the work plan?"),
        [
            DialogChoice(
                "form",
                _("Form"),
                _("Steps as a list, one card per step. Quick for short, mostly linear plans."),
                icon="list-form",
                href=editor_url(url, "form"),
            ),
            DialogChoice(
                "flow",
                _("Flowchart"),
                _("Drag steps on a canvas and connect them. Clearer for branches and error paths."),
                icon="flowchart",
                href=editor_url(url, "flow"),
            ),
        ],
        message=_("Both edit the same plan, so you can switch at any time."),
    )


class ServiceOfferingListView(BreadcrumbsMixin, PermissionRequiredMixin, TableView):
    model = ServiceOffering
    template_name = "offerings/index.html"
    platform_codes = ("offering.view",)
    table_config = TableConfig(
        key="offerings",
        columns=[
            Column("name", _("Service Offering"), sortable=True, searchable=True),
            Column(
                "offering_type.name",
                _("Type"),
                sortable=True,
                filter=Filter(
                    FilterKind.CHOICE,
                    param="type",
                    lookup="offering_type_id",
                    choices_callable=offering_type_choices,
                ),
            ),
            service_column(),
            Column(
                "status",
                _("Status"),
                sortable=True,
                filter=Filter(FilterKind.CHOICE, choices=ACTIVE_STATUS_CHOICES),
                template="partials/pill.html",
            ),
            Column("sla_minutes", _("SLA"), sortable=True, template="offerings/_sla_cell.html"),
            Column(
                "average_elapsed_duration",
                _("Average elapsed time"),
                sortable=True,
                template="offerings/_duration_cell.html",
            ),
            Column("version", _("Version"), sortable=True),
            Column("updated_at", _("Updated"), sortable=True, filter=Filter(FilterKind.DATERANGE)),
        ],
        default_sort="-version",
        caption="Service Offerings",
        empty_headline="No offerings in scope",
        empty_body="Service Offering definitions for services you can see will appear here.",
        row_url_name="offerings:detail",
    )
    breadcrumb_title = _("Service Offerings")
    service_filter_field = "service"
    organization_filter_fields = ("service__organization",)

    def get_base_queryset(self):
        return (
            ServiceOffering.objects.visible_to(self.request.user, "offering.view")
            .select_related("service", "offering_type")
            .annotate(
                average_elapsed_duration=Avg(
                    F("executions__completed_at") - F("executions__created_at"),
                    filter=Q(
                        service__in=visible_services(self.request.user),
                        executions__status=ExecutionStatus.COMPLETED,
                        executions__completed_at__gte=F("executions__created_at"),
                    ),
                    output_field=DurationField(),
                )
            )
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["editor_dialog"] = editor_dialog(reverse("offerings:create"))
        return ctx


class OfferingCalendarView(BreadcrumbsMixin, PermissionRequiredMixin, TemplateView):
    platform_codes = ("offering.view",)
    template_name = "offerings/calendar.html"
    breadcrumb_title = _("Appointments")
    breadcrumb_parent = (_("Service tasks"), "offerings:tasks")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pk = selected_service_pk(self.request.user, self.request.session)
        context["calendar_service"] = visible_services(self.request.user).filter(pk=pk).first()
        return context


class OfferingCalendarEventsView(PermissionRequiredMixin, View):
    platform_codes = ("offering.view",)

    def get(self, request):
        def date_param(key):
            value = request.GET.get(key, "")
            try:
                parsed = parse_datetime(value)
                return parsed.date() if parsed else parse_date(value)
            except ValueError:
                return None

        start, end = date_param("start"), date_param("end")
        if (
            not start
            or not end
            or start < date(1900, 1, 1)
            or end > date(9998, 12, 31)
            or not 0 < (end - start).days <= 62
        ):
            return JsonResponse(
                {"error": str(_("Select a valid calendar date range."))}, status=400
            )

        service_pk = selected_service_pk(request.user, request.session)
        if service_pk is None:
            return JsonResponse([], safe=False)
        scope = request.GET.get("scope", "team")
        if scope not in ("team", "mine"):
            return JsonResponse({"error": str(_("Select a valid calendar filter."))}, status=400)
        events = (
            calendar_recurring_requests(request.user, service_pk, start, end)
            if scope == "team"
            else []
        )
        events.extend(calendar_appointments(request.user, service_pk, start, end, scope))
        return JsonResponse(events, safe=False)


def calendar_recurring_requests(user, service_pk, start, end):
    """The requests of recurring offerings in the selected service (created
    ``recurrence_lead_days`` ahead, status SCHEDULED, then run on their date):
    all-day, from their date for the offering's SLA (at least a day).

    Only requests: the schedule's later dates show once their request exists.
    """
    from apps.offerings.models import ScheduledOccurrence
    from apps.requests.views import visible_requests

    longest = (
        ServiceOffering.objects.filter(service_id=service_pk, on_schedule=True)
        .order_by("-sla_minutes")
        .values_list("sla_minutes", flat=True)
        .first()
    )
    lookback = max(1, ((longest or 0) + 1439) // 1440)
    occurrences = (
        ScheduledOccurrence.objects.filter(
            request__in=visible_requests(user).filter(service_id=service_pk),
            scheduled_date__lt=end,
            scheduled_date__gte=start - timedelta(days=min(lookback, (start - date.min).days)),
        )
        .select_related("request__offering")
        .order_by("scheduled_date", "pk")
    )
    events = []
    for occurrence in occurrences:
        req = occurrence.request
        sla = req.offering.sla_minutes if req.offering_id else None
        days = max(1, ((sla or 0) + 1439) // 1440)
        event_end = occurrence.scheduled_date + timedelta(
            days=min(days, (date.max - occurrence.scheduled_date).days)
        )
        if event_end <= start:
            continue
        events.append(
            {
                "title": req.title,
                "start": occurrence.scheduled_date.isoformat(),
                "end": event_end.isoformat(),
                "allDay": True,
                "url": reverse("requests:detail", args=[req.pk]),
                "extendedProps": {
                    "sla": humanize_minutes(sla, max_parts=3),
                    "kind": "recurring",
                    "status": req.get_status_display(),
                    "pill": pill_class("RECURRING"),
                },
            }
        )
    return events


def calendar_appointments(user, service_pk, start, end, scope):
    """Appointments of requests the user may open, in the selected service.

    Only requests: incidents, problems and changes show their appointments on their own page.
    """
    from apps.requests.models import Appointment, Request
    from apps.requests.views import visible_requests

    requests = visible_requests(user)
    request_type = ContentType.objects.get_for_model(Request).pk
    visible = Q(subject_type_id=request_type, subject_id__in=requests.values("pk")) & (
        Q(task__step__service_offering__service_id=service_pk)
        | Q(task__step__service_offering__isnull=True, task__step__offering__service_id=service_pk)
        | Q(task__isnull=True, subject_id__in=requests.filter(service_id=service_pk).values("pk"))
    )
    start_at = timezone.make_aware(datetime.combine(start, time.min))
    end_at = timezone.make_aware(datetime.combine(end, time.min))
    appointments = Appointment.objects.filter(visible, starts_at__lt=end_at).filter(
        Q(ends_at__gt=start_at) | Q(ends_at__isnull=True, starts_at__gte=start_at)
    )
    if scope == "mine":
        appointments = appointments.filter(
            Q(participants__person__user=user)
            | Q(created_by__user=user)
            | Q(task__assigned_to__user=user)
        ).distinct()
    return [
        {
            "title": appointment.title,
            "start": timezone.localtime(appointment.starts_at).isoformat(),
            "end": timezone.localtime(appointment.ends_at).isoformat()
            if appointment.ends_at
            else None,
            "allDay": False,
            "url": reverse("requests:detail", args=[appointment.subject_id]),
            "extendedProps": {
                "kind": "appointment",
                "status": appointment.get_status_display(),
                # Colour and tooltip on the calendar page.
                "status_code": appointment.status,
                "type": appointment.kind,
                "subject": getattr(appointment.subject, "title", "")
                or str(appointment.subject or ""),
                "location": appointment.location,
                # The app's status colours (ui.pill_class); a scheduled pause is amber.
                "pill": pill_class(appointment.colour_key),
            },
        }
        for appointment in appointments.prefetch_related("subject").order_by("starts_at", "pk")
    ]


class ServiceOfferingDetailView(BreadcrumbsMixin, ScopedDetailView):
    model = ServiceOffering
    template_name = "offerings/detail.html"
    context_object_name = "offering"
    scope_action = "offering.view"

    def get_breadcrumb_title(self) -> str:
        return f"{self.object.name} v{self.object.version}"

    def get_queryset(self):
        return super().get_queryset().select_related("service", "offering_type")

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if request.headers.get("HX-Request") and request.GET.get("step"):
            if request.GET.get("person"):
                actors = self.get_actors_context()
                return render(
                    request,
                    "offerings/_person_recent_tasks.html",
                    self.get_person_tasks_context(actors["selected_step"]),
                )
            actors = self.get_actors_context()
            if request.headers.get("HX-Target") == "eligible_actors-wrap" or request.GET.get(
                "page"
            ):
                return render(request, "core/tables/_table.html", actors)
            return render(
                request,
                "offerings/_step_insights.html",
                {
                    "actors_context": actors,
                    "pause_context": self.get_pause_context(actors["selected_step"]),
                },
            )
        context = self.get_context_data(object=self.object)
        return self.render_to_response(context)

    def get_actors_context(self):
        from apps.offerings.execution import eligible_people
        from apps.offerings.step_duration import MANUAL_STEPS, add_person_step_statistics

        if (
            not execution_visible_services(self.request.user)
            .filter(pk=self.object.service_id)
            .exists()
        ):
            raise Http404
        try:
            step_id = int(self.request.GET.get("step", ""))
        except ValueError as exc:
            raise Http404 from exc
        if not 0 < step_id <= 9223372036854775807:
            raise Http404
        step = get_object_or_404(
            OfferingStep.objects.select_related(
                "offering__service", "service_offering__service", "responsible_role"
            ),
            offering=self.object,
            pk=step_id,
        )
        people = eligible_people(step) if step.step_type in MANUAL_STEPS else []
        people = sorted(people, key=lambda person: (person.full_name.casefold(), person.pk))
        paginator = Paginator(people, 10)
        page = paginator.get_page(self.request.GET.get("page"))
        add_person_step_statistics(page.object_list, step)
        history_url = reverse("offerings:tasks")
        history_filters = {**step_task_filters(step), "status": TaskStatus.DONE}
        for person in page.object_list:
            person.sla_minutes = step.sla_minutes
            person.step_pk = step.pk
            person.task_history_url = (
                f"{history_url}?{urlencode({**history_filters, 'assignee': person.pk})}"
            )
        config = TableConfig(
            key="eligible_actors",
            columns=[
                Column("full_name", _("Name"), template="offerings/_eligible_person_cell.html"),
                Column(
                    "average_sample_count",
                    _("Tasks"),
                    template="offerings/_sample_count_cell.html",
                ),
                Column(
                    "average_duration",
                    _("Average active time"),
                    template="offerings/_duration_cell.html",
                ),
                Column(
                    "average_elapsed_duration",
                    _("Average elapsed time"),
                    template="offerings/_duration_cell.html",
                ),
                Column(
                    "average_pause_duration",
                    _("Average paused time"),
                    template="offerings/_duration_cell.html",
                ),
            ],
            page_size=10,
            caption=_("Eligible people") + f" · {step.name}",
            empty_headline=_("No eligible people"),
            empty_body=(
                _("Automatic steps do not have eligible executors.")
                if step.step_type not in MANUAL_STEPS
                else _("No one is currently eligible to execute this step.")
            ),
            searchable=False,
            row_url_name="people:detail",
        )
        return {
            "config": config,
            "visible_columns": config.columns,
            "object_list": page.object_list,
            "paginator": paginator,
            "page_obj": page,
            "is_paginated": paginator.num_pages > 1,
            "query_without_sort": f"step={step.pk}",
            "selected_step": step,
            "table_description": _(
                "The count and averages use completed tasks with valid times, grouped by "
                "recorded assignee for this step and offering version. Active time excludes "
                "recorded pauses."
            ),
        }

    PERSON_TASK_ORDERS = ("recent", "active", "elapsed", "paused")

    def get_person_tasks_context(self, step):
        """Five tasks of one eligible person on this step and offering version.

        ``order=recent`` (default) lists the latest tasks; ``active``,
        ``elapsed`` and ``paused`` list the longest ones by that time, so a
        click on an average shows the tasks behind it.
        """
        from apps.offerings.execution import eligible_people
        from apps.offerings.step_duration import MANUAL_STEPS, pause_prefetch, reliable_sample

        try:
            person_id = int(self.request.GET.get("person", ""))
        except ValueError as exc:
            raise Http404 from exc
        order = self.request.GET.get("order") or "recent"
        if order not in self.PERSON_TASK_ORDERS:
            raise Http404
        people = eligible_people(step) if step.step_type in MANUAL_STEPS else []
        person = next((person for person in people if person.pk == person_id), None)
        if person is None:
            raise Http404
        tasks = OfferingTask.objects.filter(
            execution__offering=step.offering, step=step, assigned_to=person
        ).order_by("-created_at", "-pk")
        if order == "recent":
            tasks = tasks[:5]
        tasks = list(tasks.prefetch_related(pause_prefetch()))
        for task in tasks:
            sample = reliable_sample(task) if task.status == TaskStatus.DONE else None
            task.active_duration, task.elapsed_duration = sample or (None, None)
            task.paused_duration = (
                task.elapsed_duration - task.active_duration if sample is not None else None
            )
        if order != "recent":
            attribute = f"{order}_duration"
            measured = [task for task in tasks if getattr(task, attribute) is not None]
            tasks = sorted(measured, key=lambda task: getattr(task, attribute), reverse=True)[:5]
        filters = {**step_task_filters(step), "assignee": person.pk}
        return {
            "person": person,
            "step": step,
            "tasks": tasks,
            "order": order,
            "sla_minutes": step.sla_minutes,
            "all_tasks_url": f"{reverse('offerings:tasks')}?{urlencode(filters)}",
        }

    def get_pause_context(self, step):
        from apps.offerings.pause_statistics import step_pause_summaries

        rows = step_pause_summaries(step)
        history_url = reverse("offerings:tasks")
        for row in rows:
            filters = {**step_task_filters(step), "pause_reason": row.key}
            row.history_url = f"{history_url}?{urlencode(filters)}"
            row.ongoing_url = (
                f"{history_url}?{urlencode({**filters, 'status': TaskStatus.WAITING})}"
            )
        config = TableConfig(
            key="pause_reasons",
            columns=[
                Column("reason", _("Pause reason")),
                Column("count", _("Pauses"), template="offerings/_pause_count_cell.html"),
                Column(
                    "ongoing_count",
                    _("Ongoing pauses"),
                    template="offerings/_pause_ongoing_cell.html",
                ),
                Column(
                    "total_duration",
                    _("Total paused time"),
                    template="offerings/_pause_total_cell.html",
                ),
            ],
            caption=_("Pause reasons") + f" · {step.name}",
            empty_headline=_("No pauses recorded"),
            empty_body=_("Recorded pauses for this step will appear here."),
            searchable=False,
        )
        return {
            "config": config,
            "visible_columns": config.columns,
            "object_list": rows,
            "table_description": _(
                "Includes all tasks for this step and offering version, including ongoing pauses. "
                "The average above uses completed tasks only. A dash means at least one pause "
                "duration could not be calculated."
            ),
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["steps"] = annotate_flow(steps_queryset(self.object))
        ctx["answers_form"] = answers_form_for(self.object, disabled=True)
        ctx["can_manage"] = (
            manageable_services(self.request.user).filter(pk=self.object.service_id).exists()
        )
        if ctx["can_manage"]:
            ctx["editor_dialog"] = editor_dialog(reverse("offerings:edit", args=[self.object.pk]))
        ctx["versions"] = (
            ServiceOffering.objects.visible_to(self.request.user, "offering.view")
            .filter(service=self.object.service, name=self.object.name)
            .order_by("-version")
        )
        ctx["can_view_executions"] = (
            execution_visible_services(self.request.user).filter(pk=self.object.service_id).exists()
        )
        if ctx["can_view_executions"]:
            from apps.offerings.step_duration import add_step_averages

            add_step_averages(ctx["steps"], self.object)
            ctx["executions"] = self.object.executions.select_related("created_by").order_by(
                "-started_at"
            )[:8]
        if self.request.GET.get("step"):
            ctx["actors_context"] = self.get_actors_context()
            ctx["selected_step"] = ctx["actors_context"]["selected_step"]
            ctx["pause_context"] = self.get_pause_context(ctx["selected_step"])
            if self.request.GET.get("person"):
                ctx["person_tasks_context"] = self.get_person_tasks_context(ctx["selected_step"])
        return ctx
