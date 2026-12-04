"""What may be done to an appointment, and doing it.

The actions of the menu in every appointment's dropdown:

* ``edit``        title, description and place (not the date);
* ``reschedule``  a new date. The old appointment stays as history, *Cancelled*, with
                  the reason in ``cancellation_text``; a new one takes its place with
                  the same people. An appointment that came from pausing a task
                  («Waiting for a scheduled date») is rescheduled through that task's
                  *Edit pause* instead, so the pause and its date never disagree;
* ``start``       the appointment begins (*In progress*, ``started_at``);
* ``stop``        it ends (*Done*, ``finished_at``);
* ``cancel``      it will not take place (the reason is optional here, to keep the
                  original *Cancelar* working);
* ``approve``     one made on «Agendar» waits for a manager of the service (*Awaiting
                  approval*): they approve it, choosing its participants of the team
                  that attends, and it becomes *Scheduled*.

Only people who may manage the appointment (its task's assignee, or a holder of
``appointment.manage`` on the service) see them. Appointments that were already
*Scheduled* or *Cancelled* keep working unchanged.
"""

from __future__ import annotations

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.common.mixins import user_has_scoped_permission
from apps.people.models import Person
from apps.requests.models import Appointment, AppointmentParticipant, AppointmentStatus
from apps.resources.models import Facility

OPEN = (
    AppointmentStatus.PENDING_APPROVAL,
    AppointmentStatus.SCHEDULED,
    AppointmentStatus.IN_PROGRESS,
)
ACTIONS = ("approve", "edit", "reschedule", "start", "stop", "cancel")


class AppointmentForm(forms.Form):
    """One appointment of a «Criar agendamento» step (its people come separately)."""

    title = forms.CharField(label=gettext_lazy("Title"), max_length=255)
    description = forms.CharField(
        label=gettext_lazy("Description"), required=False, widget=forms.Textarea(attrs={"rows": 3})
    )
    starts_at = forms.DateTimeField(
        label=gettext_lazy("Starts at"),
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "data-datetime-picker": "start"},
            format="%Y-%m-%dT%H:%M",
        ),
    )
    ends_at = forms.DateTimeField(
        label=gettext_lazy("Ends at"),
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "data-datetime-picker": "end"}, format="%Y-%m-%dT%H:%M"
        ),
    )
    location = forms.CharField(label=gettext_lazy("Location"), max_length=255, required=False)
    # «Local» picked from the attending service's buildings (see location_facilities);
    # the widget posts its pk, the name goes in ``location``.
    facility = forms.ModelChoiceField(
        queryset=Facility.objects.none(), required=False, widget=forms.HiddenInput
    )

    def __init__(self, *args, facilities=None, **kwargs):
        super().__init__(*args, **kwargs)
        if facilities is not None:
            self.fields["facility"].queryset = facilities
        for field in self.fields.values():
            field.widget.attrs.setdefault(
                "class",
                "block w-full rounded-lg border border-zinc-300 px-3 py-2 text-sm "
                "focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500",
            )

    @property
    def facility_options(self) -> list[dict]:
        """The buildings «Local» suggests (for the widget's json_script)."""
        return [
            {"id": f.pk, "name": f.name, "address": f.address, "service": f.service.name}
            for f in self.fields["facility"].queryset.select_related("service")
        ]

    def clean(self):
        data = super().clean()
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", gettext_lazy("The end must be after the start."))
        facility = data.get("facility")
        if facility is not None:
            # A building: its name is the place; text changed afterwards is a free place.
            if not data.get("location"):
                data["location"] = facility.name
            elif data["location"] != facility.name:
                data["facility"] = None
        return data


def attending_service(task):
    """The service that carries out a task's appointments: the «Executar agendamento»
    step's when a «Criar agendamento» step schedules for it, else the task's own."""
    from apps.offerings.functions.create_appointment import next_step, schedules_for_next

    step = task.step
    if step.function == "create_appointment" and schedules_for_next(step):
        step = next_step(step) or step
    return step.effective_service


def location_facilities(task):
    """The buildings «Local» suggests for a task's appointments: the active facilities
    of the service that attends and of the request's own service (e.g. «Limpeza
    Urbana» cleaning at a building of «Cemitérios»); none without a task."""
    if task is None:
        return Facility.objects.none()
    services = {attending_service(task)}
    services.add(getattr(task.execution.subject, "service", None))
    ids = [s.pk for s in services if s is not None]
    if not ids:
        return Facility.objects.none()
    return Facility.objects.alive().filter(service_id__in=ids, active=True).order_by("name")


