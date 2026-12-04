"""The «Criar agendamento» card says where the scheduling is, from its appointments now
(not the summary stored when the step started), and what to do next."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.offerings.functions import get_function
from apps.requests.models import Appointment, AppointmentStatus
from tests.test_step_functions import make_flow, start, world  # noqa: F401

pytestmark = pytest.mark.django_db


def _card(task):
    task.refresh_from_db()
    return get_function("create_appointment").primary_action(task, task.result)


def test_the_card_follows_the_appointments(world, django_capture_on_commit_callbacks):  # noqa: F811
    flow = make_flow(world, "create_appointment", role=world["exec_role"])
    execution = start(world, flow, django_capture_on_commit_callbacks)
    task = execution.tasks.get(step=flow["auto"])

    card = _card(task)
    assert (card.label, card.tone, card.count) == ("Schedule", "amber", "")
    assert card.summary == "Waiting for the appointment to be scheduled."

    now = timezone.now()
    later = Appointment.objects.create(
        subject=flow["request"],
        task=task,
        title="Visita",
        starts_at=now + timedelta(days=2),
        ends_at=now + timedelta(days=2, hours=1),
    )
    card = _card(task)
    assert card.summary.startswith("Scheduled for ") and card.count == "1"

    later.status = AppointmentStatus.IN_PROGRESS
    later.save()
    card = _card(task)
    assert card.summary == "Appointment in progress."
    assert (card.tone, card.box_tone) == ("blue", "blue")  # the «Em curso» blue
    from apps.common.templatetags.ui import function_card

    assert function_card(task, task.result)["tone"] == "blue"

    # Marked done (even before its planned end): it took place, the step waits for a confirmation.
    later.status = AppointmentStatus.DONE
    later.save()
    card = _card(task)
    assert (card.label, card.tone, card.count) == ("Confirm", "amber", "1")
    assert card.summary == "The appointment took place: confirm the step."

    # A cancelled one is not counted.
    later.status = AppointmentStatus.CANCELLED
    later.save()
    assert _card(task).count == ""  # none left: no «0» on the button


def test_appointment_badges_use_the_status_colours_of_requests_and_tasks(world):  # noqa: F811
    """One colour per status everywhere (ui.pill_class); a pause's date still to come is amber."""
    from django.template.loader import render_to_string

    from apps.common.templatetags.ui import pill_class

    flow = make_flow(world, "create_appointment", role=world["role"], on_error=False)
    now = timezone.now()
    rows = {
        status: Appointment.objects.create(
            subject=flow["request"],
            title=status,
            status=status,
            starts_at=now,
            ends_at=now + timedelta(hours=1),
        )
        for status in ("SCHEDULED", "IN_PROGRESS", "DONE", "CANCELLED")
    }
    pause = Appointment.objects.create(
        subject=flow["request"], title="Pausa", starts_at=now, kind=Appointment.Kind.PAUSE
    )
    assert {s: a.colour_key for s, a in rows.items()} == {s: s for s in rows}
    assert pause.colour_key == "WAITING"
    html = render_to_string("requests/_appointments.html", {"appointments": list(rows.values())})
    for status in rows:
        assert pill_class(status) in html
