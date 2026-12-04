"""Step function «Preencher documento» (fill in a document).

Its form in the builder says which template (``apps.documents.templating``,
e.g. ``auto_inumacao``). It fills it with the request's form answers and the
values read from its documents (``<question>.<field>``), and keeps the Word
file as a ``GeneratedDocument`` of the request.

A value not found is left «…» in yellow and listed; the step then waits for its
group to complete the missing values on «Completar» (with a live preview) and
complete it.
"""

from __future__ import annotations

from django.core.files.base import ContentFile
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_
from django.utils.translation import pgettext_lazy

from . import FunctionParam, FunctionResult, StepFunction, register_function


def template_choices() -> list[tuple[str, str]]:
    """The templates OrgService ships."""
    from apps.documents.templating import template_choices as choices

    return choices()


def template_links(code: str) -> list[tuple[str, str]]:
    """Where to get a template: the .docx itself."""
    from django.urls import reverse

    return [(_("Download template (.docx)"), reverse("documents:template", args=[code]))]


@register_function
class FillDocument(StepFunction):
    """Step function «Fill in document» (``fill_document``)."""

    code = "fill_document"
    label = _("Fill in document")
    description = _(
        "Fills the chosen Word template with the form answers and the values read "
        "from the documents. Values not found are left highlighted; the step's group "
        "completes them on «Complete» and then completes the step."
    )
    #: The task's «Completar» page (the shared validation page, its own template):
    #: missing values are written there, then the step's group completes it (the
    #: flow waits until then).
    validation_url_name = "requests:task_validate"
    card_template = "offerings/functions/fill_document.html"
    validation_template = "requests/validate_document.html"

    def validation_context(self, view) -> dict:
        """The draft and one row per variable — missing first — with the value now
        in the document (or the one a person wrote)."""
        document = view.task.generated_documents.order_by("-pk").first()
        written = (document.values or {}) if document else {}
        rows = list((view.task.result or {}).get("fields") or [])
        for row in rows:
            row["current"] = written.get(row["path"].split("|")[0].strip(), row.get("value", ""))
            row["input_path"] = row["path"].split("|")[0].strip()
        rows.sort(key=lambda r: r.get("state") != "missing")
        return {"document": document, "rows": rows}

    def validation_post(self, view):
        """«Guardar»: write the draft again with the values the person wrote."""
        from django.contrib import messages
        from django.core.exceptions import PermissionDenied
        from django.shortcuts import redirect

        request = view.request
        action = request.POST.get("action")
        if action not in ("save", "preview"):
            return None
        if not view.can_confirm():
            raise PermissionDenied
        values = dict(
            zip(request.POST.getlist("path"), request.POST.getlist("value"), strict=False)
        )
        if action == "preview":
            return self.preview(view.task, values)
        details = self.complete_values(view.task, values)
        if details["missing"]:
            messages.warning(
                request,
                _("Saved: %(n)d values still to complete.") % {"n": len(details["missing"])},
            )
        else:
            messages.success(request, _("Saved: the document is complete."))
        return redirect(request.path)

    params = (
        FunctionParam(
            "template",
            pgettext_lazy("document template", "Template"),
            template_choices,
            help_text=_("The document to fill in for each request."),
            links=template_links,
        ),
    )

    def run(self, task) -> FunctionResult:
        """Fill the step's template for the task's request.

        Args:
            task: The running ``OfferingTask``; its execution's subject must be a
                ``Request``.

        Returns:
            A :class:`FunctionResult`, ``ok`` whenever the document was written.
            Its details hold the ``GeneratedDocument``, the template and the
            variables filled and missing.
        """
        from apps.requests.models import GeneratedDocument, Request

        request = task.execution.subject
        if not isinstance(request, Request):
            return FunctionResult(False, N_("This function only runs on requests."))
        template = self.config(task).get("template", "")
        if template not in dict(template_choices()):
            return FunctionResult(
                False,
                N_("No template chosen for this step: choose one in the offering builder."),
            )
        name = f"{template}_pedido_{request.pk}.docx"
        document = GeneratedDocument(request=request, task=task, template=template, name=name)
        details = write(document, request)
        return FunctionResult(
            ok=True,
            awaits_person=True,  # the step's group completes it on «Completar»
            summary=SUMMARY,
            details=details,
        )

    def progress(self, task):
        """«Completar 0/1» → «Completo 1/1»: the document, complete once nothing is missing."""
        document = task.generated_documents.order_by("-pk").first()
        if document is None:
            return None
        return {"action": "complete", "total": 1, "done": 0 if document.missing else 1}

    def ready_to_complete(self, task) -> list[str]:
        document = task.generated_documents.order_by("-pk").first()
        if document is None or document.missing:
            return [N_("The document still has values to complete.")]
        return []

    @staticmethod
    def preview(task, values: dict):
        """Live preview while a person types: the document filled with the values
        on the page (on top of the saved ones), as HTML. Nothing is saved."""
        from django.http import JsonResponse

        from apps.documents.templating import fill, request_context, with_values
        from file_writer_service import docx_to_html

        document = task.generated_documents.order_by("-pk").first()
        if document is None:
            return JsonResponse({"ok": False}, status=404)
        merged = {
            **(document.values or {}),
            **{p: v.strip() for p, v in values.items() if v and v.strip()},
        }
        result = fill(document.template, with_values(request_context(document.request), merged))
        # docx_to_html escapes all the document's text.
        return JsonResponse(
            {"ok": True, "html": docx_to_html(result.content), "missing": len(result.missing)}
        )

    @staticmethod
    def complete_values(task, values: dict) -> dict:
        """Write the document again with the values a person completed (``{path:
        value}``, on top of the earlier ones) and update the task's report."""
        document = task.generated_documents.order_by("-pk").first()
        document.values = {
            **(document.values or {}),
            **{p: v.strip() for p, v in values.items() if v and v.strip()},
        }
        details = write(document, document.request)
        task.result = {**(task.result or {}), **details}
        task.save(update_fields=["result", "updated_at"])
        return details


