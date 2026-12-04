"""Teams of a service: managed by its Service Manager, picked in «Quem realiza»."""

import pytest
from django.urls import reverse

from apps.services.models import Team
from tests.test_step_functions import world  # noqa: F401

pytestmark = pytest.mark.django_db


def test_service_manager_creates_a_team_of_people_of_the_service(world, client, make_user):  # noqa: F811
    client.force_login(world["user"])  # service.manage? the world role has offering.manage
    from apps.access.models import Permission

    perm, _ = Permission.objects.get_or_create(
        code="service.manage", defaults={"label": "Manage service", "module": "services"}
    )
    world["role"].permissions.add(perm, through_defaults={"active": True})

    directory = client.get(reverse("people:directory")).content.decode()
    assert reverse("people:teams") in directory  # «Equipas» on /people/
    response = client.post(
        reverse("people:team_create"),
        {
            "service": world["service"].pk,
            "name": "Equipa A",
            "members": [world["worker"].pk],
        },
    )
    assert response.status_code == 302, response.content.decode()[:400]
    team = Team.objects.get(name="Equipa A")
    assert list(team.members.all()) == [world["worker"]]

    # Only people working in the service.
    outsider = make_user()
    from apps.people.models import Person

    stranger = Person.objects.create(user=outsider, full_name="Fora")
    response = client.post(
        reverse("people:team_create"),
        {
            "service": world["service"].pk,
            "name": "Equipa B",
            "members": [stranger.pk],
        },
    )
    assert response.status_code == 200 and not Team.objects.filter(name="Equipa B").exists()

    page = client.get(reverse("people:teams")).content.decode()
    assert "Equipa A" in page and reverse("people:team_edit", args=[team.pk]) in page


def test_people_without_service_manage_see_teams_but_cannot_create(world, client):  # noqa: F811
    Team.objects.create(service=world["service"], name="Equipa A")
    client.force_login(world["worker_user"])
    page = client.get(reverse("people:teams")).content.decode()
    assert "Equipa A" in page and reverse("people:team_create") not in page
    assert client.get(reverse("people:team_create")).status_code == 403
