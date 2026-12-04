"""People: global read-only directory, detail and skills."""

from django import forms
from django.db.models import Count, Prefetch, Q
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from apps.access.models import Role
from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.lifecycle import CatalogCreateView, LifecycleActionView
from apps.common.mixins import PermissionRequiredMixin
from apps.common.tables.config import Column, Filter, FilterKind, TableConfig
from apps.common.tables.filters import resolve_org_subtree_path
from apps.common.tables.views import TableView
from apps.organizations.models import Organization, OrganizationMembership
from apps.people.models import Person, Skill
from apps.services.models import Service, ServiceActor, Team, service_people


def _base_person_queryset(_user):
    return Person.objects.all().alive()


def people_organization_filter_choices(_view):
    return [
        (str(organization.pk), organization.name)
        for organization in Organization.objects.alive().order_by("path").only("id", "name")
    ]


def people_service_filter_choices(_view):
    return [
        (str(service.pk), service.name)
        for service in Service.objects.alive().order_by("name").only("id", "name")
    ]


def people_role_filter_choices(_view):
    return [
        (str(role.pk), role.name)
        for role in Role.objects.filter(
            Q(memberships__active=True) | Q(service_actors__active=True),
            active=True,
            deleted_at__isnull=True,
        )
        .distinct()
        .order_by("name")
        .only("id", "name")
    ]


class PersonDirectoryView(BreadcrumbsMixin, PermissionRequiredMixin, TableView):
    model = Person
    template_name = "people/directory.html"
    platform_codes = ("people.view",)
    use_both_header_scopes = True
    table_config = TableConfig(
        key="people",
        columns=[
            Column("full_name", _("Name"), sortable=True, searchable=True),
            Column("email", _("Email"), sortable=True, searchable=True),
            # Keep directory filters together and in the requested UX order.
            Column(
                "active_memberships",
                _("Organization"),
                template="people/_organizations.html",
                filter=Filter(
                    FilterKind.SUBTREE,
                    param="organization",
                    lookups=("memberships__organization__path",),
                    choices_callable=people_organization_filter_choices,
                    subtree_resolver=resolve_org_subtree_path,
                ),
            ),
            Column(
                "service_actor_links.service.name",
                _("Service"),
                template="people/_services.html",
                filter=Filter(
                    FilterKind.CHOICE,
                    param="service",
                    lookup="service_actor_links__service_id",
                    choices_callable=people_service_filter_choices,
                ),
            ),
            Column(
                "full_name",
                _("Role"),
                template="people/_roles.html",
                filter=Filter(
                    FilterKind.CHOICE,
                    param="role",
                    lookups=(
                        "memberships__role_id",
                        "service_actor_links__role_id",
                    ),
                    choices_callable=people_role_filter_choices,
                ),
            ),
            Column("active", _("Active"), sortable=True, template="partials/bool.html"),
        ],
        default_sort="full_name",
        caption="People",
        empty_headline="No people found",
        empty_body="People in the directory will appear here.",
        row_url_name="people:detail",
    )
    breadcrumb_title = _("Directory")
    organization_filter_fields = ("memberships__organization",)

    def apply_service_filter(self, qs):
        raw_ids = [value for value in self.request.GET.getlist("service") if value.strip()]
        if not raw_ids and self.context_service_pk is not None:
            raw_ids = [str(self.context_service_pk)]
        if not raw_ids:
            return qs
        try:
            service_ids = [int(value) for value in raw_ids]
        except ValueError:
            return qs
        return qs.filter(
            service_actor_links__active=True,
            service_actor_links__service_id__in=service_ids,
        ).distinct()

    def apply_organization_filter(self, qs):
        """Filter to active members in an organization subtree.

        Kept as one join so an inactive membership cannot satisfy the path
        while a different active membership satisfies the flag.
        """
        pk = self.resolve_filter_organization_pk()
        if pk is None:
            return qs
        path = self.resolve_organization_path(pk)
        if not path:
            return qs
        return qs.filter(
            memberships__organization__path__descendants=path,
            memberships__active=True,
        ).distinct()

    def resolve_organization_path(self, pk: int) -> str | None:
        return Organization.objects.alive().filter(pk=pk).values_list("path", flat=True).first()

    def get_base_queryset(self):
        return _base_person_queryset(self.request.user).prefetch_related(
            Prefetch(
                "memberships",
                queryset=OrganizationMembership.objects.filter(
                    active=True,
                    organization__active=True,
                    organization__deleted_at__isnull=True,
                    role__active=True,
                    role__deleted_at__isnull=True,
                )
                .select_related("organization", "role")
                .order_by("organization__path"),
                to_attr="active_memberships",
            ),
            Prefetch(
                "service_actor_links",
                queryset=ServiceActor.objects.filter(
                    active=True,
                    service__active=True,
                    service__deleted_at__isnull=True,
                    role__active=True,
                    role__deleted_at__isnull=True,
                )
                .select_related("service", "role")
                .order_by("service__name", "role__name"),
                to_attr="active_service_actor_links",
            ),
        )


