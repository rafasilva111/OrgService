"""The menu of an appointment: edit, reschedule, start, stop and cancel.

Existing appointments (Scheduled / Cancelled, no start or finish times) keep working;
see ``apps.requests.appointments``.
"""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.requests import appointments
from apps.requests.models import (
    Appointment,
    AppointmentParticipant,
    AppointmentStatus,
    Request,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(make_user, make_person, make_role, make_membership, org_tree, make_service):
    service = make_service(org_tree["parish_a"], "Cemitérios")
    manager_role = make_role(permissions=["service.view", "request.view", "appointment.manage"])
    viewer_role = make_role(permissions=["service.view", "request.view"])
    manager = make_person(make_user("manager"), name="Manager")
    viewer = make_person(make_user("viewer"), name="Viewer")
    make_membership(manager, org_tree["parish_a"], manager_role)
    make_membership(viewer, org_tree["parish_a"], viewer_role)
    request = Request.objects.create(service=service, title="Exumação")
    return {
        "service": service,
        "request": request,
        "manager": manager,
        "viewer": viewer,
        "make_person": make_person,
        "make_user": make_user,
    }


def _appointment(world, **overrides):
    start = timezone.now() + timedelta(days=2)
    values = {
        "subject": world["request"],
        "title": "Exumação",
        "description": "Talhão B",
        "location": "Cemitério",
        "starts_at": start,
        "ends_at": start + timedelta(hours=2),
        "created_by": world["manager"],
    }
    values.update(overrides)
    appointment = Appointment.objects.create(**values)
    AppointmentParticipant.objects.create(
        appointment=appointment, person=world["manager"], is_creator=True
    )
    AppointmentParticipant.objects.create(
        appointment=appointment, name="Família Silva", email="f@x.pt", role_label="Família"
    )
    return appointment


def _local(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


# ------------------------------------------------------------------ who sees what
def test_only_people_who_manage_appointments_get_the_menu(world):
    appointment = _appointment(world)
    assert appointments.available_actions(appointment, world["manager"].user) == [
        "edit",
        "reschedule",
        "start",
        "cancel",
    ]
    assert appointments.available_actions(appointment, world["viewer"].user) == []


def test_the_menu_follows_the_state_of_the_appointment(world):
    appointment = _appointment(world)
    user = world["manager"].user
    appointments.apply(appointment, user, "start", {})
    appointment.refresh_from_db()
    assert appointments.available_actions(appointment, user) == ["edit", "stop", "cancel"]
    appointments.apply(appointment, user, "stop", {})
    appointment.refresh_from_db()
    assert appointments.available_actions(appointment, user) == []  # done is final
    cancelled = _appointment(world, status=AppointmentStatus.CANCELLED)
    assert appointments.available_actions(cancelled, user) == []


def test_the_assignee_of_the_task_manages_its_appointments(world, make_user, make_person):
    from apps.offerings.models import (
        OfferingExecution,
        OfferingStatus,
        OfferingStep,
        OfferingTask,
        ServiceOffering,
        StepType,
    )

    offering = ServiceOffering.objects.create(
        service=world["service"], name="Funeral", status=OfferingStatus.ACTIVE
    )
    step = OfferingStep.objects.create(
        offering=offering, code="s", name="Agendar", step_type=StepType.TASK, order=10
    )
    execution = OfferingExecution.objects.create(offering=offering, current_step=step)
    worker = make_person(make_user("worker"), name="Worker")
    task = OfferingTask.objects.create(
        execution=execution, step=step, title="Agendar", assigned_to=worker
    )
    appointment = _appointment(world, task=task)
    assert "reschedule" in appointments.available_actions(appointment, worker.user)
    stranger = make_person(make_user("stranger"), name="Stranger")
    assert appointments.available_actions(appointment, stranger.user) == []


# ------------------------------------------------------------------ the actions
def test_start_then_stop_record_when_it_happened(world):
    appointment = _appointment(world)
    user = world["manager"].user
    with pytest.raises(ValidationError):  # nothing to stop yet
        appointments.apply(appointment, user, "stop", {})
    appointments.apply(appointment, user, "start", {})
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.IN_PROGRESS
    assert appointment.started_at is not None and appointment.finished_at is None
    with pytest.raises(ValidationError):  # already running
        appointments.apply(appointment, user, "start", {})
    appointments.apply(appointment, user, "stop", {})
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.DONE
    assert appointment.finished_at >= appointment.started_at


def test_edit_changes_the_text_and_never_the_date(world):
    appointment = _appointment(world)
    starts = appointment.starts_at
    appointments.apply(
        appointment,
        world["manager"].user,
        "edit",
        {
            "title": "  Exumação (nova hora) ",
            "description": "",
            "location": "Capela",
            "starts_at": _local(starts + timedelta(days=9)),
        },
    )
    appointment.refresh_from_db()
    assert appointment.title == "Exumação (nova hora)"
    assert appointment.description == "" and appointment.location == "Capela"
    assert appointment.starts_at == starts
    with pytest.raises(ValidationError):
        appointments.apply(appointment, world["manager"].user, "edit", {"title": "  "})


def test_reschedule_keeps_the_old_one_as_history_and_copies_the_people(world):
    appointment = _appointment(world)
    old_start, duration = appointment.starts_at, appointment.ends_at - appointment.starts_at
    new_start = old_start + timedelta(days=3)
    replacement = appointments.apply(
        appointment,
        world["manager"].user,
        "reschedule",
        {"starts_at": _local(new_start), "reason": "A família pediu outro dia"},
    )
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.CANCELLED
    assert appointment.cancellation_text == "A família pediu outro dia"
    assert replacement.pk != appointment.pk and replacement.status == AppointmentStatus.SCHEDULED
    assert timezone.localtime(replacement.starts_at).replace(second=0, microsecond=0) == (
        timezone.localtime(new_start).replace(second=0, microsecond=0)
    )
    assert replacement.ends_at - replacement.starts_at == duration  # same length
    assert (replacement.title, replacement.location, replacement.task_id) == (
        appointment.title,
        appointment.location,
        appointment.task_id,
    )
    assert sorted(replacement.participants.values_list("name", "is_creator")) == sorted(
        appointment.participants.values_list("name", "is_creator")
    )
    assert replacement.cancellation_text == ""


@pytest.mark.parametrize(
    "data",
    [
        {"starts_at": "2030-01-01T10:00"},
        {"reason": "x"},
        {"starts_at": "ontem", "reason": "x"},
        {"starts_at": "2030-01-02T10:00", "ends_at": "2030-01-02T09:00", "reason": "x"},
    ],
)
def test_reschedule_needs_a_reason_a_date_and_a_sane_end(world, data):
    appointment = _appointment(world)
    with pytest.raises(ValidationError):
        appointments.apply(appointment, world["manager"].user, "reschedule", data)
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.SCHEDULED
    assert Appointment.objects.count() == 1  # nothing half done


def test_cancel_takes_an_optional_reason_so_the_old_button_still_works(world):
    first, second = _appointment(world), _appointment(world)
    appointments.apply(first, world["manager"].user, "cancel", {"reason": "Chuva"})
    appointments.apply(second, world["manager"].user, "cancel", {})
    first.refresh_from_db(), second.refresh_from_db()
    assert first.status == second.status == AppointmentStatus.CANCELLED
    assert (first.cancellation_text, second.cancellation_text) == ("Chuva", "")


def test_strangers_and_unknown_actions_are_refused(world):
    appointment = _appointment(world)
    with pytest.raises(PermissionDenied):
        appointments.apply(appointment, world["viewer"].user, "start", {})
    with pytest.raises(ValidationError):
        appointments.apply(appointment, world["manager"].user, "explode", {})
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.SCHEDULED


def test_existing_appointments_keep_their_defaults(world):
    appointment = _appointment(world)
    assert appointment.status == AppointmentStatus.SCHEDULED
    assert appointment.started_at is None and appointment.finished_at is None
    assert appointment.get_status_display() == "Scheduled"


# ------------------------------------------------------------------ the view
def test_the_menu_posts_to_the_action_view(world, client):
    appointment = _appointment(world)
    page = reverse("requests:detail", args=[world["request"].pk])
    client.force_login(world["manager"].user)

    response = client.post(
        reverse("requests:appointment_action", args=[appointment.pk, "start"]), {"next": page}
    )
    assert response.status_code == 302 and response.url == page
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.IN_PROGRESS
    assert (
        client.get(
            reverse("requests:appointment_action", args=[appointment.pk, "stop"])
        ).status_code
        == 405
    )  # a link cannot act

    # An action that does not apply is explained, not a crash.
    response = client.post(
        reverse("requests:appointment_action", args=[appointment.pk, "start"]),
        {"next": page},
        follow=True,
    )
    assert "cannot be changed that way now" in response.content.decode()

    other = client.post(
        reverse("requests:appointment_action", args=[appointment.pk, "stop"]),
        {"next": "https://evil.example/"},
    )
    assert other.url == page  # never leaves the site: back to the record


def test_a_stranger_gets_a_403_and_nothing_changes(world, client):
    appointment = _appointment(world)
    client.force_login(world["viewer"].user)
    response = client.post(reverse("requests:appointment_action", args=[appointment.pk, "start"]))
    assert response.status_code == 403
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.SCHEDULED
    assert (
        client.post(reverse("requests:appointment_action", args=[999999, "start"])).status_code
        == 404
    )


# ------------------------------------------------------------------ the page
def test_the_dropdown_shows_the_menu_only_to_those_who_may_use_it(world, client):
    _appointment(world)
    url = reverse("requests:detail", args=[world["request"].pk])

    client.force_login(world["manager"].user)
    body = client.get(url).content.decode()
    assert "data-appointment-menu" in body
    for action in ("edit", "reschedule", "start", "cancel"):
        assert f"/appointments/{Appointment.objects.get().pk}/{action}/" in body
    assert 'name="reason"' in body and "Reason for this change" in body

    client.force_login(world["viewer"].user)
    body = client.get(url).content.decode()
    assert "Exumação" in body and "data-appointment-menu" not in body


def test_the_badges_use_words_and_an_icon_not_emoji(world, client):
    _appointment(world)
    client.force_login(world["manager"].user)
    body = client.get(reverse("requests:detail", args=[world["request"].pk])).content.decode()
    assert "👥" not in body
    assert "2 participants" in body and "<svg" in body


def test_the_status_chip_shows_each_state(world, client):
    first = _appointment(world, title="Um")
    second = _appointment(world, title="Dois")
    third = _appointment(world, title="Três")
    user = world["manager"].user
    appointments.apply(second, user, "start", {})
    appointments.apply(third, user, "start", {})
    appointments.apply(Appointment.objects.get(pk=third.pk), user, "stop", {})
    client.force_login(user)
    body = client.get(reverse("requests:detail", args=[world["request"].pk])).content.decode()
    assert first.get_status_display() == "Scheduled"
    for label in ("Scheduled", "In progress", "Done"):
        assert f">{label}</span>" in body


# ------------------------------------------------- the «Criar agendamento» step
def test_confirming_a_scheduling_step_with_the_new_states(world):
    from apps.offerings.functions.create_appointment import CreateAppointment
    from apps.offerings.models import (
        OfferingExecution,
        OfferingStatus,
        OfferingStep,
        OfferingTask,
        ServiceOffering,
        StepType,
    )

    offering = ServiceOffering.objects.create(
        service=world["service"], name="Exumação", status=OfferingStatus.ACTIVE
    )
    step = OfferingStep.objects.create(
        offering=offering, code="s", name="Agendar", step_type=StepType.TASK, order=10
    )
    execution = OfferingExecution.objects.create(offering=offering, current_step=step)
    task = OfferingTask.objects.create(execution=execution, step=step, title="Agendar")
    function = CreateAppointment()
    assert function.ready_to_complete(task) == ["Schedule at least one appointment first."]

    appointment = _appointment(world, task=task)  # still in the future
    assert function.ready_to_complete(task) == [
        "Confirm only after the appointment has taken place."
    ]
    user = world["manager"].user
    appointments.apply(appointment, user, "start", {})
    assert function.ready_to_complete(task) == ["Stop the appointment in progress first."]
    appointments.apply(appointment, user, "stop", {})
    assert function.ready_to_complete(task) == []  # Done has taken place, whatever the date
    from apps.common.templatetags.ui import scheduled_appointments

    assert scheduled_appointments(task) == 1
    appointments.apply(_appointment(world, task=task), user, "cancel", {})
    assert scheduled_appointments(task) == 1  # cancelled ones do not count


@pytest.mark.django_db
def test_location_takes_a_building_of_the_service_or_plain_text(org_tree, make_service):
    """«Local»: a building of the attending service is linked (its name is the place);
    one of another service is refused; text that differs from it is a free place."""
    from apps.requests.appointments import AppointmentForm
    from apps.resources.models import Facility

    service = make_service(org_tree["parish_a"], "Cemitérios")
    mine = Facility.objects.create(name="Capela", address="Rua A", service=service)
    other = Facility.objects.create(name="Noutro lado", address="Rua B", service=None)
    facilities = Facility.objects.filter(service=service)
    base = {"title": "Limpeza", "starts_at": "2030-01-10T09:00", "ends_at": "2030-01-10T10:00"}

    form = AppointmentForm({**base, "location": "", "facility": mine.pk}, facilities=facilities)
    assert form.is_valid(), form.errors
    assert form.cleaned_data["facility"] == mine and form.cleaned_data["location"] == "Capela"

    form = AppointmentForm(
        {**base, "location": "Noutro lado", "facility": other.pk}, facilities=facilities
    )
    assert not form.is_valid() and "facility" in form.errors  # not this service's

    form = AppointmentForm(
        {**base, "location": "Portão norte", "facility": mine.pk}, facilities=facilities
    )
    assert form.is_valid() and form.cleaned_data["facility"] is None  # retyped: free text
    assert form.cleaned_data["location"] == "Portão norte"
