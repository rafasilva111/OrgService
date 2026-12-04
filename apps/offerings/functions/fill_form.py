"""Step function «Preencher formulário» (fill in a form).

The step's own form, defined in the offering builder with the same question
editor as the request form (text, number, date, choice, file, address…). The
step waits for a person of its group, who fills it in on the task's page and
completes it; with «Approve or reject», the page offers both, and rejecting
follows the step's «On error» branch.

The answers are the process's context variables, not part of the request form
(its entry door): they are shown in the request's details and on the task, and
documents use them as ``{{ <step code>.<question key> }}``. Results are
**public** (the requester sees them in the portal) or **internal** (only
people with access to the step's tasks), as set on the step.

Nothing runs by itself (``manual``): no worker is involved.
"""

from __future__ import annotations

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_

from . import BOOLEAN, FORM, FunctionParam, StepFunction, register_function

CODE = "fill_form"
FILLED_SUMMARY = N_("Form filled in.")


def file_key(step_code: str, key: str) -> str:
    """``RequestAttachment.field_key`` of a file sent on a step's form."""
    from apps.offerings.request_form import STEP_FILE_PREFIX

    return f"{STEP_FILE_PREFIX}{step_code}--{key}"[:64]


def specs_of(step):
    """The step's questions as ``FormFieldSpec`` objects."""
    from apps.offerings.request_form import FormFieldSpec

    fields = (step.function_config or {}).get("fields") or []
    names = FormFieldSpec.__dataclass_fields__
    return [FormFieldSpec(**{k: v for k, v in q.items() if k in names}) for q in fields]


def is_public(step) -> bool:
    return bool((step.function_config or {}).get("public"))


def can_see(user, step) -> bool:
    """Internal results: only people with access to the step's tasks."""
    from apps.common.mixins import user_has_scoped_permission

    if is_public(step) or getattr(user, "is_superuser", False):
        return True
    return any(
        user_has_scoped_permission(user, code, service=step.effective_service)
        for code in ("offering.view", "offering.execute", "offering.manage")
    )


def saved_files(task) -> dict:
    """``{question key: RequestAttachment}`` already sent on this task's form."""
    from apps.requests.models import RequestAttachment

    ids = (task.result or {}).get("files") or {}
    found = RequestAttachment.objects.in_bulk(list(ids.values()))
    return {key: found[pk] for key, pk in ids.items() if pk in found}


def value_rows(task, include_empty=False) -> list[dict]:
    """``[{"label", "text", "attachment", "key"}]`` of a task's saved answers
    (with ``include_empty``, every question, «—» when not answered yet)."""
    from apps.offerings.request_form import answer_text

    values = (task.result or {}).get("values") or {}
    files = saved_files(task)
    rows = []
    for spec in specs_of(task.step):
        attachment = files.get(spec.key)
        text = answer_text(spec, values.get(spec.key))
        if text or attachment or include_empty:
            rows.append(
                {
                    "label": spec.label,
                    "text": text or "—",
                    "attachment": attachment,
                    "key": spec.key,
                    "help": spec.help_text,
                }
            )
    return rows


def completed_forms(request, user=None):
    """The forms filled in on a request's steps, the newest run of each step:
    ``[{"step", "task", "rows", "public", "by", "at"}]`` in step order. With
    ``user``, internal ones they may not see are left out."""
    from django.contrib.contenttypes.models import ContentType

    from apps.offerings.models import OfferingTask, TaskStatus
    from apps.requests.models import Request

    tasks = (
        OfferingTask.objects.filter(
            execution__subject_type=ContentType.objects.get_for_model(Request),
            execution__subject_id=request.pk,
            step__function=CODE,
            status=TaskStatus.DONE,
        )
        .select_related("step__offering__service", "step__service_offering__service", "assigned_to")
        .order_by("completed_at", "pk")
    )
    latest = {}
    for task in tasks:
        latest[task.step.code] = task  # a step run again: its newest answers
    out = []
    for task in sorted(latest.values(), key=lambda t: (t.step.order, t.pk)):
        if user is not None and not can_see(user, task.step):
            continue
        out.append(
            {
                "step": task.step,
                "task": task,
                "rows": value_rows(task),
                "public": is_public(task.step),
                "by": task.assigned_to,
                "at": task.completed_at,
                "decision": (task.result or {}).get("decision", ""),
            }
        )
    return out


def context_values(request) -> dict:
    """``{step code: {question key: text}}`` for document templates."""
    from apps.offerings.request_form import answer_text

    out = {}
    for form in completed_forms(request):
        values = (form["task"].result or {}).get("values") or {}
        step_values = {}
        for spec in specs_of(form["step"]):
            text = answer_text(spec, values.get(spec.key))
            if text:
                step_values[spec.key] = text
        out[form["step"].code] = step_values
    return out


