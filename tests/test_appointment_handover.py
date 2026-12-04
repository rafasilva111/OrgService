"""«Criar agendamento» → «Executar agendamento»: one team schedules, another attends.

Planear limpeza (Cemitérios) sets the date and ends; the appointment moves to
Executar limpeza (another team), which is confirmed only after it took place.
"""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.offerings.builder import validate_offering_graph
from apps.offerings.execution import complete_validation, task_action
from apps.offerings.functions import get_function
from apps.offerings.models import StepType, TaskStatus
from apps.requests.models import Appointment, AppointmentStatus
from tests.test_step_functions import make_flow, start, world  # noqa: F401

pytestmark = pytest.mark.django_db


def _plan_and_execute(world):  # noqa: F811
    flow = make_flow(world, "create_appointment", role=world["role"], on_error=False)
    flow["auto"].function_config = {"title": "Limpeza"}
    flow["auto"].save()
    work = flow["work"]  # the next step becomes «Executar agendamento», another team
    work.step_type, work.function = StepType.FUNCTION, "execute_appointment"
    work.responsible_role = world["exec_role"]
    work.save()
    return flow


def test_the_scheduling_step_hands_the_appointment_to_the_execute_step(  # noqa: F811
    world, client, django_capture_on_commit_callbacks
):
    flow = _plan_and_execute(world)
    validate_offering_graph(flow["offering"])  # publishable
    execution = start(world, flow, django_capture_on_commit_callbacks)
    plan = execution.tasks.get(step=flow["auto"])
    assert plan.assigned_to is None  # nobody claims it: whoever schedules takes it

    # «Agendar» offers the executing team as participants.
    url = reverse("requests:task_schedule", args=[flow["request"].pk, plan.pk])
    client.force_login(world["user"])
    body = client.get(url).content.decode()
    assert 'value="claim"' not in body and 'value="assign"' not in body  # no claim or assign
    assert 'name="action" value="create"' in body  # they schedule straight away
    # Who of the team does it is chosen when a manager approves it, not here.
    assert 'name="participant"' not in body

    now = timezone.localtime()
    fmt = "%Y-%m-%dT%H:%M"
    response = client.post(
        url,
        {
            "action": "create",
            "title": "Limpeza",
            "location": "Cemitério",
            "starts_at": (now + timedelta(days=2)).strftime(fmt),
            "ends_at": (now + timedelta(days=2, hours=3)).strftime(fmt),
            "participant": [str(world["worker"].pk)],
            "ext_name": [""],
            "ext_role": [""],
            "ext_email": [""],
            "ext_phone": [""],
        },
    )
    assert response.status_code == 302, response.content.decode()[:500]
    appointment = Appointment.objects.get(subject_id=flow["request"].pk, title="Limpeza")
    plan.refresh_from_db()
    assert plan.assigned_to == world["actor"]  # scheduling assigned the task to them
    assert plan.activities.filter(action="claimed").exists()

    # It waits for a manager of the service, who may change the participants.
    assert appointment.status == AppointmentStatus.PENDING_APPROVAL
    scheduling = get_function("create_appointment")
    card = scheduling.primary_action(plan, plan.result)
    assert card.summary == "Waiting for the appointment to be approved."
    # «A aguardar · À espera de aprovação»: a real pause, shown on the request.
    assert plan.status == TaskStatus.WAITING
    assert plan.current_pause.detail == "APPROVAL"
    execution.refresh_from_db()
    assert execution.status == "WAITING"  # counted as waiting (productivity) too
    with pytest.raises(ValidationError):  # nobody resumes it by hand
        task_action(plan.pk, world["user"], "resume")
    flow["request"].refresh_from_db()
    assert flow["request"].status == "WAITING"
    detail = client.get(reverse("requests:detail", args=[flow["request"].pk])).content.decode()
    assert "Waiting · Waiting for approval" in detail
    # «Guardar» with «Quem realiza» ticked saves the people, without approving.
    edit = reverse("requests:appointment_action", args=[appointment.pk, "edit"])
    client.post(
        edit,
        {
            "title": "Limpeza",
            "location": "Cemitério",
            "starts_at": timezone.localtime(appointment.starts_at).strftime(fmt),
            "ends_at": timezone.localtime(appointment.ends_at).strftime(fmt),
            "participant": [str(world["worker"].pk)],
            "participants_posted": "1",
            "next": url,
        },
    )
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.PENDING_APPROVAL
    assert set(appointment.participants.values_list("person_id", flat=True)) >= {world["worker"].pk}
    # Unticking everyone and saving leaves nobody from the team (approval asks again).
    client.post(
        edit,
        {
            "title": "Limpeza",
            "location": "Cemitério",
            "starts_at": timezone.localtime(appointment.starts_at).strftime(fmt),
            "ends_at": timezone.localtime(appointment.ends_at).strftime(fmt),
            "participants_posted": "1",
            "next": url,
        },
    )
    assert not appointment.participants.filter(person__isnull=False).exists()
    approve = reverse("requests:appointment_action", args=[appointment.pk, "approve"])
    client.post(approve, {"participant": [str(world["worker"].pk)], "next": url})
    appointment.refresh_from_db()
    assert appointment.status == AppointmentStatus.SCHEDULED
    assert world["worker"].pk in set(appointment.participants.values_list("person_id", flat=True))

    # Approved, planning is done (no «Confirmar») and the appointment moves on.
    plan.refresh_from_db()
    assert plan.status == TaskStatus.DONE

    # The appointment moves to «Executar agendamento», which waits for a person.
    work = execution.tasks.get(step=flow["work"])
    appointment.refresh_from_db()
    assert appointment.task == work and work.status == TaskStatus.PENDING
    assert work.activities.filter(action="appointments_received").exists()
    # «Agendar» of the planning task still shows it after the handover.
    assert f'data-appointment-detail="{appointment.pk}"' in client.get(url).content.decode()
    executing = get_function("execute_appointment")
    card = executing.primary_action(work, work.result)
    assert card.tone == "amber" and card.summary == "Waiting for the appointment."

    # Its page lists the appointment but schedules nothing new.
    page = reverse("requests:task_schedule", args=[flow["request"].pk, work.pk])
    task_action(work.pk, world["worker_user"], "claim")
    client.force_login(world["worker_user"])
    body = client.get(page).content.decode()
    assert "Limpeza" in body and 'name="action" value="create"' not in body

    # Not before the appointment took place.
    with pytest.raises(ValidationError):
        complete_validation(work.pk, world["worker_user"])

    # «Iniciar» then «Terminar» on the appointment: finishing it finishes the step
    # (green, no «Confirmar» needed).
    def act(action):
        return client.post(
            reverse("requests:appointment_action", args=[appointment.pk, action]), {"next": page}
        )

    act("start")
    work.refresh_from_db()
    assert get_function("execute_appointment").primary_action(work, work.result).box_tone == "blue"
    act("stop")
    appointment.refresh_from_db()
    work.refresh_from_db()
    assert appointment.status == AppointmentStatus.DONE
    assert work.status == TaskStatus.DONE
    card = executing.primary_action(work, work.result)
    assert (card.label, card.tone) == ("✓ Carried out", "green")
    assert card.summary == "The appointment took place."

    # The planning card, done: what it set, even though the appointment moved on.
    plan.refresh_from_db()
    card = scheduling.primary_action(plan, plan.result)
    assert (card.label, card.tone, card.count) == ("✓ Scheduled", "green", "1 of 1")
    assert card.summary == "Appointment scheduled."


