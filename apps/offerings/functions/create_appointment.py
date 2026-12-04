"""Step function «Criar agendamento» (create appointment).

Adds special dates to the request (e.g. the exhumation at the cemetery). The step waits
for a person of its responsible group: the task is claimed (or assigned by a
manager), and that person — always the creator and a participant — schedules
one or more appointments on the request's «Agendar» page
(``requests:task_schedule``), with people of the step's group and outside
parties. The step then waits for the appointments to take place: once every
scheduled one has ended, the person or anyone of the step's group confirms it
on the task and the request moves on.

Its form in the builder gives the default title and description of the
appointments.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_

from . import (
    TEXT,
    TEXTAREA,
    CardAction,
    FunctionParam,
    FunctionResult,
    StepFunction,
    register_function,
)

#: The step function that attends what a «Criar agendamento» step schedules.
EXECUTE_APPOINTMENT = "execute_appointment"


def next_step(step):
    """The step a scheduling step hands its appointments to (its «next»), or None."""
    from apps.offerings.models import TransitionOutcome

    transition = (
        step.outgoing.select_related("to_step").filter(outcome=TransitionOutcome.SUCCESS).first()
    )
    return transition.to_step if transition else None


def schedules_for_next(step) -> bool:
    """Whether a «Criar agendamento» step schedules for the step after it: that
    step is «Executar agendamento» (another team attends). Then this step ends once
    the date is set and the next step's group is proposed as participants."""
    following = next_step(step)
    return bool(following and following.function == EXECUTE_APPOINTMENT)


def hand_over_appointments(execution, task):
    """When an «Executar agendamento» task starts, the appointments the «Criar
    agendamento» step before it scheduled move to it. The appointment keeps one
    link, the task that attends it, so it shows on that task, in that service's
    calendar and in «Mine» of its assignee."""
    from apps.offerings.models import TaskStatus
    from apps.requests.models import Appointment, AppointmentStatus

    scheduler = (
        execution.tasks.filter(
            step__function="create_appointment",
            status=TaskStatus.DONE,
            step__outgoing__to_step=task.step,
        )
        .select_related("step")
        .order_by("-pk")
        .first()
    )
    if task.step.function != EXECUTE_APPOINTMENT or scheduler is None:
        return 0
    return (
        Appointment.objects.filter(task=scheduler, kind=Appointment.Kind.STEP)
        .exclude(status=AppointmentStatus.CANCELLED)
        .update(task=task)
    )


def scheduled_by(task):
    """The appointments a «Criar agendamento» task set: its own, and those it handed
    to the «Executar agendamento» task after it (they moved there)."""
    from django.db.models import Q

    from apps.requests.models import Appointment

    mine = Q(task=task)
    following = next_step(task.step) if schedules_for_next(task.step) else None
    if following is not None:
        mine |= Q(task__execution_id=task.execution_id, task__step=following)
    return Appointment.objects.filter(mine, kind=Appointment.Kind.STEP)


def appointment_problems(task, *, require_one=True, require_over=True) -> list[str]:
    """Why a task may not be finished yet because of its appointments (untranslated
    messages): none scheduled, one still running, or one not over yet. A *Done* one
    has taken place whatever its date. Pauses' own dates do not count."""
    from django.db.models import Max
    from django.utils import timezone

    from apps.requests.models import Appointment, AppointmentStatus

    live = task.appointments.filter(kind=Appointment.Kind.STEP).exclude(
        status=AppointmentStatus.CANCELLED
    )
    if not live.exists():
        return [N_("Schedule at least one appointment first.")] if require_one else []
    if live.filter(status=AppointmentStatus.PENDING_APPROVAL).exists():
        return [N_("Wait for a manager of the service to approve the appointment.")]
    if live.filter(status=AppointmentStatus.IN_PROGRESS).exists():
        return [N_("Stop the appointment in progress first.")]
    if require_over:
        last = live.filter(status=AppointmentStatus.SCHEDULED).aggregate(last=Max("ends_at"))[
            "last"
        ]
        if last is not None and last > timezone.now():
            return [N_("Confirm only after the appointment has taken place.")]
    return []