class PersonDetailView(BreadcrumbsMixin, PermissionRequiredMixin, DetailView):
    model = Person
    template_name = "people/detail.html"
    platform_codes = ("people.view",)
    breadcrumb_parent = (_("Directory"), "people:directory")

    def get_breadcrumb_title(self) -> str:
        return self.object.full_name

    def get_queryset(self):
        return _base_person_queryset(self.request.user).prefetch_related("memberships", "skills")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        person = self.object
        ctx["memberships"] = person.memberships.filter(
            active=True,
            organization__active=True,
            organization__deleted_at__isnull=True,
        ).select_related("organization", "role")
        ctx["skills"] = person.skills.select_related("skill").order_by("-level")
        return ctx


class SkillListView(BreadcrumbsMixin, PermissionRequiredMixin, ListView):
    model = Skill
    template_name = "people/skills.html"
    platform_codes = ("people.view",)
    breadcrumb_title = _("Skills")
    breadcrumb_parent = (_("Directory"), "people:directory")

    def get_queryset(self):
        return Skill.objects.annotate(holder_count=Count("person_links", distinct=True)).order_by(
            "name"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["people_count"] = _base_person_queryset(self.request.user).count()
        return ctx


class PersonCreateForm(forms.ModelForm):
    """New directory entry (no login account required)."""

    class Meta:
        model = Person
        fields = ("full_name", "email", "person_type")

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)


class PersonCreateView(CatalogCreateView):
    form_class = PersonCreateForm
    create_perm_code = "people.create"
    breadcrumb_parent = (_("Directory"), "people:directory")
    success_url_name = "people:directory"
    success_message = _("Person created.")
    heading = _("New person")
    intro = _("Add a person to the people directory. A login account is created separately.")
    submit_label = _("Create person")


class PersonActivateView(LifecycleActionView):
    model = Person
    perm_code = "people.manage"
    scoped = False
    verb = "activate"
    success_message = _("Person activated.")
    redirect_url_name = "people:directory"


class PersonDeactivateView(LifecycleActionView):
    model = Person
    perm_code = "people.manage"
    scoped = False
    verb = "deactivate"
    success_message = _("Person deactivated.")
    redirect_url_name = "people:directory"


class PersonDeleteView(LifecycleActionView):
    model = Person
    perm_code = "people.delete"
    scoped = False
    verb = "delete"
    success_message = _("Person deleted.")
    redirect_url_name = "people:directory"


# ---------------------------------------------------------------- teams
def managed_services(user):
    """Services whose teams ``user`` may create and change (``service.manage``)."""
    return Service.objects.visible_to(user, action="service.manage").order_by("name")


