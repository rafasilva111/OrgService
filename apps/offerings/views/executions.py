"""An execution's page, its notes and the actions on its tasks."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import DetailView, View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.offerings.execution import PAUSE_DRAFT, add_execution_note
from apps.offerings.forms import ExecutionNoteForm, PauseForm
from apps.offerings.models import (
    PAUSABLE_REASONS,
    OfferingExecution,
    OfferingTask,
)
from apps.offerings.selectors import (
    execution_delegated_only,
    execution_is_requester,
    execution_log_entries,
    execution_step_tasks,
    visible_executions,
)


class OfferingExecutionDetailView(LoginRequiredMixin, BreadcrumbsMixin, DetailView):
    """An execution is shown on its request's page: this URL (used by the task
    lists, the dashboard and notifications) redirects there whenever the user can
    see the request.

    The execution page itself remains only for those who see the execution but
    not the request: workers of a step handed to their service (they see just
    that step) and holders of ``offering.view`` without ``request.view`` there.
    """

    model = OfferingExecution
    template_name = "offerings/execution_detail.html"
    context_object_name = "execution"
    breadcrumb_parent = (_("Service tasks"), "offerings:tasks")

    def get_breadcrumb_title(self):
        return _("Execution #%(number)s") % {"number": self.object.pk}

    def get_queryset(self):
        return visible_executions(self.request.user)

    def visible_request_pk(self):
        """The execution's request, when the user can see it (else ``None``)."""
        from apps.requests.models import Request
        from apps.requests.views import visible_requests

        if self.object.subject_type_id != ContentType.objects.get_for_model(Request).pk:
            return None
        return (
            visible_requests(self.request.user)
            .filter(pk=self.object.subject_id)
            .values_list("pk", flat=True)
            .first()
        )

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        request_pk = self.visible_request_pk()
        if request_pk is not None:
            return redirect("requests:detail", pk=request_pk)
        return self.render_to_response(self.get_context_data(object=self.object))

    def get_context_data(self, **kwargs):
        from apps.offerings.deadlines import execution_final_deadline

        ctx = super().get_context_data(**kwargs)
        ctx["delegated_only"] = execution_delegated_only(self.object, self.request.user)
        if not ctx["delegated_only"]:
            ctx["final_deadline"] = execution_final_deadline(self.object)
        ctx["step_tasks"] = execution_step_tasks(
            self.object, self.request.user, ctx["delegated_only"]
        )
        ctx["show_step_averages"] = any(
            getattr(step, "show_average_duration", False) for step, _ in ctx["step_tasks"]
        )
        ctx["pause_reasons"] = PAUSABLE_REASONS
        ctx["log_entries"] = execution_log_entries(
            self.object, self.request.user, ctx["delegated_only"]
        )
        ctx["note_form"] = (
            kwargs["note_form"]
            if "note_form" in kwargs
            else ExecutionNoteForm(
                allow_work_notes=not execution_is_requester(self.object, self.request.user)
            )
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        allow_work_notes = not execution_is_requester(self.object, request.user)
        form = ExecutionNoteForm(request.POST, allow_work_notes=allow_work_notes)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(note_form=form), status=400)
        add_execution_note(
            self.object,
            request.user,
            form.cleaned_data["body"],
            kind=form.cleaned_data["kind"],
        )
        return redirect("offerings:execution_detail", pk=self.object.pk)


class OfferingTaskActionView(LoginRequiredMixin, View):
    def post(self, request, pk):
        from apps.offerings.execution import task_action

        task = get_object_or_404(OfferingTask, pk=pk)
        action = request.POST.get("action", "")
        if action in ("pause", "edit_pause"):
            form = PauseForm(request.POST, task=task)
            if not form.is_valid():
                # The pause box opens again with what was typed and the errors under the fields.
                self.keep_pause_draft(request, task)
                return self.redirect_back(request, task)
        try:
            task_action(
                pk,
                request.user,
                action,
                assignee_id=request.POST.get("assignee"),
                outcome=request.POST.get("outcome"),
                reason=request.POST.get("reason"),
                comment=request.POST.get("comment"),
                scheduled_for=request.POST.get("scheduled_for"),
            )
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
            if action in ("pause", "edit_pause"):
                self.keep_pause_draft(request, task)  # the pause form opens with it again
        return self.redirect_back(request, task)

    @staticmethod
    def keep_pause_draft(request, task):
        request.session[PAUSE_DRAFT] = {
            "task": task.pk,
            "reason": request.POST.get("reason", "")[:32],
            "comment": request.POST.get("comment", "")[:4000],
            "scheduled_for": request.POST.get("scheduled_for", "")[:32],
        }

    @staticmethod
    def redirect_back(request, task):
        next_url = request.POST.get("next", "")
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        return redirect("offerings:execution_detail", pk=task.execution_id)
