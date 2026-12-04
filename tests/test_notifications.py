"""Notifications for new and newly assigned requests, incidents, problems and changes."""

import pytest
from django.urls import reverse

from apps.changes.models import Change
from apps.incidents.models import Incident
from apps.notifications.models import Notification, NotificationKind
from apps.notifications.notify import notifications_muted
from apps.problems.models import Problem
from apps.requests.models import Request
from apps.services.models import ServiceActor


@pytest.fixture
def team(org_tree, make_service, make_person, make_user, make_role):
    """A service with a manager and a worker (named actors) and an outsider."""
    service = make_service(org_tree["parish_a"], name="Cemitérios")
    role = make_role()
    manager = make_person(make_user("manager"), name="Manager")
    worker = make_person(make_user("worker"), name="Worker")
    outsider = make_person(make_user("outsider"), name="Outsider")
    for person in (manager, worker):
        ServiceActor.objects.create(service=service, role=role, person=person)
    return {
        "service": service,
        "role": role,
        "manager": manager,
        "worker": worker,
        "outsider": outsider,
    }


def _kinds(person):
    return set(Notification.objects.filter(recipient=person).values_list("kind", flat=True))


def test_new_request_notifies_the_team_and_the_citizen(
    team, make_person, make_user, django_capture_on_commit_callbacks
):
    citizen = make_person(make_user("citizen"), name="Citizen", person_type="CITIZEN")
    with django_capture_on_commit_callbacks(execute=True):
        request = Request.objects.create(
            service=team["service"],
            title="Limpeza da campa",
            requester=citizen,
            created_by=citizen,
        )
    for person in (team["manager"], team["worker"]):
        note = Notification.objects.get(recipient=person)
        assert note.kind == NotificationKind.NEW
        assert note.text == "New request: Limpeza da campa"
        assert note.url == reverse("requests:detail", args=[request.pk])
    receipt = Notification.objects.get(recipient=citizen)
    assert receipt.kind == NotificationKind.RECEIVED
    assert receipt.url == reverse("citizen:request_detail", args=[request.pk])
    assert not Notification.objects.filter(recipient=team["outsider"]).exists()


