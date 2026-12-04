"""Step function «Executar agendamento»: attend the appointment set on the step before.

Comes right after a «Criar agendamento» step (checked on publish). When it starts, the
appointments that step scheduled move to its task, so the team of this step sees them
on the task, on its calendar and in «Mine». One of its people takes the task, starts
and stops the appointment from its menu, and confirms the step once the appointment
took place (one marked *Done* has, whatever its date). Typical use: the cemetery
plans the cleaning, the cleaning team does it.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_

from . import CardAction, FunctionResult, StepFunction, register_function
from .create_appointment import appointment_problems


@register_function
class ExecuteAppointment(StepFunction):
    """Step function «Execute appointment».

    Attributes:
        code: ``"execute_appointment"``.
        label: Name shown in the builder.
        description: Explanation shown in the builder.
    """

    code = "execute_appointment"
    label = _("Execute appointment")
    description = _(
        "Attends the appointment scheduled on the «Create appointment» step right "
        "before it, e.g. by another team. The appointment moves to this step's task; "
        "one person of its group takes the task, starts and stops the appointment, "
        "and confirms the step once it took place."
    )
    manual = True
    requires_assignee = True
    delegable = True  # usually another team's step («Executar limpeza»)
    waiting_summary = N_("Waiting for the appointment to take place.")
    validation_url_name = "requests:task_schedule"
    card_template = "offerings/functions/execute_appointment.html"

    def run(self, task) -> FunctionResult:  # pragma: no cover - manual: never queued
        """Never called: the step waits for a person as soon as it starts."""
        return FunctionResult(True, self.waiting_summary, awaits_person=True)

    @staticmethod
    def confirm_after(task):
        """The end of its last scheduled appointment (what it may be confirmed after)."""
        from django.db.models import Max

        from apps.requests.models import Appointment, AppointmentStatus

        return task.appointments.filter(
            kind=Appointment.Kind.STEP, status=AppointmentStatus.SCHEDULED
        ).aggregate(last=Max("ends_at"))["last"]

    @staticmethod
    def finish_after_appointment(task, user) -> bool:
        """After «Terminar» on one of its appointments: once none is left to happen,
        the step is done (the appointment *was* its work), so no «Confirmar» is needed.

        Returns:
            Whether the task was completed now. Nothing happens (and no error) when
            another appointment is still to come or ``user`` may not complete it.
        """
        from django.core.exceptions import PermissionDenied, ValidationError
        from django.db import transaction

        from apps.offerings.execution import awaiting_validation, complete_validation

        if task is None or task.step.function != "execute_appointment":
            return False
        if not awaiting_validation(task) or appointment_problems(task):
            return False
        try:
            with transaction.atomic():
                complete_validation(task.pk, user)
        except (PermissionDenied, ValidationError):
            return False
        return True

    def ready_to_complete(self, task) -> list[str]:
        """An appointment handed over, none running, and every scheduled one over."""
        return appointment_problems(task)

    def primary_action(self, task, result):
        """The card's line and button from the appointments as they are now:

        - none handed over: «Sem agendamento do passo de agendamento.» · «Aguardando»
        - running: «Agendamento em curso.» · «Em curso»
        - to come: «A aguardar agendamento» (the date is in the list) · «Aguardando»
        - took place: «O agendamento já se realizou: confirme o passo.» · «Confirmar»
        - step done: «✓ Realizado» (green)
        """
        from django.urls import reverse
        from django.utils.translation import gettext, pgettext

        from apps.offerings.execution import awaiting_validation
        from apps.requests.models import Appointment, AppointmentStatus

        url = reverse(self.validation_url_name, args=[task.execution.subject_id, task.pk])
        live = task.appointments.filter(kind=Appointment.Kind.STEP).exclude(
            status=AppointmentStatus.CANCELLED
        )
        # «1 de 1»: those still in force, of all it received (cancelled ones too).
        total = task.appointments.filter(kind=Appointment.Kind.STEP).count()
        count = (
            gettext("%(done)s of %(total)s") % {"done": live.count(), "total": total}
            if total
            else ""
        )
        if not awaiting_validation(task):
            return CardAction(
                "✓ " + gettext("Carried out"),
                url,
                "green",
                count,
                gettext("The appointment took place."),
            )
        if not live.exists():
            return CardAction(
                pgettext("button", "Waiting"),
                url,
                "amber",
                count,
                gettext("No appointment from the scheduling step."),
            )
        if live.filter(status=AppointmentStatus.IN_PROGRESS).exists():
            return CardAction(
                gettext("In progress"),
                url,
                "blue",
                count,
                gettext("Appointment in progress."),
                "blue",
            )
        if self.ready_to_complete(task):
            # Short: the date is in the list right under it.
            summary = gettext("Waiting for the appointment.")
            return CardAction(pgettext("button", "Waiting"), url, "amber", count, summary)
        return CardAction(
            gettext("Confirm"),
            url,
            "amber",
            count,
            gettext("The appointment took place: confirm the step."),
        )