SUMMARY = N_("Document filled in: %(filled)d of %(total)d fields; %(missing)d to complete.")


def write(document, request) -> dict:
    """Fill the document's template for the request — what was read, with the
    values a person completed on top — save it, and return the task's report."""
    from apps.documents.templating import fill, request_context, with_values

    context = with_values(request_context(request), document.values)
    result = fill(document.template, context)
    document.filled, document.missing = result.filled, result.missing
    document.file.save(document.name, ContentFile(result.content), save=True)
    total = len(result.filled) + len(result.missing)
    return {
        "params": {"filled": len(result.filled), "total": total, "missing": len(result.missing)},
        "generated_document": document.pk,
        "template": document.template,
        "document_name": document.name,
        "filled": result.filled,
        "missing": result.missing,
        "fields": document_rows(request, context, result),
    }


def _values(context, out=None) -> dict[str, str]:
    """Every value of a template context, by its variable path."""
    from file_writer_service import Value

    out = {} if out is None else out
    for item in context.values():
        if isinstance(item, Value):
            out[item.path] = str(item)
        elif isinstance(item, dict):
            _values(item, out)
    return out


def document_rows(request, context, result) -> list[dict]:
    """One row per variable of the filled document, for the step's report: what it
    is (its label in the request form), the value written, and ``filled`` or
    ``missing``. A missing ``a | b`` names both alternatives."""
    from apps.documents.templating import form_variables

    labels = form_variables(request.offering) if request.offering_id else {}
    values = _values(context)

    def label(path):
        return " | ".join(labels.get(p.strip(), p.strip()) for p in path.split("|"))

    return [
        {"path": p, "label": label(p), "value": values.get(p, ""), "state": "filled"}
        for p in result.filled
    ] + [{"path": p, "label": label(p), "value": "", "state": "missing"} for p in result.missing]
