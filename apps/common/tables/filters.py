"""Reusable table filter builders shared by list views."""

from django.utils.translation import gettext_lazy as _

from apps.common.mixins import org_filter_choices, service_filter_choices

from .config import Column, Filter, FilterKind


def resolve_org_subtree_path(view, pk: str) -> str | None:
    """Resolve a selected organization pk to its ltree path.

    Delegates to the view's authorization-aware lookup so an out-of-scope pk
    yields ``None`` (filter ignored) rather than disclosing the organization.
    """
    return view.resolve_organization_path(pk)


def organization_column(
    key: str = "service.organization.name",
    *,
    lookups: tuple[str, ...] = ("service__organization__path",),
) -> Column:
    """An Organization column whose drawer filter covers a whole subtree.

    ``lookups`` names every ltree path that should match the selected node —
    OR'ed together, mirroring ``organization_filter_fields`` on the view.
    """
    return Column(
        key,
        _("Organization"),
        sortable=True,
        searchable=True,
        filter=Filter(
            FilterKind.SUBTREE,
            param="organization",
            lookups=lookups,
            choices_callable=org_filter_choices,
            subtree_resolver=resolve_org_subtree_path,
        ),
    )


def service_column(key: str = "service.name", *, lookup: str = "service_id") -> Column:
    """A sortable, searchable Service column with the standard service filter."""
    return Column(
        key,
        _("Service"),
        sortable=True,
        searchable=True,
        filter=Filter(
            FilterKind.CHOICE,
            param="service",
            lookup=lookup,
            choices_callable=service_filter_choices,
        ),
    )