def test_execute_appointment_needs_a_scheduling_step_right_before(world):  # noqa: F811
    flow = _plan_and_execute(world)
    flow["auto"].function = "fill_form"
    flow["auto"].save()
    with pytest.raises(ValidationError, match="must be «Create appointment»"):
        validate_offering_graph(flow["offering"])


def test_scheduling_without_an_execute_step_waits_for_the_date(  # noqa: F811
    world, django_capture_on_commit_callbacks
):
    """The default (exumação): the same step attends, so it waits until it took place."""
    flow = make_flow(world, "create_appointment", role=world["role"], on_error=False)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    plan = execution.tasks.get(step=flow["auto"])
    now = timezone.now()
    Appointment.objects.create(
        subject=flow["request"],
        task=plan,
        title="Exumação",
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=1),
    )
    problems = get_function("create_appointment").ready_to_complete(plan)
    assert problems == ["Confirm only after the appointment has taken place."]


def test_only_delegable_functions_run_on_another_teams_step():
    """«Executar agendamento» may sit on a step handed to another offering (that team
    attends); automatic functions may not (they run in this offering's service)."""
    from apps.offerings.builder import _parse_function

    problems = []
    assert _parse_function({"function": "execute_appointment"}, True, problems)[0] == (
        "execute_appointment"
    )
    assert problems == []
    _parse_function({"function": "fill_form", "config": {}}, True, problems)
    assert problems == ["A step handed to another offering cannot run a function."]


