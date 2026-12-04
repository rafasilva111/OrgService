"""Step function «Extrair dados dos documentos» (extract document data).

Reads each machine-readable file of the request again with the extraction
service (ocr_service) and its document type's schema — the same reading as on
upload (:func:`apps.requests.reading.read_version`), recorded as a new
``FileReading`` of the file's current version — and decides:

- every document read → the task waits for the step's group: a person validates
  every field on the task's «Validar» page (``/requests/<pk>/<task>/validate/``)
  and completes it, then the flow moves on (nothing is accepted automatically);
- a document that could not be read → failure, so the step's error branch
  (e.g. «Notificar requerente») takes over;
- service down → the task blocks until the step is restarted (the request is
  not at fault).
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_

from . import FunctionResult, StepFunction, register_function

READ, FAILED = "read", "failed"
#: What the extraction service answered for a file it read (its own verdict, kept
#: on the reading; it never accepts a value: a person validates them all).
SERVICE_READ = ("auto_accepted", "review_required")


def extract_attachment(attachment, doc_type, task) -> dict:
    """Read one file again with its type's schema and summarise it for the task.

    Args:
        attachment: The ``RequestAttachment`` to read (its current version).
        doc_type: Its ``DocumentType`` (gives the field schema).
        task: The ``OfferingTask`` running the function.

    Returns:
        A summary dict for the task: the file, its document type, ``state``
        (``read`` or ``failed``), the reading's pk and fields, and any error.

    Raises:
        ExtractorUnavailable: If the service cannot be reached; the caller blocks
            the task until the step is restarted.
    """
    from apps.requests.reading import add_version, read_version

    version = attachment.current_version or add_version(attachment, read=False)
    reading = read_version(version, task=task, block_when_unavailable=True)
    report = reading.report or {}
    state = READ if reading.extraction_status in SERVICE_READ else FAILED
    error = reading.error if state == FAILED else ""
    if state == FAILED and not error:
        error = next(
            (
                str(c.get("message")) % (c.get("params") or {})
                for c in reading.checks
                if c.get("state") == "problem"
            ),
            str(N_("No field could be read.")),
        )
    return {
        "attachment": attachment.pk,
        "name": attachment.original_name,
        "document_type": doc_type.code,
        "document_label": doc_type.label,
        "reading": reading.pk,
        "state": state,
        "error": error[:500],
        "fields": reading.fields,
        "model": reading.model,
        "ocr": reading.ocr,
        "ocr_confidence": reading.ocr_confidence,
        # OrgService reads with OCR only: no vision reading, and the MRZ only
        # exists on identity cards, so their «not found» says nothing here.
        "stage_errors": [e for e in ((report.get("ocr_extraction") or {}).get("error"),) if e],
        "notes": report.get("reconciliation_notes", []),
        "service_warnings": report.get("warnings", []),
    }


@register_function
class ExtractDocumentData(StepFunction):
    """Step function «Extract document data».

    Reads every machine-readable document of the request with the extraction
    service. When every document was read, the task waits for the step's group:
    a person validates every field on the task's «Validar» page and completes
    it. A document that could not be read fails, so the step's error branch (for
    example a review step) takes over. If the service is down, the task blocks.

    Attributes:
        code: ``"extract_document_data"``.
        label: Name shown in the builder.
        description: Explanation shown in the builder.
    """

    code = "extract_document_data"
    label = _("Extract document data")
    validation_url_name = "requests:task_validate"
    card_template = "offerings/functions/extract_document_data.html"
    validation_template = "requests/validate.html"

    def validation_context(self, view) -> dict:
        return view.task_files()

    def validation_post(self, view):
        return view.files_post(view.request)

    description = _(
        "Reads each document whose type is machine readable (its text, or OCR for "
        "scans) and the fields its document type expects; then the step waits for its "
        "group to validate every field on «Validate» and complete it. A document that "
        "could not be read goes to the error branch."
    )

    def run(self, task) -> FunctionResult:
        """Extract the data of every machine-readable document of the request.

        Args:
            task: The running ``OfferingTask``; its execution's subject must be a
                ``Request``.

        Returns:
            A :class:`FunctionResult`. ``ok`` only if every document was read;
            ``blocked`` when the service is not configured or unavailable. Its details
            list each document's summary.
        """
        from apps.documents.extractor import ExtractorClient, ExtractorUnavailable
        from apps.requests.models import Request
        from apps.requests.reading import expected_types

        request = task.execution.subject
        if not isinstance(request, Request):
            return FunctionResult(False, N_("This function only runs on requests."))
        client = ExtractorClient()
        if not client.configured:
            return FunctionResult(
                False, N_("The extraction service is not configured."), blocked=True
            )
        types = expected_types(request)
        documents = []
        for attachment in request.attachments.select_related("current_version").order_by("pk"):
            doc_type = types.get(attachment.pk)
            if doc_type is None or not doc_type.machine_readable or not doc_type.fields.exists():
                continue
            try:
                documents.append(extract_attachment(attachment, doc_type, task))
            except ExtractorUnavailable as exc:
                return FunctionResult(
                    False,
                    N_("The extraction service is unavailable: %(error)s"),
                    {"params": {"error": str(exc)[:300]}, "documents": documents},
                    blocked=True,
                )
        if not documents:
            return FunctionResult(
                False, N_("No document of a machine-readable type to read."), {"documents": []}
            )
        read = sum(1 for d in documents if d["state"] == READ)
        fields = sum(len(d["fields"]) for d in documents)
        return FunctionResult(
            ok=read == len(documents),
            awaits_person=True,  # the step's group validates, then completes it
            summary=N_("%(read)d of %(total)d documents received."),
            details={
                "params": {"read": read, "total": len(documents), "fields": fields},
                "documents": documents,
            },
        )

    def ready_to_complete(self, task) -> list[str]:
        """Every file this task read must be validated (its current version)."""
        from apps.requests.models import FileStage, RequestAttachment

        attachments = (
            RequestAttachment.objects.filter(versions__readings__task=task)
            .distinct()
            .select_related("current_version")
        )
        pending = [
            a
            for a in attachments
            if a.current_version is None or a.current_version.stage != FileStage.VALIDATED
        ]
        if pending:
            return [N_("Some files still have values to validate.")]
        return []

    def progress(self, task):
        """«Validar 2/4» → «Validado 4/4»: the files this task read, how many validated."""
        from apps.requests.models import FileStage, RequestAttachment

        files = (
            RequestAttachment.objects.filter(versions__readings__task=task)
            .distinct()
            .select_related("current_version")
        )
        stages = [a.current_version.stage if a.current_version else "" for a in files]
        if not stages:
            return None
        return {
            "action": "validate",
            "total": len(stages),
            "done": sum(1 for s in stages if s == FileStage.VALIDATED),
        }
