"""Resources: catalog, detail and assignments."""

from django.http import Http404
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.lifecycle import CatalogCreateView, LifecycleActionView
from apps.common.mixins import (
    CreatePermissionMixin,
    PermissionRequiredMixin,
    ScopedDetailView,
    selected_organization_pk,
    selected_service_pk,
)
from apps.common.tables.config import Column, Filter, FilterKind, TableConfig
from apps.common.tables.filters import organization_column, service_column
from apps.common.tables.views import TableView
from apps.organizations.models import Organization
from apps.resources.forms import RESOURCE_FORMS, RESOURCE_TYPE_CARDS
from apps.resources.models import Resource, ResourceAssignment, ResourceType
from apps.services.models import Service


class ResourceListView(BreadcrumbsMixin, PermissionRequiredMixin, TableView):
    model = Resource
    template_name = "resources/index.html"
    platform_codes = ("resource.view",)
    table_config = TableConfig(
        key="resources",
        columns=[
            Column("name", _("Resource"), sortable=True, searchable=True),
            Column(
                "resource_type",
                _("Type"),
                sortable=True,
                filter=Filter(FilterKind.CHOICE, choices=ResourceType.choices),
                template="partials/pill.html",
            ),
            Column("code", _("Code"), searchable=True),
            organization_column(
                key="organization.name",
                lookups=("organization__path", "service__organization__path"),
            ),
            service_column(),
            Column("active", _("Active"), sortable=True, template="partials/bool.html"),
        ],
        default_sort="name",
        caption="Resources",
        empty_headline="No resources in scope",
        empty_body="Resources owned by organizations you can see will appear here.",
        row_url_name="resources:detail",
    )
    breadcrumb_title = _("Resources")
    organization_filter_fields = ("organization", "service__organization")
    service_filter_field = "service"

    def get_base_queryset(self):
        return (
            Resource.objects.visible_to(self.request.user, "resource.view")
            .select_related("organization", "service")
            .alive()
        )


class ResourceDetailView(BreadcrumbsMixin, ScopedDetailView):
    model = Resource
    template_name = "resources/detail.html"
    scope_action = "resource.view"

    def get_breadcrumb_title(self) -> str:
        return self.object.name

    def get_queryset(self):
        return super().get_queryset().select_related("organization", "service").alive()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["specs"] = self.object.specs()
        ctx["current_assignments"] = self.object.assignments.filter(
            ended_at__isnull=True
        ).select_related("resource")
        ctx["past_assignments"] = self.object.assignments.filter(
            ended_at__isnull=False
        ).select_related("resource")[:10]
        return ctx


class ResourceAssignmentListView(BreadcrumbsMixin, PermissionRequiredMixin, TableView):
    model = ResourceAssignment
    template_name = "resources/assignments.html"
    platform_codes = ("resource.view",)
    table_config = TableConfig(
        key="resource_assignments",
        columns=[
            Column(
                "resource.name",
                _("Resource"),
                sortable=True,
                searchable=True,
                filter=Filter(FilterKind.TEXT),
            ),
            Column(
                "resource.resource_type",
                _("Type"),
                sortable=True,
                filter=Filter(FilterKind.CHOICE, choices=ResourceType.choices),
                template="partials/pill.html",
            ),
            Column("target", _("Assigned to"), template="resources/_target.html"),
            Column("label", _("Label"), searchable=True),
            Column("started_at", _("Started"), sortable=True, filter=Filter(FilterKind.DATERANGE)),
            Column("ended_at", _("Ended"), sortable=True),
            Column("created_at", _("Created"), sortable=True, template="partials/datetime.html"),
        ],
        default_sort="-created_at",
        caption="Assignments",
        empty_headline="No assignments in scope",
        empty_body="Allocations of resources you can see will appear here.",
    )
    breadcrumb_title = _("Assignments")
    breadcrumb_parent = (_("Resources"), "resources:index")

    def get_base_queryset(self):
        visible_ids = list(
            Resource.objects.visible_to(self.request.user, "resource.view")
            .alive()
            .values_list("id", flat=True)
        )
        return ResourceAssignment.objects.filter(resource_id__in=visible_ids).select_related(
            "resource", "resource__organization"
        )


class ResourceTypeChoiceView(BreadcrumbsMixin, CreatePermissionMixin, TemplateView):
    """New resource, step 1: pick the type; each type has its own form."""

    template_name = "resources/create_type.html"
    create_perm_code = "resource.create"
    breadcrumb_title = _("New resource")
    breadcrumb_parent = (_("Resources"), "resources:index")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["type_cards"] = [
            (
                rtype.label,
                icon,
                description,
                reverse("resources:create_type", args=[rtype.value.lower()]),
            )
            for rtype, icon, description in RESOURCE_TYPE_CARDS
        ]
        return ctx


class ResourceCreateView(CatalogCreateView):
    """New resource, step 2: the chosen type's form (``/resources/new/<type>/``)."""

    template_name = "resources/create.html"
    create_perm_code = "resource.create"
    breadcrumb_parent = (_("Resources"), "resources:index")
    success_url_name = "resources:index"
    success_message = _("Resource created.")
    submit_label = _("Create resource")

    def dispatch(self, request, *args, **kwargs):
        try:
            self.resource_type = ResourceType(kwargs["resource_type"].upper())
        except ValueError as exc:
            raise Http404 from exc
        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        return RESOURCE_FORMS[self.resource_type]

    def get_breadcrumb_title(self) -> str:
        return f"{_('New resource')} — {self.resource_type.label}"

    def get_form_kwargs(self):
        """Pass the header's service/organization so the form can lock them."""
        kwargs = super().get_form_kwargs()
        user, session = self.request.user, self.request.session
        service_pk = selected_service_pk(user, session)
        organization_pk = selected_organization_pk(user, session)
        kwargs["context_service"] = (
            Service.objects.select_related("organization").filter(pk=service_pk).first()
            if service_pk
            else None
        )
        kwargs["context_organization"] = (
            Organization.objects.filter(pk=organization_pk).first() if organization_pk else None
        )
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["resource_type"] = self.resource_type
        ctx["change_type_url"] = reverse("resources:create")
        return ctx

    def get_success_url(self):
        return reverse("resources:detail", args=[self.object.pk])


class ResourceActivateView(LifecycleActionView):
    model = Resource
    perm_code = "resource.manage"
    scoped = True
    verb = "activate"
    success_message = _("Resource activated.")
    redirect_url_name = "resources:index"


class ResourceDeactivateView(LifecycleActionView):
    model = Resource
    perm_code = "resource.manage"
    scoped = True
    verb = "deactivate"
    success_message = _("Resource deactivated.")
    redirect_url_name = "resources:index"


class ResourceDeleteView(LifecycleActionView):
    model = Resource
    perm_code = "resource.delete"
    scoped = True
    verb = "delete"
    success_message = _("Resource deleted.")
    redirect_url_name = "resources:index"