def test_creator_on_the_team_gets_no_notification_or_receipt(
    team, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        Request.objects.create(
            service=team["service"],
            title="Pedido interno",
            requester=team["worker"],
            created_by=team["worker"],
        )
    assert _kinds(team["worker"]) == set()
    assert _kinds(team["manager"]) == {NotificationKind.NEW}


def test_assignment_notifies_the_assignee_once(team, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        incident = Incident.objects.create(
            service=team["service"],
            title="Portão avariado",
            reported_by=team["manager"],
            assigned_to=team["worker"],
        )
    # Assigned beats new: one notification for the worker.
    assert list(
        Notification.objects.filter(recipient=team["worker"]).values_list("kind", flat=True)
    ) == [NotificationKind.ASSIGNED]

    with django_capture_on_commit_callbacks(execute=True):
        incident = Incident.objects.get(pk=incident.pk)
        incident.title = "Portão avariado (norte)"
        incident.save()  # same assignee: nothing new
        incident.assigned_to = team["outsider"]
        incident.save()
    assert Notification.objects.filter(recipient=team["worker"]).count() == 1
    note = Notification.objects.get(recipient=team["outsider"])
    assert note.kind == NotificationKind.ASSIGNED
    assert note.text == "Incident assigned to you: Portão avariado (norte)"


def test_self_assignment_at_creation_is_not_notified(team, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        Request.objects.create(
            service=team["service"],
            title="Eu trato",
            created_by=team["worker"],
            assigned_to=team["worker"],
        )
    assert _kinds(team["worker"]) == set()


def test_role_only_actor_reaches_members_with_access(
    team,
    make_person,
    make_user,
    make_membership,
    grant_service,
    make_service,
    org_tree,
    django_capture_on_commit_callbacks,
):
    role_holder = make_person(make_user("holder"))
    other_service_holder = make_person(make_user("elsewhere"))
    ServiceActor.objects.create(service=team["service"], role=team["role"])
    make_membership(role_holder, org_tree["parish_a"], team["role"])
    restricted = make_membership(other_service_holder, org_tree["parish_a"], team["role"])
    grant_service(restricted, make_service(org_tree["parish_a"], name="Jardins"))
    with django_capture_on_commit_callbacks(execute=True):
        Problem.objects.create(service=team["service"], title="Infiltrações")
    assert _kinds(role_holder) == {NotificationKind.NEW}
    assert _kinds(other_service_holder) == set()


def test_change_without_service_goes_to_the_organization(
    org_tree,
    make_person,
    make_user,
    make_membership,
    make_role,
    django_capture_on_commit_callbacks,
):
    member = make_person(make_user("member"))
    make_membership(member, org_tree["parish_a"], make_role())
    with django_capture_on_commit_callbacks(execute=True):
        Change.objects.create(organization=org_tree["parish_a"], title="Novo horário")
    note = Notification.objects.get(recipient=member)
    assert note.text == "New change: Novo horário"


def test_rolled_back_or_muted_creations_notify_nobody(team, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False):
        Request.objects.create(service=team["service"], title="Nunca confirmado")
    with notifications_muted(), django_capture_on_commit_callbacks(execute=True):
        Request.objects.create(service=team["service"], title="Seed")
    assert not Notification.objects.exists()


def test_text_follows_the_reader_language(team, django_capture_on_commit_callbacks):
    from django.utils import translation

    with django_capture_on_commit_callbacks(execute=True):
        Request.objects.create(service=team["service"], title="Campa 12")
    note = Notification.objects.filter(recipient=team["manager"]).get()
    with translation.override("pt"):
        assert note.text == "Novo pedido: Campa 12"


def test_opening_marks_read_and_follows_the_link(team, client, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        request = Request.objects.create(service=team["service"], title="Abrir")
    note = Notification.objects.get(recipient=team["manager"])
    client.force_login(team["manager"].user)
    response = client.get(reverse("notifications:open", args=[note.pk]))
    assert response.url == reverse("requests:detail", args=[request.pk])
    note.refresh_from_db()
    assert note.read_at is not None

    client.force_login(team["worker"].user)
    assert client.get(reverse("notifications:open", args=[note.pk])).status_code == 404


def test_citizen_portal_lists_own_notifications(
    team, client, make_person, make_user, django_capture_on_commit_callbacks
):
    citizen = make_person(make_user("cidadao"), person_type="CITIZEN")
    with django_capture_on_commit_callbacks(execute=True):
        Request.objects.create(service=team["service"], title="Candeeiro", requester=citizen)
    client.force_login(citizen.user)
    body = client.get(reverse("citizen:notifications")).content.decode()
    assert "We received your request: Candeeiro" in body
    home = client.get(reverse("citizen:home")).content.decode()
    assert reverse("citizen:notifications") in home


# ------------------------------------------------------------ live (WebSocket)
def test_notification_socket_only_hears_its_own_user(make_user, make_person):
    import json

    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer
    from channels.testing import WebsocketCommunicator
    from django.contrib.auth.models import AnonymousUser

    from apps.notifications.consumers import NotificationConsumer
    from apps.notifications.live import NOTIFICATIONS_EVENT, notifications_group

    mine, other = make_user("mine"), make_user("other")

    def socket(user):
        communicator = WebsocketCommunicator(NotificationConsumer.as_asgi(), "/ws/notifications/")
        communicator.scope["user"] = user
        return communicator

    async def scenario():
        listening, bystander, anonymous = socket(mine), socket(other), socket(AnonymousUser())
        assert (await listening.connect())[0] and (await bystander.connect())[0]
        connected, code = await anonymous.connect()
        assert not connected and code == 4403
        await get_channel_layer().group_send(
            notifications_group(mine.pk), {"type": NOTIFICATIONS_EVENT}
        )
        assert json.loads(await listening.receive_from()) == {"type": "notifications"}
        assert await bystander.receive_nothing()
        await listening.disconnect()
        await bystander.disconnect()

    async_to_sync(scenario)()


def test_unread_count_and_read_all_are_live(
    team, client, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.notifications import live

    manager = team["manager"]
    Notification.objects.create(recipient=manager, kind=NotificationKind.MESSAGE, message="a")
    Notification.objects.create(recipient=manager, kind=NotificationKind.MESSAGE, message="b")
    client.force_login(manager.user)
    assert client.get(reverse("notifications:count")).json() == {"unread": 2}

    sent = []
    monkeypatch.setattr(live, "_send_to_users", lambda user_ids: sent.append(set(user_ids)))
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("notifications:read_all"))
    assert sent == [{manager.user_id}]
    assert client.get(reverse("notifications:count")).json() == {"unread": 0}


def test_pages_listen_for_new_notifications(team, client, make_person, make_user):
    client.force_login(team["manager"].user)
    body = client.get(reverse("notifications:list")).content.decode()
    assert "/ws/notifications/" in body
    assert 'hx-trigger="notifications:open"' in body

    citizen = make_person(make_user("portal"), name="Portal", person_type="CITIZEN")
    client.force_login(citizen.user)
    portal = client.get(reverse("citizen:notifications")).content.decode()
    assert "/ws/notifications/" in portal
    assert "data-notif-count" in portal and "data-live-notifications" in portal


# ------------------------------------------------------------ delete (the trash)
def _note(person, message="Olá", *, read=False):
    from django.utils import timezone

    return Notification.objects.create(
        recipient=person,
        kind=NotificationKind.MESSAGE,
        message=message,
        read_at=timezone.now() if read else None,
    )


def test_only_a_seen_notification_can_be_deleted_and_only_by_its_recipient(team, client):
    seen = _note(team["manager"], "seen", read=True)
    unseen = _note(team["manager"], "unseen")
    delete = reverse("notifications:delete", args=[seen.pk])

    client.force_login(team["worker"].user)  # somebody else's
    assert client.post(delete).status_code == 404
    assert Notification.objects.filter(pk=seen.pk).exists()

    client.force_login(team["manager"].user)
    assert client.get(delete).status_code == 405  # a link cannot delete
    assert client.post(reverse("notifications:delete", args=[unseen.pk])).status_code == 404
    assert Notification.objects.filter(pk=unseen.pk).exists()  # unseen ones stay

    response = client.post(delete)
    assert response.status_code == 302 and response.url == reverse("notifications:list")
    assert not Notification.objects.filter(pk=seen.pk).exists()
    assert Notification.objects.filter(pk=unseen.pk).exists()


def test_delete_follows_a_same_site_next_only(team, client):
    client.force_login(team["manager"].user)
    first = _note(team["manager"], read=True)
    second = _note(team["manager"], read=True)
    assert (
        client.post(reverse("notifications:delete", args=[first.pk]), {"next": "/requests/"}).url
        == "/requests/"
    )
    assert client.post(
        reverse("notifications:delete", args=[second.pk]), {"next": "https://evil.example/"}
    ).url == reverse("notifications:list")


def test_the_trash_is_shown_on_seen_notifications_only(team, client, make_person, make_user):
    seen = _note(team["manager"], "seen", read=True)
    unseen = _note(team["manager"], "unseen")
    trash_seen = reverse("notifications:delete", args=[seen.pk])
    trash_unseen = reverse("notifications:delete", args=[unseen.pk])

    client.force_login(team["manager"].user)
    page = client.get(reverse("notifications:list")).content.decode()
    assert trash_seen in page and trash_unseen not in page
    assert "Delete notification" in page
    panel = client.get(reverse("notifications:dropdown")).content.decode()
    assert trash_seen in panel and trash_unseen not in panel
    assert reverse("notifications:read", args=[unseen.pk]) in panel

    citizen = make_person(make_user("portal"), name="Portal", person_type="CITIZEN")
    mine = _note(citizen, "mine", read=True)
    client.force_login(citizen.user)
    portal = client.get(reverse("citizen:notifications")).content.decode()
    assert reverse("notifications:delete", args=[mine.pk]) in portal
    assert reverse("notifications:delete", args=[seen.pk]) not in portal


def test_deleting_from_the_bell_returns_the_panel_and_tells_the_other_pages(
    team, client, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.notifications import live

    seen = _note(team["manager"], "gone soon", read=True)
    _note(team["manager"], "stays")
    sent = []
    monkeypatch.setattr(live, "_send_to_users", lambda user_ids: sent.append(set(user_ids)))
    client.force_login(team["manager"].user)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("notifications:delete", args=[seen.pk]), HTTP_HX_REQUEST="true"
        )
    body = response.content.decode()
    assert response.status_code == 200
    assert "gone soon" not in body and "stays" in body  # the refreshed panel
    assert 'id="notif-badge"' in body
    assert sent == [{team["manager"].user_id}]


# -------------------------------------------------------------- the app's boundaries
def test_the_notifications_app_does_not_import_offerings_at_import_time():
    """Offerings call notifications, never the other way round (ADR 026)."""
    import ast
    from pathlib import Path

    import apps.notifications

    for path in Path(apps.notifications.__file__).parent.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        for node in ast.parse(path.read_text()).body:  # module level only
            modules = []
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            assert not any(m.startswith("apps.offerings") for m in modules), (path.name, modules)


def test_the_model_and_its_old_urls_live_in_the_notifications_app():
    from django.apps import apps

    assert apps.get_model("notifications", "Notification")
    assert not [
        m for m in apps.get_app_config("offerings").get_models() if m.__name__ == "Notification"
    ]
    assert reverse("notifications:list") == "/notifications/"
    assert reverse("notifications:count") == "/notifications/count/"


# ------------------------------------------------------ the migration keeps the data
@pytest.mark.django_db(transaction=True)
def test_the_move_to_the_notifications_app_keeps_existing_notifications():
    """Rows of the old table are copied into the new one (ids kept, sequence advanced)."""
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    before = [("offerings", "0024_notification_status"), ("notifications", None)]
    after = [("offerings", "0025_delete_notification"), ("notifications", "0001_initial")]

    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor = MigrationExecutor(connection)  # a fresh loader sees the new history
        return executor.loader.project_state([t for t in targets if t[1] is not None]).apps

    try:
        old_apps = migrate(before)
        Person = old_apps.get_model("people", "Person")
        OldNotification = old_apps.get_model("offerings", "Notification")
        person = Person.objects.create(full_name="Old Timer", email="old@example.org")
        OldNotification.objects.create(id=41, recipient=person, message="from before", url="/x/")
        OldNotification.objects.create(
            id=42, recipient=person, message="read", read_at=person.created_at
        )

        new_apps = migrate(after)
        Notification = new_apps.get_model("notifications", "Notification")
        assert sorted(Notification.objects.values_list("id", "message")) == [
            (41, "from before"),
            (42, "read"),
        ]
        assert Notification.objects.get(pk=41).url == "/x/"
        assert Notification.objects.get(pk=42).read_at is not None
        assert "offerings_notification" not in connection.introspection.table_names()
        fresh = Notification.objects.create(recipient_id=person.pk, message="after")
        assert fresh.pk > 42  # the sequence continued after the copied ids
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