class TeamForm(forms.ModelForm):
    """A team of a service (fixed by the page: the header's, or the team's own); its
    people are active people working in that service."""

    class Meta:
        model = Team
        fields = ("name", "description", "members")
        widgets = {
            "description": forms.Textarea(attrs={"rows": 2}),
            "members": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, service=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.service = service
        self.fields["members"].queryset = (
            service_people(service) if service else Person.objects.none()
        )
        self.fields["members"].help_text = _("People working in this service.")

    def clean(self):
        data = super().clean()
        if self.service is None:
            raise forms.ValidationError(_("Select a service you manage in the header."))
        allowed = set(service_people(self.service).values_list("pk", flat=True))
        if any(person.pk not in allowed for person in data.get("members") or []):
            self.add_error("members", _("Choose people working in this service."))
        if (
            data.get("name")
            and Team.objects.filter(service=self.service, name=data["name"])
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            self.add_error("name", _("This service already has a team with this name."))
        return data


class TeamListView(BreadcrumbsMixin, PermissionRequiredMixin, ListView):
    """«Equipas» (``/people/teams/``): the teams of the services the user sees."""

    template_name = "people/teams.html"
    platform_codes = ("people.view",)
    breadcrumb_title = _("Teams")
    breadcrumb_parent = (_("Directory"), "people:directory")

    def get_queryset(self):
        """Following the header: the selected service's teams; with no service, those
        of the selected organization (and below it); with neither, all visible."""
        from apps.common.mixins import (
            selected_organization_pk,
            selected_service_pk,
            visible_services,
        )

        user, session = self.request.user, self.request.session
        teams = Team.objects.filter(service__in=visible_services(user), active=True)
        service_pk = selected_service_pk(user, session)
        if service_pk is not None:
            teams = teams.filter(service_id=service_pk)
        else:
            org_pk = selected_organization_pk(user, session)
            org = Organization.objects.filter(pk=org_pk).first() if org_pk else None
            if org is not None:
                teams = teams.filter(service__organization__path__descendants=org.path)
        return teams.select_related("service__organization").prefetch_related("members")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        managed = set(managed_services(self.request.user).values_list("pk", flat=True))
        for team in ctx["object_list"]:
            team.can_manage = team.service_id in managed
        ctx["can_create"] = bool(managed)
        return ctx


class _TeamEditMixin(BreadcrumbsMixin):
    template_name = "people/team_form.html"
    form_class = TeamForm
    breadcrumb_parent = (_("Teams"), "people:teams")

    def team_service(self):
        """The team's service: its own when editing; when creating, the header's (if
        the user manages it), or their only managed service."""
        from apps.common.mixins import selected_service_pk

        if getattr(self, "object", None) is not None and self.object.pk:
            return self.object.service
        services = managed_services(self.request.user)
        selected = selected_service_pk(self.request.user, self.request.session)
        if selected and services.filter(pk=selected).exists():
            return services.get(pk=selected)
        return services.first() if services.count() == 1 else None

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "service": self.team_service()}

    def get_context_data(self, **kwargs):
        from apps.services.models import place_fields

        ctx = super().get_context_data(**kwargs)
        service = self.team_service()
        ctx["team_service"] = service
        # Read-only, like «Novo agendamento»: District, Municipality, Parish, Service.
        ctx["responsible_fields"] = place_fields(service) if service else []
        return ctx

    def form_valid(self, form):
        form.instance.service = form.service
        return super().form_valid(form)

    def get_success_url(self):
        from django.urls import reverse

        return reverse("people:teams")


class TeamCreateView(_TeamEditMixin, PermissionRequiredMixin, CreateView):
    platform_codes = ("people.view",)
    breadcrumb_title = _("New team")

    def dispatch(self, request, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        if request.user.is_authenticated and not managed_services(request.user).exists():
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class TeamUpdateView(_TeamEditMixin, PermissionRequiredMixin, UpdateView):
    platform_codes = ("people.view",)

    def get_queryset(self):
        return Team.objects.filter(service__in=managed_services(self.request.user))

    def get_breadcrumb_title(self):
        return self.object.name


class TeamDeleteView(PermissionRequiredMixin, View):
    platform_codes = ("people.view",)

    def post(self, request, pk):
        from django.contrib import messages
        from django.shortcuts import get_object_or_404, redirect

        team = get_object_or_404(Team, pk=pk, service__in=managed_services(request.user))
        team.delete()
        messages.success(request, _("Team deleted."))
        return redirect("people:teams")
