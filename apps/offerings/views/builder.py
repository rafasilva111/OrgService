"""The offering builder: create, edit, preview, publish, new version, delete draft."""

import json

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _
from django.utils.translation import npgettext
from django.views.generic import FormView, View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.mixins import (
    CreatePermissionMixin,
    selected_service_pk,
)
from apps.documents.models import DocumentType
from apps.offerings.builder import (
    definition_from_offering,
    layout_from_offering,
    parse_definition,
    parse_layout,
    preview_steps,
    save_definition,
    specs_sla,
)
from apps.offerings.forms import (
    ServiceOfferingForm,
    location_options,
    manageable_services,
    responsible_offering_choices,
    service_step_roles,
    step_role_choices,
)
from apps.offerings.models import (
    FormFieldType,
    OfferingStatus,
    ServiceOffering,
    StepType,
)
from apps.offerings.request_form import (
    RequestAnswersForm,
    form_definition_from_offering,
    parse_form_definition,
    save_form_definition,
)
from apps.offerings.views.catalog import editor_mode, editor_url


def function_catalogue():
    """The step functions for the builder: ``[code, label, description, params]``."""
    from apps.offerings.functions import function_choices, get_function

    rows = []
    for code, label in function_choices():
        fn = get_function(code)
        rows.append([code, label, str(fn.description), [p.as_json() for p in fn.params]])
    return rows