@register_function
class FillForm(StepFunction):
    """Step function «Fill in form» (``fill_form``)."""

    code = CODE
    label = _("Fill in form")
    description = _(
        "Waits for a person of the step's group, who fills in this step's form "
        "(e.g. the grave's code) and completes the step. The answers are shown in the "
        "request's details and can be used in documents."
    )
    manual = True
    waiting_summary = N_("Waiting for the form to be filled in.")
    card_template = "offerings/functions/fill_form.html"
    open_label = _("Fill in")
    validation_url_name = "requests:task_validate"
    validation_template = "requests/fill_form.html"
    params = (
        FunctionParam("fields", _("Questions"), kind=FORM),
        FunctionParam(
            "public",
            _("Results visible to the requester"),
            kind=BOOLEAN,
            required=False,
            help_text=_("Off: only people with access to the step's tasks see them."),
        ),
        FunctionParam(
            "decision",
            _("Approve or reject"),
            kind=BOOLEAN,
            required=False,
            help_text=_("Rejecting follows the step's «On error» branch."),
        ),
    )

    def run(self, task):  # pragma: no cover - manual: never queued
        raise NotImplementedError

    # ------------------------------------------------------------ the page
    def form(self, view, data=None, files=None):
        from apps.offerings.request_form import RequestAnswersForm, initial_from_answers
        from apps.requests.pending_uploads import PendingUploads

        specs = specs_of(view.task.step)
        return RequestAnswersForm(
            specs,
            data=data,
            files=files,
            initial=initial_from_answers(specs, (view.task.result or {}).get("values")),
            existing_files=saved_files(view.task),
            pending=PendingUploads(view.request.session),
            # Kept files are told apart from the request form's (negative ids).
            offering_id=-view.task.pk,
        )

    def validation_context(self, view) -> dict:
        from apps.offerings.models import TransitionOutcome

        config = view.task.step.function_config or {}
        return {
            "form": getattr(view, "step_form", None) or self.form(view),
            "rows": value_rows(view.task),
            "public": bool(config.get("public")),
            "decision": bool(config.get("decision")),
            "can_reject": view.task.step.outgoing.filter(
                outcome=TransitionOutcome.FAILURE
            ).exists(),
        }

    def validation_post(self, view):
        from django.contrib import messages
        from django.core.exceptions import PermissionDenied, ValidationError
        from django.shortcuts import redirect

        from apps.offerings.execution import complete_validation
        from apps.offerings.models import TransitionOutcome

        request = view.request
        action = request.POST.get("action")
        if action not in ("save", "submit", "approve", "reject"):
            return None
        if not view.can_confirm():
            raise PermissionDenied
        form = self.form(view, request.POST, request.FILES)
        if not form.is_valid():
            form.keep_uploads()
            view.step_form = form
            return view.render_to_response(view.get_context_data(), status=400)
        self.save(
            view,
            form,
            decision={"approve": "approved", "reject": "rejected"}.get(action),
            completing=action != "save",
        )
        if action == "save":
            messages.success(request, _("Form saved."))
            return redirect(request.path)
        outcome = TransitionOutcome.FAILURE if action == "reject" else TransitionOutcome.SUCCESS
        try:
            complete_validation(view.task.pk, request.user, outcome)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(request.path)
        messages.success(request, _("Step completed: the request moves on."))
        return redirect("requests:detail", pk=view.object.pk)

    def save(self, view, form, decision=None, completing=False):
        """Keep the answers (and files) on the task, as this function's result
        (the result card needs ``function``, also on tasks that had none)."""
        from apps.offerings.execution import _activity
        from apps.people.models import Person
        from apps.requests.editing import store_upload

        task = view.task
        person = Person.objects.filter(user=view.request.user).first()
        data, uploads = form.answers()
        result = dict(task.result or {})
        files = dict(result.get("files") or {})
        existing = saved_files(task)
        for key, upload in uploads:
            attachment = store_upload(
                view.object, file_key(task.step.code, key), upload, existing.get(key), person=person
            )
            files[key] = attachment.pk
        result.update(
            values=data,
            files=files,
            filled_at=timezone.now().isoformat(),
            filled_by=person.full_name if person else "",
            function=CODE,
            ok=True,
            awaits_person=True,
            summary=FILLED_SUMMARY if completing else str(self.waiting_summary),
        )
        if decision:
            result["decision"] = decision
        task.result = result
        task.save(update_fields=["result", "updated_at"])
        form.discard_used_after_commit()
        _activity(task, person, "form_saved")

    def ready_to_complete(self, task) -> list[str]:
        values = (task.result or {}).get("values") or {}
        files = (task.result or {}).get("files") or {}
        missing = [
            spec
            for spec in specs_of(task.step)
            if spec.required
            and spec.key not in files
            and values.get(spec.key) in (None, "", [], {})
        ]
        return [N_("Fill in every required question.")] if missing else []


def file_visible(user, attachment) -> bool:
    """A request file is visible unless it was sent on an internal step form
    the user has no access to (the request's own files are always visible)."""
    from apps.offerings.models import OfferingStep
    from apps.offerings.request_form import STEP_FILE_PREFIX

    if attachment is None or not attachment.field_key.startswith(STEP_FILE_PREFIX):
        return True
    step_code = attachment.field_key[len(STEP_FILE_PREFIX) :].split("--", 1)[0]
    request = attachment.request
    step = (
        OfferingStep.objects.filter(offering_id=request.offering_id, code=step_code)
        .select_related("offering__service", "service_offering__service")
        .first()
        if request.offering_id
        else None
    )
    return step is not None and can_see(user, step)