def parse_externals(data):
    """The outside participants posted with an appointment (``ext_name``, ``ext_role``,
    ``ext_email``, ``ext_phone`` lists): ``(rows, error)``; empty rows are skipped."""
    rows, error = [], ""

    def values(key):
        if hasattr(data, "getlist"):
            return data.getlist(key)
        value = data.get(key, [])
        return value if isinstance(value, list | tuple) else [value]

    for name, role, email, phone in zip(
        values("ext_name"),
        values("ext_role"),
        values("ext_email"),
        values("ext_phone"),
        strict=False,
    ):
        row = {
            "name": name.strip()[:255],
            "role": role.strip()[:128],
            "email": email.strip()[:254],
            "phone": phone.strip()[:32],
        }
        if not any(row.values()):
            continue
        if not row["name"]:
            error = _("Each outside participant needs a name.")
        elif row["email"]:
            try:
                forms.EmailField().clean(row["email"])
            except ValidationError:
                error = _("Enter a valid email address.")
        rows.append(row)
    return rows, error


def edit_form(appointment):
    """The «Novo agendamento» form, filled with this appointment, to edit it on
    «Agendar» (``(form, externals)``). Its dates are fixed once it is approved
    (then «Reagendar» changes them)."""
    from django.utils import timezone as tz

    form = AppointmentForm(
        initial={
            "title": appointment.title,
            "description": appointment.description,
            "starts_at": tz.localtime(appointment.starts_at),
            "ends_at": tz.localtime(appointment.ends_at) if appointment.ends_at else None,
            "location": appointment.location,
            "facility": appointment.facility_id,
        },
        auto_id=f"a{appointment.pk}_%s",
        facilities=location_facilities(appointment.task),
    )
    if appointment.status != AppointmentStatus.PENDING_APPROVAL:
        form.fields["starts_at"].disabled = form.fields["ends_at"].disabled = True
    externals = [
        {"name": p.name, "role": p.role_label, "email": p.email, "phone": p.phone}
        for p in appointment.participants.filter(person__isnull=True)
    ]
    return form, externals or [{}]


def _service(appointment):
    """The service the appointment belongs to: its task's, else its subject's."""
    if appointment.task_id:
        return appointment.task.step.effective_service
    return getattr(appointment.subject, "service", None)


def can_change(user, appointment) -> bool:
    """May ``user`` change this appointment? Its task's assignee, or a holder of
    ``appointment.manage`` (and, for a pause's date, a manager of the offering)."""
    if not getattr(user, "is_authenticated", False):
        return False
    task = appointment.task if appointment.task_id else None
    if task is not None:
        person = Person.objects.filter(user=user).only("pk").first()
        if person is not None and task.assigned_to_id == person.pk:
            return True
    service = _service(appointment)
    if user_has_scoped_permission(user, "appointment.manage", service=service):
        return True
    return bool(
        appointment.kind == Appointment.Kind.PAUSE
        and service is not None
        and user_has_scoped_permission(user, "offering.manage", service=service)
    )


def _attending_step(appointment):
    """The step whose team carries the appointment out: the «Executar agendamento»
    after the scheduling step, else the appointment's own step."""
    from apps.offerings.functions.create_appointment import next_step, schedules_for_next

    if not appointment.task_id:
        return None
    step = appointment.task.step
    return (next_step(step) if schedules_for_next(step) else None) or step


def can_approve(user, appointment) -> bool:
    """May ``user`` approve this appointment (its people and dates)? A manager
    (``offering.manage``) of the service that carries it out (the «Executar
    agendamento» step's)."""
    step = _attending_step(appointment)
    service = step.effective_service if step is not None else _service(appointment)
    return bool(
        getattr(user, "is_authenticated", False)
        and service is not None
        and user_has_scoped_permission(user, "offering.manage", service=service)
    )


def approval_people(appointment) -> list:
    """Who may take part, for the approval form: the team that attends (the next
    step's group when the scheduling step hands over to «Executar agendamento»,
    else the step's own group)."""
    from apps.offerings.execution import eligible_people

    step = _attending_step(appointment)
    return list(eligible_people(step)) if step is not None else []


def approval_teams(appointment) -> list[dict]:
    """The teams of the service that carries it out, for «Quem realiza»: ``[{"name",
    "members": [pk…]}]`` (only members who may take part)."""
    from apps.services.models import Team

    step = _attending_step(appointment)
    if step is None:
        return []
    allowed = {p.pk for p in approval_people(appointment)}
    teams = Team.objects.filter(service=step.effective_service, active=True).prefetch_related(
        "members"
    )
    return [
        {"name": team.name, "members": [p.pk for p in team.members.all() if p.pk in allowed]}
        for team in teams
    ]