class OfferingBuilderView(BreadcrumbsMixin, CreatePermissionMixin, FormView):
    """Create (no ``pk``) or edit (``pk``, drafts only) an offering and its plan.

    The form carries the offering fields plus the plan as JSON (``definition``).
    ``action=publish`` saves and then publishes in one go.
    """

    template_name = "offerings/builder.html"
    form_class = ServiceOfferingForm
    create_perm_code = "offering.manage"
    breadcrumb_parent = (_("Service Offerings"), "offerings:index")

    def dispatch(self, request, *args, **kwargs):
        self.object = None
        self.editor_mode = editor_mode(request.POST.get("editor") or request.GET.get("editor"))
        if request.user.is_authenticated and "pk" in kwargs:
            self.object = get_object_or_404(
                ServiceOffering.objects.filter(
                    service__in=manageable_services(request.user)
                ).select_related("service"),
                pk=kwargs["pk"],
            )
            if not self.object.is_editable:
                raise Http404("Only draft offerings can be edited.")
        return super().dispatch(request, *args, **kwargs)

    def get_breadcrumb_title(self) -> str:
        if self.object:
            return _("Edit %(name)s v%(version)s") % {
                "name": self.object.name,
                "version": self.object.version,
            }
        return _("New service offering")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        kwargs["instance"] = self.object
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        if self.object is None:
            service_pk = self.request.GET.get("service") or selected_service_pk(
                self.request.user, self.request.session
            )
            if service_pk:
                initial["service"] = service_pk
        return initial

    def _parse(self, raw, own_service_id=None):
        offerings = list(responsible_offering_choices(self.request.user))
        services = set(manageable_services(self.request.user).values_list("pk", flat=True))
        services.update(offering.service_id for offering in offerings)
        return parse_definition(
            raw,
            roles=step_role_choices(),
            offerings=offerings,
            own_service_id=own_service_id,
            service_roles=service_step_roles(services),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        form = ctx["form"]
        if form.is_bound:
            raw = form.data.get("definition") or "[]"
            try:
                definition = json.loads(raw)
            except ValueError:
                definition = []
        elif self.object is not None:
            definition = definition_from_offering(self.object)
        else:
            definition = [{"key": "step-1", "name": "", "step_type": StepType.TASK}]
        if form.is_bound:
            try:
                form_definition = json.loads(form.data.get("form_definition") or "[]")
            except ValueError:
                form_definition = []
        elif self.object is not None:
            form_definition = form_definition_from_offering(self.object)
        else:
            form_definition = []
        if form.is_bound:
            layout = parse_layout(form.data.get("flow_layout"))
        elif self.object is not None:
            layout = layout_from_offering(self.object)
        else:
            layout = {}
        offerings = list(responsible_offering_choices(self.request.user))
        services = list(form.fields["service"].queryset)
        organizations, offering_rows, service_chains = location_options(offerings, services)
        role_services = {service.pk for service in services}
        role_services.update(offering.service_id for offering in offerings)
        service_roles = service_step_roles(role_services)
        ctx.update(
            {
                "offering": self.object,
                "editor_mode": self.editor_mode,
                "editor_layout": layout,
                "editor_layout_json": json.dumps(layout),
                # «Switch to …» link: same page in the other editor.
                "other_editor_url": editor_url(
                    self.request.path, "form" if self.editor_mode == "flow" else "flow"
                ),
                "editor_definition": definition,
                "editor_definition_json": json.dumps(definition),
                "editor_form": form_definition,
                "editor_form_json": json.dumps(form_definition),
                "form_field_errors": getattr(self, "form_field_errors", {}),
                "editor_schedule": {
                    "onRequest": bool(form["on_request"].value()),
                    "onSchedule": bool(form["on_schedule"].value()),
                    "frequency": form["recurrence_frequency"].value() or "",
                    "service": str(form["service"].value() or ""),
                    "interval": _int_or_none(form["recurrence_interval"].value()) or 1,
                },
                "editor_units": {
                    "DAILY": [
                        npgettext("recurrence unit", "day", "days", 1),
                        npgettext("recurrence unit", "day", "days", 2),
                    ],
                    "WEEKLY": [
                        npgettext("recurrence unit", "week", "weeks", 1),
                        npgettext("recurrence unit", "week", "weeks", 2),
                    ],
                    "MONTHLY": [
                        npgettext("recurrence unit", "month", "months", 1),
                        npgettext("recurrence unit", "month", "months", 2),
                    ],
                    "YEARLY": [
                        npgettext("recurrence unit", "year", "years", 1),
                        npgettext("recurrence unit", "year", "years", 2),
                    ],
                },
                "editor_options": {
                    "roles": [[r.pk, r.name] for r in step_role_choices()],
                    "serviceRoles": {
                        str(service_id): [[role.pk, role.name] for role in roles]
                        for service_id, roles in service_roles.items()
                    },
                    "offerings": offering_rows,
                    "organizations": organizations,
                    "serviceChains": service_chains,
                    "formFieldTypes": [[k, str(v)] for k, v in FormFieldType.choices],
                    # Step functions: [code, label, description, form questions].
                    "functions": function_catalogue(),
                    "documentTypes": [
                        [d.pk, d.label] for d in DocumentType.objects.order_by("label")
                    ],
                },
                "step_errors": getattr(self, "step_errors", {}),
                "plan_errors": getattr(self, "plan_errors", []),
            }
        )
        return ctx

    def form_valid(self, form):
        service = form.cleaned_data.get("service")
        parsed = self._parse(form.cleaned_data.get("definition"), getattr(service, "pk", None))
        form_specs, form_errors = parse_form_definition(self.request.POST.get("form_definition"))
        if not parsed.ok or form_errors:
            self.step_errors, self.plan_errors = parsed.step_errors, list(parsed.errors)
            self.plan_errors += form_errors.pop(-1, [])
            self.form_field_errors = form_errors
            return self.form_invalid(form)
        publishing = self.request.POST.get("action") == "publish"
        if "flow_layout" in self.request.POST:
            layout = parse_layout(self.request.POST["flow_layout"])
        else:  # keep where Início/Fim were drawn
            layout = layout_from_offering(self.object) if self.object else {}
        try:
            with transaction.atomic():
                offering = form.save(commit=False)
                if offering.pk is None:
                    offering.version = 1
                    offering.status = OfferingStatus.DRAFT
                    offering.created_by = getattr(self.request.user, "person", None)
                offering.save()
                save_definition(offering, parsed.steps, layout)
                save_form_definition(offering, form_specs)
        except ValidationError as exc:
            self.plan_errors = exc.messages
            return self.form_invalid(form)
        self.object = offering
        if publishing:
            try:
                offering.publish()
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(self.request, message)
                messages.info(self.request, _("Draft saved, but it cannot be published yet."))
                return redirect(self.edit_url(offering))
            messages.success(self.request, _("Service offering published."))
            return redirect("offerings:detail", pk=offering.pk)
        messages.success(self.request, _("Draft saved."))
        return redirect(self.edit_url(offering))

    def edit_url(self, offering):
        return editor_url(reverse("offerings:edit", args=[offering.pk]), self.editor_mode)


class OfferingPreviewView(CreatePermissionMixin, View):
    """HTMX: render the steps card for the editor's current (unsaved) plan."""

    create_perm_code = "offering.manage"

    def post(self, request, *args, **kwargs):
        own = _offering_from_post(request)
        offerings = list(responsible_offering_choices(request.user))
        services = set(manageable_services(request.user).values_list("pk", flat=True))
        services.update(offering.service_id for offering in offerings)
        parsed = parse_definition(
            request.POST.get("definition"),
            roles=step_role_choices(),
            offerings=offerings,
            own_service_id=own.service_id,
            service_roles=service_step_roles(services),
        )
        own.sla_minutes = specs_sla(parsed.steps)
        return render(
            request,
            "offerings/_preview.html",
            {
                "offering": own,
                "steps": preview_steps(parsed.steps, own),
                "answers_form": RequestAnswersForm(
                    parse_form_definition(request.POST.get("form_definition"))[0], disabled=True
                ),
                "preview": True,
            },
        )


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _offering_from_post(request):
    """Unsaved offering built from the editor's current fields (preview only)."""

    post = request.POST
    own = ServiceOffering(
        name=post.get("name") or _("This offering"),
        on_request=post.get("on_request") == "on",
        on_schedule=post.get("on_schedule") == "on",
        recurrence_frequency=post.get("recurrence_frequency") or "",
        recurrence_interval=_int_or_none(post.get("recurrence_interval")) or 1,
        recurrence_weekdays=[
            d
            for d in (_int_or_none(v) for v in post.getlist("recurrence_weekdays"))
            if d is not None
        ],
        recurrence_month_day=_int_or_none(post.get("recurrence_month_day")),
        recurrence_month=_int_or_none(post.get("recurrence_month")),
        recurrence_start=parse_date(post.get("recurrence_start") or ""),
        recurrence_end=parse_date(post.get("recurrence_end") or ""),
    )
    service = manageable_services(request.user).filter(pk=_int_or_none(post.get("service")))
    own.service = service.first()
    return own


class _ManagedOfferingAction(CreatePermissionMixin, View):
    """POST-only action on an offering of a service the user manages."""

    create_perm_code = "offering.manage"

    def get_offering(self, pk):
        return get_object_or_404(
            ServiceOffering.objects.filter(service__in=manageable_services(self.request.user)),
            pk=pk,
        )


class OfferingPublishView(_ManagedOfferingAction):
    def post(self, request, pk):
        offering = self.get_offering(pk)
        if not offering.is_editable:
            raise Http404
        try:
            offering.publish()
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
            return redirect("offerings:edit", pk=offering.pk)
        messages.success(request, _("Service offering published."))
        return redirect("offerings:detail", pk=offering.pk)


class OfferingNewVersionView(_ManagedOfferingAction):
    def post(self, request, pk):
        offering = self.get_offering(pk)
        if offering.is_editable:
            return redirect("offerings:edit", pk=offering.pk)
        draft = offering.new_version(created_by=getattr(request.user, "person", None))
        messages.success(request, _("New draft version created."))
        return redirect(
            editor_url(reverse("offerings:edit", args=[draft.pk]), request.POST.get("editor"))
        )


class OfferingDeleteDraftView(_ManagedOfferingAction):
    def post(self, request, pk):
        offering = self.get_offering(pk)
        if not offering.is_editable or offering.requests.exists():
            raise Http404
        with transaction.atomic():
            offering.transitions.all().delete()
            offering.steps.all().delete()
            offering.delete()
        messages.success(request, _("Draft deleted."))
        return redirect(reverse("offerings:index"))