@register_function
class CreateAppointment(StepFunction):
    """Step function «Create appointment».

    Attributes:
        code: ``"create_appointment"``.
        label: Name shown in the builder.
        description: Explanation shown in the builder.
        params: Default ``title`` and ``description`` of the appointments.
    """

    code = "create_appointment"
    label = _("Create appointment")
    description = _(
        "Waits for the person the task is assigned to, who schedules one or more "
        "appointments of the request (date, time, place, the step's group and outside "
        "parties); they are always the creator and a participant. Once the "
        "appointments have taken place, that person or anyone of the step's group "
        "confirms it and the request moves on. Followed by «Execute appointment», it "
        "ends once the date is set: another team attends it there."
    )
    params = (
        FunctionParam(
            "title",
            _("Default title"),
            kind=TEXT,
            max_length=255,
            help_text=_("Title proposed for each appointment."),
        ),
        FunctionParam(
            "description",
            _("Default description"),
            kind=TEXTAREA,
            required=False,
            help_text=_("Description proposed for each appointment."),
        ),
    )
    validation_url_name = "requests:task_schedule"
    card_template = "offerings/functions/create_appointment.html"

    def primary_action(self, task, result):
        """The card's button and first line, from the appointments as they are now
        (the stored summary is the one from when the step started):

        - none yet: «A aguardar a marcação do agendamento.» · «Agendar»
        - one running: «Agendamento em curso.» · «Agendar»
        - still to happen: «Agendado para <data>.» · «Agendar»
        - all over (or marked done): «Agendamento realizado: falta confirmar o passo.»
          · «Confirmar» (the step is confirmed on the «Agendar» page)
        - step done: «✓ Agendado» (green)

        Amber while it waits, like its box. The counter: appointments not cancelled.
        """
        from django.urls import reverse
        from django.utils import timezone
        from django.utils.formats import date_format
        from django.utils.translation import gettext

        from apps.offerings.execution import awaiting_validation
        from apps.requests.models import AppointmentStatus

        url = reverse("requests:task_schedule", args=[task.execution.subject_id, task.pk])
        live = task.appointments.exclude(status=AppointmentStatus.CANCELLED)
        count = str(live.count() or "")  # no «0» on the button
        from apps.offerings.models import TaskStatus

        if task.status != TaskStatus.WAITING and not awaiting_validation(task):
            # Done: what it set, also those handed to the next step («1 de 1»).
            created = scheduled_by(task)
            kept = created.exclude(status=AppointmentStatus.CANCELLED).count()
            total = gettext("%(done)s of %(total)s") % {"done": kept, "total": created.count()}
            summary = (
                gettext("Appointment scheduled.")
                if kept
                else gettext("Every appointment was cancelled.")
            )
            return CardAction("✓ " + gettext("Scheduled"), url, "green", total, summary)
        if live.filter(status=AppointmentStatus.PENDING_APPROVAL).exists():
            return CardAction(
                gettext("Schedule"),
                url,
                "amber",
                count,
                gettext("Waiting for the appointment to be approved."),
            )
        if not live.exists():
            return CardAction(
                gettext("Schedule"),
                url,
                "amber",
                count,
                gettext("Waiting for the appointment to be scheduled."),
            )
        if live.filter(status=AppointmentStatus.IN_PROGRESS).exists():
            return CardAction(
                gettext("Schedule"), url, "blue", count, gettext("Appointment in progress."), "blue"
            )
        if schedules_for_next(task.step) and not self.ready_to_complete(task):
            upcoming = live.order_by("starts_at").first()
            when = date_format(timezone.localtime(upcoming.starts_at), "SHORT_DATETIME_FORMAT")
            following = next_step(task.step)
            return CardAction(
                gettext("Confirm"),
                url,
                "amber",
                count,
                gettext("Scheduled for %(date)s: confirm to hand it to «%(step)s».")
                % {"date": when, "step": following.name if following else ""},
            )
        if self.ready_to_complete(task):
            upcoming = live.filter(status=AppointmentStatus.SCHEDULED).order_by("starts_at").first()
            summary = gettext("Confirm only after the appointment has taken place.")
            if upcoming is not None:
                when = date_format(timezone.localtime(upcoming.starts_at), "SHORT_DATETIME_FORMAT")
                summary = gettext("Scheduled for %(date)s.") % {"date": when}
            return CardAction(gettext("Schedule"), url, "amber", count, summary)
        return CardAction(
            gettext("Confirm"),
            url,
            "amber",
            count,
            gettext("The appointment took place: confirm the step."),
        )

    requires_assignee = True

    def run(self, task) -> FunctionResult:
        """Make the step wait for its person to schedule the appointments.

        Args:
            task: The running ``OfferingTask``; its execution's subject must be a
                ``Request``.

        Returns:
            A :class:`FunctionResult` that awaits a person, with the defaults.
        """
        from apps.requests.models import Request

        if not isinstance(task.execution.subject, Request):
            return FunctionResult(False, N_("This function only runs on requests."))
        config = self.config(task)
        return FunctionResult(
            ok=True,
            summary=N_("Waiting for the appointment to be scheduled."),
            details={
                "title": config.get("title", ""),
                "description": config.get("description", ""),
            },
            awaits_person=True,
        )

    @staticmethod
    def finish_after_approval(task, user) -> bool:
        """After a manager approves one of its appointments: scheduling for
        «Executar agendamento», the date is set, so the step is done (no «Confirmar»)
        and the appointment moves to the team that attends it.

        Returns:
            Whether the task was completed now (nothing happens, and no error, when
            another appointment still waits or ``user`` may not complete it).
        """
        from django.core.exceptions import PermissionDenied, ValidationError
        from django.db import transaction

        from apps.offerings.execution import (
            _actor,
            awaiting_validation,
            complete_validation,
            resume_function,
        )
        from apps.offerings.models import TaskStatus
        from apps.requests.models import AppointmentStatus

        if task is None or task.step.function != "create_appointment":
            return False
        task.refresh_from_db()
        pending = task.appointments.filter(status=AppointmentStatus.PENDING_APPROVAL).exists()
        if task.status == TaskStatus.WAITING and not pending:
            resume_function(task, _actor(user))  # no longer waits for an approval
            task.refresh_from_db()
        if not schedules_for_next(task.step) or not awaiting_validation(task):
            return False
        if appointment_problems(task, require_over=False):
            return False
        try:
            with transaction.atomic():
                complete_validation(task.pk, user)
        except (PermissionDenied, ValidationError):
            return False
        return True

    @staticmethod
    def confirm_after(task):
        """When the step may be confirmed: the end of its last scheduled
        appointment (cancelled ones do not count), or ``None`` when none. Scheduling
        for the next step: never later than now (it ends once scheduled)."""
        from django.db.models import Max

        from apps.requests.models import AppointmentStatus

        if schedules_for_next(task.step):
            return None
        return task.appointments.filter(status=AppointmentStatus.SCHEDULED).aggregate(
            last=Max("ends_at")
        )["last"]

    def ready_to_complete(self, task) -> list[str]:
        """At least one appointment, none still running, and every scheduled one over,
        before the step may be confirmed. One marked *Done* has taken place.
        Scheduling for the next step: at least one appointment is enough."""
        if schedules_for_next(task.step):
            return appointment_problems(task, require_over=False)
        return appointment_problems(task)