def available_actions(appointment, user) -> list[str]:
    """The actions of the menu that apply to this appointment and this user, in order."""
    if appointment.status == AppointmentStatus.PENDING_APPROVAL:
        actions = ["approve"] if can_approve(user, appointment) else []
        if actions or can_change(user, appointment):
            actions += ["edit", "cancel"]
        return actions
    if appointment.status not in OPEN or not can_change(user, appointment):
        return []
    if appointment.kind == Appointment.Kind.PAUSE:
        current = appointment.task.pause_appointment if appointment.task_id else None
        return ["reschedule"] if current is not None and current.pk == appointment.pk else []
    actions = ["edit"]
    if appointment.status == AppointmentStatus.SCHEDULED:
        actions += ["reschedule", "start"]
    else:
        actions += ["stop"]
    return [*actions, "cancel"]


def _person(user):
    return Person.objects.filter(user=user).first()


def _text(data, key, *, required=False, limit=255):
    value = (data.get(key) or "").strip()
    if required and not value:
        raise ValidationError(_("This field is required."))
    if len(value) > limit:
        raise ValidationError(
            _("The text must not exceed %(limit)s characters.") % {"limit": limit}
        )
    return value


def _moment(data, key, *, required=False):
    """A ``datetime-local`` value as an aware datetime, or ``None`` when empty."""
    from datetime import datetime

    raw = (data.get(key) or "").strip()
    if not raw:
        if required:
            raise ValidationError(_("Choose the date."))
        return None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%dT%H:%M")
    except ValueError as exc:
        raise ValidationError(_("Enter a valid date and time.")) from exc
    return timezone.make_aware(parsed, timezone.get_current_timezone())


@transaction.atomic
def apply(appointment, user, action, data) -> Appointment:
    """Do ``action`` to ``appointment`` for ``user``.

    Args:
        appointment: The appointment.
        user: Who acts.
        action: One of :data:`ACTIONS`.
        data: The posted values (``title``, ``description``, ``location``,
            ``starts_at``, ``ends_at``, ``reason``).

    Returns:
        The appointment now in force (the new one after a reschedule).

    Raises:
        PermissionDenied: The user may not change it, or the action is not theirs to take.
        ValidationError: The action does not apply to its state, or the data is invalid.
    """
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if action not in ACTIONS:
        raise ValidationError(_("Unknown appointment action."))
    if not (can_change(user, appointment) or can_approve(user, appointment)):
        raise PermissionDenied
    if action not in available_actions(appointment, user):
        raise ValidationError(_("This appointment cannot be changed that way now."))
    now = timezone.now()
    if action == "edit":
        _edit(appointment, data)
        # «Quem realiza» on the same form: saved by who may approve (it isn't approved yet).
        if "participants_posted" in data and "approve" in available_actions(appointment, user):
            _set_people(appointment, _picked(data), require_one=False)
    elif action == "start":
        appointment.status = AppointmentStatus.IN_PROGRESS
        appointment.started_at = now
        appointment.save(update_fields=["status", "started_at", "updated_at"])
    elif action == "stop":
        appointment.status = AppointmentStatus.DONE
        appointment.finished_at = now
        appointment.save(update_fields=["status", "finished_at", "updated_at"])
    elif action == "approve":
        _approve(appointment, user, data)
    elif action == "cancel":
        appointment.status = AppointmentStatus.CANCELLED
        appointment.cancellation_text = _text(data, "reason", limit=4000)
        appointment.save(update_fields=["status", "cancellation_text", "updated_at"])
    else:
        return _reschedule(appointment, user, data)
    return appointment


def _edit(appointment, data):
    """Save the «Novo agendamento» form posted for it: title, description, place,
    the dates (only while it awaits approval) and, when posted, the outside parties.
    A short post (title, description, place only) keeps working."""
    pending = appointment.status == AppointmentStatus.PENDING_APPROVAL
    if "starts_at" not in data:  # the older, shorter edit form
        appointment.title = _text(data, "title", required=True)
        appointment.description = _text(data, "description", limit=4000)
        appointment.location = _text(data, "location")
        if appointment.facility_id and appointment.location != appointment.facility.name:
            appointment.facility = None  # the place was retyped
        appointment.save(
            update_fields=["title", "description", "location", "facility", "updated_at"]
        )
        return
    values = data.copy()
    if not pending:  # approved: its dates change through «Reagendar»
        values["starts_at"] = timezone.localtime(appointment.starts_at).strftime("%Y-%m-%dT%H:%M")
        values["ends_at"] = (
            timezone.localtime(appointment.ends_at).strftime("%Y-%m-%dT%H:%M")
            if appointment.ends_at
            else ""
        )
    form = AppointmentForm(values, facilities=location_facilities(appointment.task))
    if not form.is_valid():
        raise ValidationError([m for errors in form.errors.values() for m in errors])
    externals, error = parse_externals(data)
    if error:
        raise ValidationError(error)
    cleaned = form.cleaned_data
    appointment.title, appointment.description = cleaned["title"], cleaned["description"]
    appointment.location, appointment.facility = cleaned["location"], cleaned["facility"]
    if pending:  # approved ones keep their dates exactly («Reagendar» changes them)
        appointment.starts_at, appointment.ends_at = cleaned["starts_at"], cleaned["ends_at"]
    appointment.save(
        update_fields=[
            "title",
            "description",
            "location",
            "facility",
            "starts_at",
            "ends_at",
            "updated_at",
        ]
    )
    if "ext_name" in data:
        appointment.participants.filter(person__isnull=True).delete()
        for row in externals:
            AppointmentParticipant.objects.create(
                appointment=appointment,
                name=row["name"],
                role_label=row["role"],
                email=row["email"],
                phone=row["phone"],
            )