def test_create_appointment_must_hand_over_to_an_execute_step(world):  # noqa: F811
    """On publish: «Criar agendamento» is always followed by «Executar agendamento»."""
    flow = make_flow(world, "create_appointment", role=world["role"], on_error=False)
    with pytest.raises(ValidationError, match="must be «Execute appointment»"):
        validate_offering_graph(flow["offering"])


def test_new_appointment_shows_who_carries_it_out(  # noqa: F811
    world, client, django_capture_on_commit_callbacks
):
    """«Novo agendamento» shows, read-only, the place, service and offering of the
    «Executar agendamento» step (the team that attends)."""
    flow = _plan_and_execute(world)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    plan = execution.tasks.get(step=flow["auto"])
    client.force_login(world["user"])
    body = client.get(
        reverse("requests:task_schedule", args=[flow["request"].pk, plan.pk])
    ).content.decode()
    block = body.split("data-responsible", 1)[1].split("</div>", 1)[0]
    service = flow["work"].effective_service
    assert f'value="{service.name}"' in block
    assert f'value="{flow["work"].effective_offering.name}"' in block
    assert "readonly" in block and 'name="' not in block  # shown, never posted


def test_schedule_page_shows_the_appointment_and_approve_links_there(  # noqa: F811
    world, client, django_capture_on_commit_callbacks
):
    """«Agendar» lists every appointment (cancelled too) and shows the picked one on
    the right, with «Aprovar»; elsewhere «Aprovar» links to it."""
    flow = _plan_and_execute(world)
    execution = start(world, flow, django_capture_on_commit_callbacks)
    plan = execution.tasks.get(step=flow["auto"])
    now = timezone.now()
    old = Appointment.objects.create(
        subject=flow["request"],
        task=plan,
        title="Antiga",
        starts_at=now,
        ends_at=now + timedelta(hours=1),
        status=AppointmentStatus.CANCELLED,
        cancellation_text="Chuva",
    )
    pending = Appointment.objects.create(
        subject=flow["request"],
        task=plan,
        title="Limpeza",
        starts_at=now + timedelta(days=1),
        ends_at=now + timedelta(days=1, hours=2),
        status=AppointmentStatus.PENDING_APPROVAL,
    )
    url = reverse("requests:task_schedule", args=[flow["request"].pk, plan.pk])
    client.force_login(world["user"])  # a manager of the service
    body = client.get(url).content.decode()
    assert f"selected: 'a{pending.pk}'" in body  # the live one is shown first
    assert 'value="create"' not in body  # one appointment at a time
    detail = body.split(f'data-appointment-detail="{pending.pk}"', 1)[1]
    assert "Approve" in detail and 'name="starts_at"' in detail  # dates and people
    assert f'data-appointment-detail="{old.pk}"' in body and "Chuva" in body  # cancelled too

    request_page = client.get(
        reverse("requests:detail", args=[flow["request"].pk])
    ).content.decode()
    assert f'href="{url}"' in request_page  # «Aprovar» goes to «Agendar»
