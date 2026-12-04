"""Pages where a person finishes an automatic step of a request, and the files
they work on.

- ``RequestTaskValidateView`` (``/requests/<pk>/<task>/validate/``): the page of
  a FUNCTION task that awaits a person; one template per function
  (``StepFunction.validation_template``). «Extrair dados dos documentos»
  validates the values read from the files, «Preencher documento» completes the
  generated document. «Concluir» completes the task and the flow moves on.
- ``FileVersionView``: one version of a request file (download, or inline for
  PDFs and images on the «Validar» page).

Access follows the request: who cannot see it gets a 404.
"""

import logging

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import formats, timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import DetailView, View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.people.models import Person
from apps.requests.appointments import AppointmentForm, location_facilities, parse_externals
from apps.requests.models import FieldValidation, FileVersion, Request

logger = logging.getLogger(__name__)

#: What may be shown inline (never HTML/SVG: they could run scripts).
INLINE_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}


def visible_requests(user):
    from apps.requests.views import visible_requests as visible

    return visible(user)


def inline_type(stored) -> str:
    """Content type to show a stored file inline with, judged by its extension
    (a PDF or raster image), or "" when it must be downloaded."""
    name = stored.original_name
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return INLINE_TYPES.get(ext, "")


def serve_file(request, stored, *, filename=None):
    """Answer with a stored file: downloaded, or with ``?inline=1`` shown inline
    when it is a PDF or an image (also in a same-origin frame)."""
    if stored is None or not stored.file:
        raise Http404
    try:
        handle = stored.file.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    filename = filename or stored.original_name
    content_type = inline_type(stored) if request.GET.get("inline") else ""
    if not content_type:
        return FileResponse(handle, as_attachment=True, filename=filename)
    response = FileResponse(handle, filename=filename, content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Frame-Options"] = "SAMEORIGIN"
    return response


class FileVersionView(LoginRequiredMixin, View):
    """Download (or show inline) one version of a request file, current or older."""

    def get(self, request, pk):
        from apps.offerings.functions.fill_form import file_visible

        version = (
            FileVersion.objects.filter(
                pk=pk, attachment__request__in=visible_requests(request.user)
            )
            .select_related("attachment__request")
            .first()
        )
        if version is not None and not file_visible(request.user, version.attachment):
            raise Http404
        return serve_file(request, version)


def validation_tasks(req):
    """The FUNCTION tasks of a request whose function has a page where a person
    finishes it (newest first): ``[(task, function)]``."""
    from apps.offerings.functions import get_function
    from apps.offerings.models import OfferingTask, StepType

    tasks = (
        OfferingTask.objects.filter(
            execution__subject_type=ContentType.objects.get_for_model(Request),
            execution__subject_id=req.pk,
            step__step_type=StepType.FUNCTION,
        )
        .select_related("step__offering__service", "step__service_offering__service", "execution")
        .order_by("-pk")
    )
    out = []
    for task in tasks:
        function = get_function(task.step.function)
        if function is not None and function.validation_url_name:
            out.append((task, function))
    return out


def file_panel(attachment) -> dict:
    """Everything the «Validar» page shows about one file: its current version,
    every version, whether it can be previewed, the newest reading (``report``,
    each field with its current validation) and the validation history."""
    from apps.requests.reading import WHOLE_DOCUMENT, ocr_lines

    version = attachment.current_version
    reading = version.latest_reading() if version else None
    report = history = None
    if reading is not None:
        done = reading.current_validations()
        fields = []
        for f in reading.fields:
            v = done.get(f.get("code"))
            fields.append(
                {
                    **f,
                    "confirmed": v is not None,
                    "confirmed_value": v.value if v else "",
                    "confirmed_by": str(v.validated_by or "") if v else "",
                    "confirmed_at": v.created_at if v else None,
                }
            )
        data = reading.report or {}
        machine = bool(reading.document_type and reading.document_type.machine_readable)
        report = {
            "attachment": attachment.pk,
            "reading": reading.pk,
            "name": version.original_name,
            "document_type": reading.document_type.code if reading.document_type else "",
            "document_label": reading.document_type.label if reading.document_type else "",
            "state": reading.state,
            "stage": version.stage,
            "format": reading.format,
            "ocr": reading.ocr,
            "ocr_confidence": reading.ocr_confidence,
            "checks": reading.checks,
            "fields": fields,
            # A service error is about the fields when some were expected.
            "fields_error": reading.error if not reading.fields and machine else "",
            "error": reading.error if reading.fields or not machine else "",
            "service_warnings": data.get("warnings", []),
            "ocr_lines": ocr_lines(data),
            "document_validated": done.get(WHOLE_DOCUMENT),
            "done": len([c for c in reading.field_codes() if c in done]),
            "total": len(reading.field_codes()),
        }
        history = list(
            FieldValidation.objects.filter(reading__version=version)
            .select_related("validated_by")
            .order_by("-created_at", "-pk")
        )
    return {
        "attachment": attachment,
        "version": version,
        "versions": list(attachment.versions.all()),
        "preview": inline_type(version or attachment),
        "reading": reading,
        "report": report,
        "history": history or [],
    }


class RequestTaskValidateView(BreadcrumbsMixin, LoginRequiredMixin, DetailView):
    """The page where a person finishes a FUNCTION task. The step's group
    (``eligible_people``) or a manager works it while the task waits; a
    completed task's page is read-only."""

    model = Request
    context_object_name = "req"
    breadcrumb_parent = "requests:index"

    def get_queryset(self):
        return visible_requests(self.request.user).select_related(
            "service", "offering", "offering__offering_type", "requester"
        )

    def get_object(self, queryset=None):
        req = super().get_object(queryset)
        found = next(
            ((t, f) for t, f in validation_tasks(req) if t.pk == self.kwargs["task_pk"]), None
        )
        if found is None:
            raise Http404
        self.task, self.function = found
        return req

    def get_template_names(self):
        return [self.function.validation_template or "requests/validate.html"]

    def get_breadcrumb_title(self) -> str:
        return f"#{self.object.pk} {self.object.title} · {self.task.step.name}"

    def awaiting(self) -> bool:
        from apps.offerings.execution import awaiting_validation

        return awaiting_validation(self.task)

    def can_confirm(self) -> bool:
        from apps.offerings.execution import can_validate

        return self.awaiting() and can_validate(self.task, self.request.user)

    def person(self):
        return Person.objects.filter(user=self.request.user).first()

    def missing(self) -> list[str]:
        return [str(_(m)) for m in self.function.ready_to_complete(self.task)]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            task=self.task,
            awaiting=self.awaiting(),
            missing=self.missing(),
            can_confirm=self.can_confirm(),
            function=self.function,
        )
        ctx["can_complete"] = ctx["can_confirm"] and not ctx["missing"]
        ctx.update(self.function.validation_context(self))
        return ctx

    # ------------------------------------------- «Extrair dados dos documentos»
    def task_files(self) -> dict:
        """The files this task read, each with what was read from it."""
        attachments = (
            self.object.attachments.filter(versions__readings__task=self.task)
            .distinct()
            .select_related("current_version__validated_by", "current_version__uploaded_by")
            .prefetch_related("versions__uploaded_by")
            .order_by("pk")
        )
        documents = [file_panel(att) for att in attachments]
        tab = self.request.GET.get("tab", "")
        return {
            "documents": documents,
            "tab": int(tab) if tab.isdigit() and int(tab) < len(documents) else 0,
        }

    def files_post(self, request):
        """Validate a value, all of them, the whole document, or read a file
        again; answers JSON (``{"ok": true, …}`` or ``{"ok": false, "error"}``)."""
        from apps.requests import reading as files

        person = self.person()
        if not self.can_confirm() or person is None:
            return JsonResponse(
                {"ok": False, "error": str(_("You cannot validate these values."))}, status=403
            )
        pk = request.POST.get("attachment", "")
        attachment = (
            self.object.attachments.filter(versions__readings__task=self.task)
            .filter(pk=int(pk) if pk.isdigit() else 0)
            .distinct()
            .first()
        )
        if attachment is None or attachment.current_version_id is None:
            return JsonResponse({"ok": False, "error": str(_("Unknown file."))}, status=400)
        if request.POST.get("action") == "reread":
            files.queue_reading(attachment.current_version_id)
            return JsonResponse({"ok": True, "stage": attachment.current_version.stage})
        if request.POST.get("action") == "validate_all":
            pairs = list(
                zip(request.POST.getlist("field"), request.POST.getlist("value"), strict=False)
            )
        elif request.POST.get("action") == "validate":
            pairs = [(request.POST.get("field", ""), request.POST.get("value", ""))]
        else:
            return None
        try:
            validations = files.validate_fields(attachment, pairs, person)
        except files.NotValidatable as exc:
            return JsonResponse({"ok": False, "error": str(_(str(exc)))}, status=400)
        version = attachment.current_version
        version.refresh_from_db()
        reading = version.latest_reading()
        done = reading.current_validations()
        codes = reading.field_codes()

        def shown(validation):
            return {
                "value": validation.value,
                "by": str(validation.validated_by or ""),
                "at": formats.date_format(
                    timezone.localtime(validation.created_at), "SHORT_DATETIME_FORMAT"
                ),
            }

        answer = {
            "ok": True,
            "results": {code: shown(v) for code, v in validations.items()},
            "stage": version.stage,
            "stage_label": str(version.get_stage_display()),
            "done": len([c for c in codes if c in done]),
            "total": len(codes),
            "can_complete": self.awaiting() and not self.missing(),
        }
        if len(pairs) == 1:
            answer.update(answer["results"][pairs[0][0]])
        return JsonResponse(answer)

    # ------------------------------------------------------------------ post
    def post(self, request, *args, **kwargs):
        from apps.offerings.execution import complete_validation

        self.object = self.get_object()
        if request.POST.get("action") != "complete":
            response = self.function.validation_post(self)
            return response or JsonResponse(
                {"ok": False, "error": str(_("Unknown action."))}, status=400
            )
        try:
            complete_validation(self.task.pk, request.user)
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(request.path)
        messages.success(request, _("Step completed: the request moves on."))
        return redirect("requests:detail", pk=self.object.pk)