def _picked(data) -> list[str]:
    """The people ticked in «Quem realiza» (``participant`` pks as posted)."""
    return data.getlist("participant") if hasattr(data, "getlist") else data.get("participant", [])


def _check_people(appointment, picked, *, require_one):
    pool = {str(p.pk) for p in approval_people(appointment)}
    if any(pk not in pool for pk in picked):
        raise ValidationError(_("Choose participants of the team that attends."))
    if require_one and not picked:
        raise ValidationError(_("Choose who carries the appointment out."))


def _set_people(appointment, picked, *, require_one):
    """Who of the attending team carries it out: exactly the people ticked (outside
    parties stay). On «Aprovar» at least one is required; «Guardar» may save none yet."""
    _check_people(appointment, picked, require_one=require_one)
    keep = {int(pk) for pk in picked}
    internal = appointment.participants.filter(person__isnull=False)
    internal.exclude(person_id__in=keep).delete()
    present = set(internal.values_list("person_id", flat=True))
    for pk in keep - present:
        AppointmentParticipant.objects.create(appointment=appointment, person_id=pk)


def _approve(appointment, user, data):
    """Approve: the manager confirms who of the attending team carries it out (the
    people ticked; outside parties stay) and its dates, and it is *Scheduled*."""
    picked = _picked(data)
    _check_people(appointment, picked, require_one=True)
    if "title" in data:  # the same form as «Guardar»: its fields are saved too
        _edit(appointment, data)
        starts_at, ends_at = appointment.starts_at, appointment.ends_at
    else:
        starts_at = _moment(data, "starts_at") or appointment.starts_at
        ends_at = _moment(data, "ends_at") or appointment.ends_at
        if ends_at is not None and ends_at <= starts_at:
            raise ValidationError(_("The end must be after the start."))
    _set_people(appointment, picked, require_one=True)
    appointment.starts_at, appointment.ends_at = starts_at, ends_at
    appointment.status = AppointmentStatus.SCHEDULED
    appointment.approved_by = _person(user)
    appointment.approved_at = timezone.now()
    appointment.save(
        update_fields=["starts_at", "ends_at", "status", "approved_by", "approved_at", "updated_at"]
    )


def _reschedule(appointment, user, data) -> Appointment:
    reason = _text(data, "reason", required=True, limit=4000)
    starts_at = _moment(data, "starts_at", required=True)
    ends_at = _moment(data, "ends_at")
    if appointment.kind == Appointment.Kind.PAUSE:
        from apps.offerings.execution import task_action

        task_action(
            appointment.task_id,
            user,
            "edit_pause",
            reason="SCHEDULED",
            comment=reason,
            scheduled_for=starts_at.strftime("%Y-%m-%dT%H:%M"),
        )
        return appointment.task.pause_appointment
    if ends_at is None and appointment.ends_at:
        ends_at = starts_at + (appointment.ends_at - appointment.starts_at)
    if ends_at is not None and ends_at <= starts_at:
        raise ValidationError(_("The end must be after the start."))
    replacement = Appointment.objects.create(
        subject_type_id=appointment.subject_type_id,
        subject_id=appointment.subject_id,
        task=appointment.task,
        kind=appointment.kind,
        title=appointment.title,
        description=appointment.description,
        location=appointment.location,
        starts_at=starts_at,
        ends_at=ends_at,
        created_by=_person(user) or appointment.created_by,
    )
    AppointmentParticipant.objects.bulk_create(
        AppointmentParticipant(
            appointment=replacement,
            person_id=participant.person_id,
            name=participant.name,
            email=participant.email,
            phone=participant.phone,
            role_label=participant.role_label,
            is_creator=participant.is_creator,
        )
        for participant in appointment.participants.all()
    )
    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancellation_text = reason
    appointment.save(update_fields=["status", "cancellation_text", "updated_at"])
    return replacement
