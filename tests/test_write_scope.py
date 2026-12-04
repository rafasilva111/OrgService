"""Write permissions are scoped to the organizations that grant them.

A person who manages Parish A and can only view Parish B must not be able to
change Parish B rows, even though they hold the write code somewhere.
"""

import pytest
from django.urls import reverse

from apps.services.models import Service


@pytest.fixture
def mixed_user(org_tree, make_user, make_person, make_role, make_membership):
    """Manager in Parish A, viewer in Parish B."""
    user = make_user("mixed")
    person = make_person(user=user)
    manager = make_role(
        permissions=(
            "service.view",
            "service.manage",
            "service.delete",
            "service.create",
            "organization.view",
            "organization.manage",
            "organization.delete",
            "organization.create",
        )
    )
    viewer = make_role(permissions=("service.view", "organization.view"))
    make_membership(person, org_tree["parish_a"], manager)
    make_membership(person, org_tree["parish_b"], viewer)
    return user


# ---------------------------------------------------------------- lifecycle


@pytest.mark.parametrize("action", ["services:activate", "services:deactivate", "services:delete"])
def test_service_lifecycle_outside_write_scope_is_404(
    client, org_tree, mixed_user, make_service, action
):
    target = make_service(org_tree["parish_b"], name="B service")
    client.force_login(mixed_user)

    response = client.post(reverse(action, args=[target.pk]))

    assert response.status_code == 404
    target.refresh_from_db()
    assert target.active is True
    assert target.deleted_at is None


def test_service_lifecycle_inside_write_scope_still_works(
    client, org_tree, mixed_user, make_service
):
    target = make_service(org_tree["parish_a"], name="A service")
    client.force_login(mixed_user)

    response = client.post(reverse("services:deactivate", args=[target.pk]))

    assert response.status_code == 302
    target.refresh_from_db()
    assert target.active is False


@pytest.mark.parametrize(
    "action", ["organizations:activate", "organizations:deactivate", "organizations:delete"]
)
def test_organization_lifecycle_outside_write_scope_is_404(client, org_tree, mixed_user, action):
    target = org_tree["parish_b"]
    client.force_login(mixed_user)

    response = client.post(reverse(action, args=[target.pk]))

    assert response.status_code == 404
    target.refresh_from_db()
    assert target.active is True
    assert target.deleted_at is None


def test_service_delete_needs_delete_code_in_that_organization(
    client, org_tree, make_user, make_person, make_role, make_membership, make_service
):
    """``service.manage`` alone in Parish A does not allow deleting there."""
    user = make_user("manager-only")
    person = make_person(user=user)
    make_membership(
        person,
        org_tree["parish_a"],
        make_role(permissions=("service.view", "service.manage")),
    )
    target = make_service(org_tree["parish_a"], name="A service")
    client.force_login(user)

    response = client.post(reverse("services:delete", args=[target.pk]))

    assert response.status_code == 403
    assert Service.objects.filter(pk=target.pk, deleted_at__isnull=True).exists()


# ------------------------------------------------------------------- create


def test_service_create_offers_only_write_scope_organizations(client, org_tree, mixed_user):
    client.force_login(mixed_user)

    form = client.get(reverse("services:create")).context["form"]

    choices = set(form.fields["organization"].queryset)
    assert org_tree["parish_a"] in choices
    assert org_tree["parish_b"] not in choices


def test_service_create_in_view_only_organization_is_rejected(
    client, org_tree, mixed_user, default_service_type
):
    client.force_login(mixed_user)

    response = client.post(
        reverse("services:create"),
        {
            "organization": org_tree["parish_b"].pk,
            "name": "Sneaky service",
            "status": "ACTIVE",
            "service_type": default_service_type.pk,
        },
    )

    assert response.status_code == 200  # form re-rendered with an error
    assert "organization" in response.context["form"].errors
    assert not Service.objects.filter(name="Sneaky service").exists()


def test_organization_create_offers_only_write_scope_parents(client, org_tree, mixed_user):
    client.force_login(mixed_user)

    form = client.get(reverse("organizations:create")).context["form"]

    choices = set(form.fields["parent"].queryset)
    assert org_tree["parish_a"] in choices
    assert org_tree["parish_b"] not in choices