class RequestValidateRedirectView(LoginRequiredMixin, View):
    """A request's «Validar» link: the page of its task that waits for a person,
    else the latest one."""

    def get(self, request, pk):
        from apps.offerings.execution import awaiting_validation

        req = get_object_or_404(visible_requests(request.user), pk=pk)
        tasks = validation_tasks(req)
        chosen = next(
            ((t, f) for t, f in tasks if awaiting_validation(t)), tasks[0] if tasks else None
        )
        if chosen is None:
            messages.info(request, _("No step of this request validates its files yet."))
            return redirect("requests:detail", pk=req.pk)
        task, function = chosen
        return redirect(function.validation_url(task))


class GeneratedDocumentView(LoginRequiredMixin, View):
    """Download a document the platform wrote for a request."""

    def get(self, request, pk):
        from apps.requests.models import GeneratedDocument

        document = GeneratedDocument.objects.filter(
            pk=pk, request__in=visible_requests(request.user)
        ).first()
        if document is None or not document.file:
            raise Http404
        try:
            handle = document.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404 from exc
        return FileResponse(handle, as_attachment=True, filename=document.name)


class GeneratedDocumentPreviewView(LoginRequiredMixin, View):
    """A written document as a page (no Word needed); values still to complete
    are highlighted. Same access as the download; framed only by our own pages.

    It is shown inside a frame, so when there is nothing to show (the document is gone
    or not visible, its file is missing, or it cannot be turned into a page) the answer is
    a small page that says so — with the matching status — instead of a bare error.
    """

    @method_decorator(xframe_options_sameorigin)
    def get(self, request, pk):
        from django.shortcuts import render
        from django.utils.safestring import mark_safe

        from apps.requests.models import GeneratedDocument
        from file_writer_service import docx_to_html

        def unavailable(status, reason, document=None):
            return render(
                request,
                "requests/generated_preview_unavailable.html",
                {"document": document, "reason": reason},
                status=status,
            )

        document = GeneratedDocument.objects.filter(
            pk=pk, request__in=visible_requests(request.user)
        ).first()
        if document is None:
            # Not told apart from «not allowed»: nothing is revealed about it.
            return unavailable(
                404, _("This document does not exist any more, or you cannot see it.")
            )
        try:
            with document.file.open("rb") as handle:
                content = handle.read()
        except (FileNotFoundError, ValueError, OSError):
            return unavailable(
                404,
                _(
                    "The Word file of this document is no longer stored. "
                    "Restart the step to write it again."
                ),
                document,
            )
        try:
            # docx_to_html escapes all the document's text.
            body = mark_safe(docx_to_html(content))
        except Exception:
            logger.exception("Preview of generated document %s failed", document.pk)
            return unavailable(
                422,
                _("This document could not be shown as a page. You can still download it."),
                document,
            )
        return render(
            request, "requests/generated_preview.html", {"document": document, "body": body}
        )


