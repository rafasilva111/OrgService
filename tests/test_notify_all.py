"""The ``notify_all`` command: one message to everybody who can sign in."""

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.notifications import live
from apps.notifications.models import Notification, NotificationKind
from apps.people.models import PersonType

pytestmark = pytest.mark.django_db


@pytest.fixture
def people(make_user, make_person):
    staff = make_person(make_user("staff"), name="Staff")
    citizen = make_person(make_user("citizen"), name="Citizen", person_type=PersonType.CITIZEN)
    inactive_user = make_user("gone")
    inactive_user.is_active = False
    inactive_user.save(update_fields=["is_active"])
    inactive = make_person(inactive_user, name="Gone")
    no_login = make_person(None, name="No login")
    return {"staff": staff, "citizen": citizen, "inactive": inactive, "no_login": no_login}


def _recipients():
    return set(Notification.objects.values_list("recipient__full_name", flat=True))


def test_everybody_who_can_sign_in_is_notified(
    people, monkeypatch, django_capture_on_commit_callbacks
):
    pushed = []
    monkeypatch.setattr(live, "_send_to_users", lambda ids: pushed.append(set(ids)))
    with django_capture_on_commit_callbacks(execute=True):
        call_command("notify_all", "  Manutenção às 22h.  ", "--url", "/dashboard/", verbosity=0)
    assert _recipients() == {"Staff", "Citizen"}  # no inactive user, no login, no system person
    note = Notification.objects.get(recipient=people["staff"])
    assert note.kind == NotificationKind.MESSAGE and note.read_at is None
    assert note.text == "Manutenção às 22h." and note.url == "/dashboard/"
    assert pushed == [{people["staff"].user_id, people["citizen"].user_id}]


@pytest.mark.parametrize(
    "audience,expected",
    [("staff", {"Staff"}), ("citizens", {"Citizen"}), ("all", {"Staff", "Citizen"})],
)
def test_audience_narrows_the_recipients(people, audience, expected):
    call_command("notify_all", "Olá", "--audience", audience, verbosity=0)
    assert _recipients() == expected


def test_dry_run_sends_nothing(people, capsys):
    call_command("notify_all", "Olá", "--dry-run")
    assert "2 people would be notified" in capsys.readouterr().out
    assert not Notification.objects.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["  "],
        ["x" * 1001],
        ["Olá", "--url", "https://evil.example/"],
        ["Olá", "--url", "//evil.example"],
        ["Olá", "--url", "dashboard"],
    ],
)
def test_invalid_input_is_refused(people, args):
    with pytest.raises(CommandError):
        call_command("notify_all", *args, verbosity=0)
    assert not Notification.objects.exists()
