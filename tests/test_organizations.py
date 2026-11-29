"""Organizations: hierarchy (ltree), memberships, units."""

import pytest
from django.db import IntegrityError, transaction

from apps.organizations.models import Organization, OrganizationUnit


@pytest.mark.django_db
def test_ltree_path_is_built_from_parents(org_tree):
    t = org_tree
    assert t["district"].path == "dist"
    assert t["municipality"].path == "dist.muni"
    assert t["parish_a"].path == "dist.muni.pa"
    assert t["parish_b"].path == "dist.muni.pb"


@pytest.mark.django_db
def test_descendants_and_ancestors_queries(org_tree):
    t = org_tree
    municipality = t["municipality"]
    parish_a = t["parish_a"]

    desc = municipality.get_descendants()
    assert {o.code for o in desc} == {"pa", "pb"}

    desc_self = municipality.get_descendants(include_self=True)
    assert {o.code for o in desc_self} == {"muni", "pa", "pb"}

    anc = parish_a.get_ancestors()
    assert {o.code for o in anc} == {"dist", "muni"}

    anc_self = parish_a.get_ancestors(include_self=True)
    assert {o.code for o in anc_self} == {"dist", "muni", "pa"}

    # ltree depth lookup exposed by the custom field.
    assert Organization.objects.filter(path__nlevel=2).count() == 1  # muni


@pytest.mark.django_db
def test_code_unique_among_siblings(org_tree):
    muni = org_tree["municipality"]
    Organization.objects.create(name="Parish C", code="pc", organization_type="PARISH", parent=muni)
    with pytest.raises(IntegrityError), transaction.atomic():
        Organization.objects.create(
            name="Parish C2", code="pc", organization_type="PARISH", parent=muni
        )


@pytest.mark.django_db
def test_same_code_allowed_in_different_branches(org_tree):
    t = org_tree
    other = Organization.objects.create(
        name="Other",
        code="ot",
        organization_type="MUNICIPALITY",
        parent=t["district"],
    )
    # Same code 'pa' under a different parent is allowed.
    Organization.objects.create(name="Parish", code="pa", organization_type="PARISH", parent=other)
    assert Organization.objects.filter(code="pa").count() == 2
    assert other.path == "dist.ot"


@pytest.mark.django_db
def test_membership_uniqueness(org_tree, make_person, make_role, make_membership):
    person = make_person()
    role = make_role()
    make_membership(person, org_tree["municipality"], role)
    with pytest.raises(IntegrityError), transaction.atomic():
        make_membership(person, org_tree["municipality"], role)


@pytest.mark.django_db
def test_unit_nested_path(org_tree):
    muni = org_tree["municipality"]
    ops = OrganizationUnit.objects.create(organization=muni, name="Ops", code="ops")
    fleet = OrganizationUnit.objects.create(
        organization=muni, name="Fleet", code="fleet", parent=ops
    )
    assert ops.path == "muni.ops"
    assert fleet.path == "muni.ops.fleet"


@pytest.mark.django_db
def test_str_representation(org_tree):
    assert str(org_tree["parish_a"]) == "dist.muni.pa"


def _single_service_manager(org_tree, make_user, make_person, make_role, make_membership, managed):
    """A member of Parish A whose service.view is scoped to one service."""
    from apps.access.models import GrantScope, GrantScopeType, RolePermission

    user = make_user()
    role = make_role(permissions=["organization.view", "service.view", "service.manage"])
    for grant in RolePermission.objects.filter(role=role):
        GrantScope.objects.create(
            role_permission=grant, scope_type=GrantScopeType.SPECIFIC_SERVICE, service=managed
        )
    make_membership(make_person(user), org_tree["parish_a"], role)
    return user


@pytest.mark.django_db
@pytest.mark.parametrize("page", ["tree", "detail"])
def test_members_see_every_service_of_their_organization(
    client, org_tree, make_user, make_person, make_role, make_membership, make_service, page
):
    from django.urls import reverse

    managed = make_service(org_tree["parish_a"], "Managed")
    sibling = make_service(org_tree["parish_a"], "Sibling")
    other_parish = make_service(org_tree["parish_b"], "Elsewhere")
    user = _single_service_manager(
        org_tree, make_user, make_person, make_role, make_membership, managed
    )
    client.force_login(user)

    if page == "tree":
        url = reverse("organizations:tree")
    else:
        url = reverse("organizations:detail", args=[org_tree["parish_a"].pk])
    body = client.get(url).content.decode()

    assert "Managed" in body and "Sibling" in body
    assert "Elsewhere" not in body
    assert reverse("services:detail", args=[managed.pk]) in body
    assert reverse("services:detail", args=[sibling.pk]) in body
    assert reverse("services:detail", args=[other_parish.pk]) not in body


@pytest.mark.django_db
def test_member_opens_sibling_service_read_only(
    client, org_tree, make_user, make_person, make_role, make_membership, make_service
):
    from django.urls import reverse

    managed = make_service(org_tree["parish_a"], "Managed")
    sibling = make_service(org_tree["parish_a"], "Sibling")
    other_parish = make_service(org_tree["parish_b"], "Elsewhere")
    user = _single_service_manager(
        org_tree, make_user, make_person, make_role, make_membership, managed
    )
    client.force_login(user)

    response = client.get(reverse("services:detail", args=[sibling.pk]))
    assert response.status_code == 200
    body = response.content.decode()
    assert reverse("dashboard:service_dashboard", args=[sibling.pk]) not in body
    assert reverse("services:deactivate", args=[sibling.pk]) not in body
    assert client.get(reverse("services:detail", args=[other_parish.pk])).status_code == 404
    assert client.get(reverse("dashboard:service_dashboard", args=[sibling.pk])).status_code == 404


@pytest.mark.django_db
def test_service_access_restriction_still_limits_listed_services(
    client,
    org_tree,
    make_user,
    make_person,
    make_role,
    make_membership,
    make_service,
    grant_service,
):
    from django.urls import reverse

    allowed = make_service(org_tree["parish_a"], "Allowed")
    make_service(org_tree["parish_a"], "Hidden")
    user = make_user()
    role = make_role(permissions=["organization.view", "service.view"])
    membership = make_membership(make_person(user), org_tree["parish_a"], role)
    grant_service(membership, allowed)
    client.force_login(user)

    body = client.get(reverse("organizations:tree")).content.decode()
    assert "Allowed" in body
    assert "Hidden" not in body