# ------------------------------------------------------------ Criar agendamento
class RequestTaskScheduleView(BreadcrumbsMixin, LoginRequiredMixin, DetailView):
    """«Agendar» of one «Criar agendamento» task (``/requests/<pk>/<task>/schedule/``).

    Anyone of the step's group schedules (and takes the task if nobody has it): the
    date, place and outside parties. The appointment waits *Awaiting approval* for a
    manager of the service that carries it out (the «Executar agendamento» step's),
    who confirms its dates and the people of that team who do it; then the step is
    done. Also «Executar agendamento» tasks: their appointments, nothing new.
    """

    model = Request
    template_name = "requests/schedule.html"
    context_object_name = "req"
    breadcrumb_parent = "requests:index"

    def get_queryset(self):
        return visible_requests(self.request.user).select_related("service", "offering")

    def get_object(self, queryset=None):
        from apps.offerings.models import OfferingTask

        req = super().get_object(queryset)
        task = (
            OfferingTask.objects.filter(
                pk=self.kwargs["task_pk"],
                step__function__in=("create_appointment", "execute_appointment"),
                execution__subject_type=ContentType.objects.get_for_model(Request),
                execution__subject_id=req.pk,
            )
            .select_related(
                "step__offering__service",
                "step__service_offering__service",
                "execution",
                "assigned_to",
            )
            .first()
        )
        if task is None:
            raise Http404
        self.task = task
        return req

    def get_breadcrumb_title(self) -> str:
        return f"#{self.object.pk} {self.object.title} · {self.task.step.name}"

    def flags(self) -> dict:
        from apps.common.mixins import user_has_scoped_permission
        from apps.offerings.execution import (
            awaiting_validation,
            can_manage_appointments,
            can_validate,
            eligible_people,
        )
        from apps.offerings.functions import get_function

        user = self.request.user
        task = self.task
        person = Person.objects.filter(user=user).first()
        function = get_function(task.step.function)
        awaiting = awaiting_validation(task)
        eligible = list(eligible_people(task.step))
        # Participants come from the team that attends: this step's group, or the
        # next step's when the step schedules for it («Executar limpeza»).
        from apps.offerings.functions.create_appointment import next_step, schedules_for_next

        following = next_step(task.step) if schedules_for_next(task.step) else None
        participants = list(eligible_people(following)) if following else eligible
        is_assignee = awaiting and person is not None and task.assigned_to_id == person.pk
        manages_appointments = (
            awaiting and person is not None and can_manage_appointments(task, user)
        )
        # Nobody has it yet: anyone of the step's group schedules, and gets it then.
        takes_it = (
            awaiting
            and person is not None
            and task.assigned_to_id is None
            and person.pk in {p.pk for p in eligible}
        )
        return {
            "awaiting": awaiting,
            "eligible": eligible,
            "participants": participants,
            "attending_step": following,
            "is_assignee": is_assignee,
            # «Executar agendamento» attends what was scheduled before: nothing new here.
            "can_schedule": (is_assignee or manages_appointments or takes_it)
            and task.step.function == "create_appointment",
            "takes_it": takes_it,
            "manages_appointments": manages_appointments,
            "person": person,
            "creator": task.assigned_to or (person if manages_appointments or takes_it else None),
            "can_manage": awaiting
            and user_has_scoped_permission(
                user, "offering.manage", service=task.step.effective_service
            ),
            "can_claim": awaiting
            and task.assigned_to_id is None
            and person is not None
            and person.pk in {p.pk for p in eligible},
            "can_confirm": awaiting and can_validate(task, user),
            "confirm_after": function.confirm_after(task) if function else None,
            "ready": not function.ready_to_complete(task) if function else False,
        }

    def responsible(self, attending_step):
        """Who carries the appointment out, shown read-only on «Agendar»: the
        «Executar agendamento» step's service and offering (else this step's)."""
        from apps.services.models import place_fields

        step = attending_step or self.task.step
        return place_fields(step.effective_service, step.effective_offering)

    def defaults(self) -> dict:
        config = dict(self.task.step.function_config or {})
        return {"title": config.get("title", ""), "description": config.get("description", "")}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.flags())
        ctx["task"] = self.task
        # A «Criar agendamento» task lists what it scheduled, also those it handed to the
        # «Executar agendamento» task after it (they moved there); others, their own.
        if self.task.step.function == "create_appointment":
            from apps.offerings.functions.create_appointment import scheduled_by

            appointments = scheduled_by(self.task)
        else:
            appointments = self.task.appointments.all()
        ctx["appointments"] = appointments.select_related("created_by").prefetch_related(
            "participants__person"
        )
        ctx["form"] = kwargs.get("form") or AppointmentForm(
            initial=self.defaults(), facilities=location_facilities(self.task)
        )
        # The right column shows one appointment: the live one (there is at most one),
        # else the latest; others are picked on the left. A new one only while none is live.
        from apps.requests.models import AppointmentStatus

        listed = list(ctx["appointments"])
        live = [a for a in listed if a.status != AppointmentStatus.CANCELLED]
        ctx["can_create"] = ctx["can_schedule"] and not live
        if live:
            ctx["selected"] = f"a{live[-1].pk}"
        elif ctx["can_create"] or kwargs.get("form"):
            ctx["selected"] = "new"
        else:
            ctx["selected"] = f"a{listed[-1].pk}" if listed else ""
        ctx["responsible_fields"] = self.responsible(ctx.get("attending_step"))
        ctx["chosen"] = kwargs.get("chosen", [])
        ctx["externals"] = kwargs.get("externals") or [{}]
        ctx["external_error"] = kwargs.get("external_error", "")
        ctx["return_url"] = self.request.path
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.offerings.execution import complete_validation
        from apps.requests.models import AppointmentStatus

        self.object = self.get_object()
        flags = self.flags()
        action = request.POST.get("action", "")
        if not flags["can_confirm" if action == "complete" else "can_schedule"]:
            raise PermissionDenied
        if action == "cancel":
            updated = self.task.appointments.filter(
                pk=request.POST.get("appointment") or 0, status=AppointmentStatus.SCHEDULED
            ).update(status=AppointmentStatus.CANCELLED, updated_at=timezone.now())
            if updated:
                messages.success(request, _("Appointment cancelled."))
            return redirect(request.path)
        if action == "complete":
            try:
                complete_validation(self.task.pk, request.user)
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
                return redirect(request.path)
            messages.success(request, _("Scheduling completed."))
            return redirect("requests:detail", pk=self.object.pk)
        return self.create(request, flags)

    def create(self, request, flags):
        from django.db import transaction

        from apps.requests.models import Appointment, AppointmentParticipant, AppointmentStatus

        # One appointment at a time: a new one only once the others are cancelled.
        if self.task.appointments.exclude(status=AppointmentStatus.CANCELLED).exists():
            messages.error(request, _("This step already has an appointment."))
            return redirect(request.path)
        form = AppointmentForm(request.POST, facilities=location_facilities(self.task))
        eligible = {str(p.pk): p for p in flags["participants"]}
        picked = request.POST.getlist("participant")
        chosen = [eligible[pk] for pk in picked if pk in eligible]
        externals, external_error = parse_externals(request.POST)
        if any(pk not in eligible for pk in picked):
            form.add_error(None, _("Choose participants of the step's group."))
        if not form.is_valid() or external_error:
            return self.render_to_response(
                self.get_context_data(
                    form=form,
                    chosen=[p.pk for p in chosen],
                    externals=externals or [{}],
                    external_error=external_error,
                ),
                status=400,
            )
        # With nobody assigned, whoever of the step's group schedules takes the task
        # now (a «claim», recorded in its history); a holder of appointment.manage
        # does it on the group's behalf without taking it.
        with transaction.atomic():
            if flags["takes_it"]:
                from apps.offerings.execution import task_action

                task_action(self.task.pk, request.user, "claim")
            # A manager of the service approves it first (and may change who takes part).
            appointment = Appointment.objects.create(
                subject=self.object,
                task=self.task,
                created_by=flags["person"],
                status=AppointmentStatus.PENDING_APPROVAL,
                **form.cleaned_data,
            )
            # Who of the team carries it out is chosen by the manager who approves it
            # (the creator is not a participant by default); outside parties are given here.
            for row in externals:
                AppointmentParticipant.objects.create(
                    appointment=appointment,
                    name=row["name"],
                    role_label=row["role"],
                    email=row["email"],
                    phone=row["phone"],
                )
        # The step now waits for the approval: «A aguardar · À espera de aprovação».
        from apps.offerings.execution import wait_on_function
        from apps.offerings.models import PauseReason

        self.task.refresh_from_db()
        wait_on_function(self.task, flags["person"], PauseReason.APPROVAL)
        messages.success(request, _("Appointment sent for approval."))
        return redirect(request.path)


class AppointmentActionView(LoginRequiredMixin, View):
    """One action of an appointment's menu (``/requests/appointments/<pk>/<action>/``).

    See :mod:`apps.requests.appointments`. Goes back to ``next`` (a page of this
    site), else to the page of the appointment's record.
    """

    def post(self, request, pk, action):
        from django.utils.http import url_has_allowed_host_and_scheme

        from apps.requests import appointments
        from apps.requests.models import Appointment

        appointment = get_object_or_404(
            Appointment.objects.select_related("task__step"), pk=pk
        )
        done = {
            "edit": _("Appointment updated."),
            "reschedule": _("Appointment rescheduled."),
            "approve": _("Appointment approved."),
            "start": _("Appointment started."),
            "stop": _("Appointment finished."),
            "cancel": _("Appointment cancelled."),
        }
        try:
            appointments.apply(appointment, request.user, action, request.POST)
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            messages.success(request, done[action])
            if action in ("approve", "cancel"):
                # Scheduling for «Executar agendamento»: approved, the date is set and the
                # step is done (the appointment moves to the team that attends it).
                from apps.offerings.functions.create_appointment import CreateAppointment

                if CreateAppointment.finish_after_approval(appointment.task, request.user):
                    messages.success(request, _("Task completed."))
            if action == "stop":
                # «Executar agendamento»: finishing its appointment finishes the step.
                from apps.offerings.functions.execute_appointment import ExecuteAppointment

                if ExecuteAppointment.finish_after_appointment(appointment.task, request.user):
                    messages.success(request, _("Task completed."))
        next_url = request.POST.get("next", "")
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        subject = appointment.subject
        if isinstance(subject, Request):
            return redirect("requests:detail", pk=subject.pk)
        return redirect("dashboard")
