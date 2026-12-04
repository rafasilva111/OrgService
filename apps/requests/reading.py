"""Reading and validating a request's files.

Every upload becomes a :class:`~apps.requests.models.FileVersion` (``to_read``)
and is read in the background (:func:`read_version`):

1. ``file_reader_service`` checks it generically: opens, real format accepted and
   matching its name, not blank, has text (:meth:`FileReader.inspect_bytes`);
2. scans are OCR'd and, when its document type has fields, the extraction
   service (``ocr_service``) reads them with that type's schema;
3. ``apps.documents.recognition`` checks the text looks like the expected type
   (its ``DocumentType.keywords``).

The reading's verdict moves the version to ``warning`` (a check failed or could
not be confirmed) or ``to_validate``; a person then validates each value on the
«Validar» page (:func:`validate_field`) and, once all are, it is ``validated``.
Versions, readings and validations are never edited or deleted, so all of it
can be traced back.
"""

from __future__ import annotations

import hashlib
import logging

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_noop as N_

from apps.requests.models import (
    FieldValidation,
    FileReading,
    FileStage,
    FileVersion,
    ReadingState,
    RequestAttachment,
)

logger = logging.getLogger(__name__)

#: Real formats accepted for documents (scans and PDFs).
ACCEPTED_FORMATS = frozenset({"pdf", "png", "jpeg", "tiff", "bmp", "webp", "gif"})
#: Text kept per reading.
MAX_TEXT_KEPT = 20_000
#: OCR lines kept per reading (in its report).
MAX_LINES_KEPT = 500
#: ``FieldValidation.field_code`` for a document validated as a whole (no fields).
WHOLE_DOCUMENT = ""


# --- versions ------------------------------------------------------------------


def _sha256(field_file) -> str:
    digest = hashlib.sha256()
    with field_file.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def add_version(attachment: RequestAttachment, *, person=None, read: bool = True) -> FileVersion:
    """Record the attachment's current file as its newest version and read it.

    Call it right after saving a new file on ``attachment.file``. The version
    shares that stored file (nothing is copied); older versions keep theirs.

    Args:
        attachment: The ``RequestAttachment`` whose ``file`` was just saved.
        person: Who uploaded it (a ``people.Person``).
        read: Queue the reading once the transaction commits.

    Returns:
        The new :class:`FileVersion` (``to_read``).
    """
    last = attachment.versions.order_by("-number").values_list("number", flat=True).first()
    version = FileVersion.objects.create(
        attachment=attachment,
        number=(last or 0) + 1,
        file=attachment.file.name,
        original_name=attachment.original_name,
        size=attachment.size,
        content_type=attachment.content_type,
        sha256=attachment.sha256 or _sha256(attachment.file),
        uploaded_by=person,
    )
    RequestAttachment.objects.filter(pk=attachment.pk).update(current_version=version)
    attachment.current_version = version
    if read:
        transaction.on_commit(lambda: queue_reading(version.pk))
    return version


def queue_reading(version_id: int) -> None:
    """Send a version to the Celery worker to be read.

    If the broker is down the version stays ``to_read``; «Ler novamente» on the
    «Validar» page sends it again.
    """
    from kombu.exceptions import OperationalError

    from apps.requests.tasks import read_file_version

    try:
        read_file_version.delay(version_id)
    except OperationalError as exc:
        logger.error("Could not queue the reading of file version %s: %s", version_id, exc)


# --- reading ---------------------------------------------------------------------


def expected_type(attachment):
    """The document type a file should be: the type of the request-form
    question it answered.

    Returns:
        A ``DocumentType`` or ``None``.
    """
    from apps.offerings.models import OfferingFormField

    offering_id = attachment.request.offering_id
    if not offering_id:
        return None
    field = (
        OfferingFormField.objects.filter(
            offering_id=offering_id, key=attachment.field_key, document_type__isnull=False
        )
        .select_related("document_type")
        .first()
    )
    return field.document_type if field else None


def expected_types(request) -> dict:
    """``{attachment pk: DocumentType or None}`` for every file of a request."""
    return {att.pk: expected_type(att) for att in request.attachments.select_related("request")}


def _readings(report: dict, key: str) -> dict:
    extraction = (report or {}).get(key) or {}
    return {f.get("name"): f for f in extraction.get("fields", [])}


def field_rows(report: dict) -> list[dict]:
    """Summarise an extraction report's fields: one row per field with its value,
    confidence, candidates, decision, reasons and each reading's value."""
    ocr, vision = _readings(report, "ocr_extraction"), _readings(report, "vision_extraction")
    mrz = _readings(report, "mrz_extraction")  # OCR-only mode: the MRZ is the second reading
    return [
        {
            "ocr_value": (ocr.get(f.get("name")) or {}).get("value"),
            "vision_value": (vision.get(f.get("name")) or {}).get("value"),
            "mrz_value": (mrz.get(f.get("name")) or {}).get("value"),
            "confidence": f.get("confidence"),
            "reconciler_note": f.get("reconciler_note", ""),
            "code": f.get("name", ""),
            "label": f.get("label") or f.get("name", ""),
            "value": f.get("value"),
            "candidates": f.get("candidates", []),
            "status": f.get("status", ""),
            "decision": f.get("decision", "review_required"),
            "verified_by": f.get("verified_by", ""),
            "reasons": f.get("reasons", []),
        }
        for f in (report or {}).get("fields", [])
    ]


def fields_confidence(fields: list[dict]) -> float | None:
    """Mean confidence (0-100) of every field; a field read empty counts as 0.

    Returns:
        The mean, or ``None`` when there are no fields.
    """
    if not fields:
        return None
    scores = [
        float(f.get("confidence") or 0) if f.get("value") not in (None, "") else 0.0 for f in fields
    ]
    return round(100 * sum(scores) / len(scores), 1)


def _trim_report(extracted: dict) -> dict:
    """The service's answer, with its OCR observations capped."""
    report = dict(extracted)
    ocr = dict(report.get("ocr") or {})
    if ocr.get("observations"):
        ocr["observations"] = ocr["observations"][:MAX_LINES_KEPT]
        report["ocr"] = ocr
    return report


def ocr_lines(report: dict | None) -> list[dict]:
    """The OCR lines of a reading's report: text, page and 0-100 confidence."""
    return [
        {
            "text": o.get("text", ""),
            "page": o.get("page"),
            "confidence": round(100 * float(o.get("confidence") or 0), 1),
        }
        for o in ((report or {}).get("ocr") or {}).get("observations", [])
    ]


def read_version(
    version: FileVersion, *, task=None, block_when_unavailable: bool = False
) -> FileReading:
    """Read one file version, record the reading and move the version's stage.

    Args:
        version: The :class:`FileVersion` to read.
        task: The ``OfferingTask`` that asked for it, if a step did.
        block_when_unavailable: Raise ``ExtractorUnavailable`` instead of falling
            back to OCR only (a step that needs the fields blocks instead).

    Returns:
        The new :class:`FileReading`.
    """
    from apps.documents.extractor import ExtractorClient, ExtractorError, ExtractorUnavailable
    from apps.documents.recognition import can_recognise, looks_like
    from file_reader_service import FileReader
    from file_reader_service.inspection import OK, PROBLEM, UNVERIFIED

    doc_type = expected_type(version.attachment)
    reading = FileReading(version=version, document_type=doc_type, task=task)
    try:
        with version.file.open("rb") as handle:
            data = handle.read()
    except (OSError, ValueError):
        reading.state = ReadingState.PROBLEM
        reading.checks = [
            {
                "code": "readable",
                "state": PROBLEM,
                "params": {},
                "message": N_("The file is missing from storage."),
            }
        ]
        reading.save()
        refresh_stage(version)
        return reading

    inspection = FileReader.inspect_bytes(
        data, version.original_name, accepted_formats=ACCEPTED_FORMATS
    )
    client = ExtractorClient()
    ocr_available = client.configured
    wants_fields = bool(
        doc_type is not None
        and doc_type.machine_readable
        and doc_type.fields.exists()
        and inspection.readable
        and inspection.accepted
        and not inspection.blank
    )
    if ocr_available and (inspection.needs_ocr or wants_fields):
        extracted = None
        try:
            if wants_fields:
                try:
                    extracted = client.extract(data, version.original_name, doc_type)
                except ExtractorUnavailable as exc:
                    if block_when_unavailable:
                        raise
                    # e.g. the model is not pulled: the fields wait, the text does not.
                    reading.error = str(exc)[:300]
                    extracted = client.ocr(data, version.original_name)
            else:
                extracted = client.ocr(data, version.original_name)
        except ExtractorUnavailable:
            if block_when_unavailable:
                raise
            extracted = None
            reading.error = reading.error or N_("The extraction service is unavailable.")
        except ExtractorError as exc:
            reading.error = str(exc)[:300]
            if wants_fields:
                reading.extraction_status = "failed"
        if extracted is not None:
            reading.report = _trim_report(extracted)
            if wants_fields and extracted.get("fields"):
                reading.fields = field_rows(extracted)
                reading.schema = doc_type.snapshot()
                reading.model = (extracted.get("model") or "")[:128]
                reading.extraction_status = (
                    "auto_accepted"
                    if extracted.get("decision") == "auto_accepted"
                    else "review_required"
                )
            if inspection.needs_ocr:
                inspection.set_text(extracted.get("ocr_text") or "", ocr=True)
                # With fields, the score is how well they were read (empty = 0);
                # without, how crisp the text lines were.
                score = fields_confidence(reading.fields)
                if score is None:
                    scores = [line["confidence"] for line in ocr_lines(reading.report)]
                    score = round(sum(scores) / len(scores), 1) if scores else None
                reading.ocr_confidence = score
        elif inspection.needs_ocr:
            inspection.ocr_failed(reading.error)

    inspection.finish_text(required=can_recognise(doc_type), ocr_available=ocr_available)
    if inspection.readable and not inspection.blank and inspection.accepted:
        if doc_type is None:
            inspection.add("type", OK, N_("No document type given: content not checked."))
        elif can_recognise(doc_type):
            if not inspection.has_text:
                inspection.add(
                    "type",
                    UNVERIFIED,
                    N_("No readable text found, so the document type cannot be confirmed."),
                )
            elif found := looks_like(doc_type, inspection.text):
                inspection.add(
                    "type",
                    OK,
                    N_("Looks like %(doc)s (found “%(found)s”)."),
                    doc=doc_type.label,
                    found=found,
                )
            else:
                inspection.add(
                    "type", PROBLEM, N_("Does not look like %(doc)s."), doc=doc_type.label
                )

    reading.state = inspection.state
    reading.format = inspection.format
    reading.text = inspection.text[:MAX_TEXT_KEPT]
    reading.ocr = inspection.ocr
    reading.checks = [c.to_dict() for c in inspection.checks]
    reading.save()
    refresh_stage(version)
    return reading


# --- stage and validation --------------------------------------------------------


def refresh_stage(version: FileVersion) -> str:
    """Work out a version's stage from its newest reading and its validations.

    ``to_read`` (never read) → ``warning`` / ``to_validate`` (the reading's
    verdict) → ``validated`` once every field of the newest reading — or, when it
    has no fields, the document itself — was validated by a person.

    Returns:
        The stage now stored.
    """
    reading = version.latest_reading()
    by = at = None
    if reading is None:
        stage = FileStage.TO_READ
    else:
        stage = FileStage.TO_VALIDATE if reading.state == ReadingState.OK else FileStage.WARNING
        done = reading.current_validations()
        needed = set(reading.field_codes()) or {WHOLE_DOCUMENT}
        if needed <= set(done):
            last = max((done[c] for c in needed), key=lambda v: (v.created_at, v.pk))
            stage, by, at = FileStage.VALIDATED, last.validated_by, last.created_at
    FileVersion.objects.filter(pk=version.pk).update(
        stage=stage, validated_by=by, validated_at=at, updated_at=timezone.now()
    )
    version.stage, version.validated_by, version.validated_at = stage, by, at
    return stage


class NotValidatable(Exception):
    """The value cannot be validated (no reading yet, unknown field…)."""


@transaction.atomic
def validate_field(attachment: RequestAttachment, code: str, value: str, person) -> FieldValidation:
    """A person validates one value of a file's current version (possibly corrected).

    Args:
        attachment: The file.
        code: The field's code, or :data:`WHOLE_DOCUMENT` for a document without
            fields.
        value: The value as the person left it.
        person: Who validated it (a ``people.Person``).

    Returns:
        The new :class:`FieldValidation` (unchanged re-validations return the
        existing one, keeping who and when).

    Raises:
        NotValidatable: If the file was not read yet or the field is unknown.
    """
    return validate_fields(attachment, [(code, value)], person)[code]


@transaction.atomic
def validate_fields(attachment: RequestAttachment, values, person) -> dict:
    """A person validates several values of a file's current version at once
    («Validar todas»): all of them or none.

    Args:
        attachment: The file.
        values: ``(field code, value)`` pairs; :data:`WHOLE_DOCUMENT` with any
            value for a document without fields.
        person: Who validated them (a ``people.Person``).

    Returns:
        ``{code: FieldValidation}`` (unchanged re-validations give the existing
        one, keeping who and when).

    Raises:
        NotValidatable: If the file was not read yet, nothing was sent, or a
            field is unknown (then nothing is saved).
    """
    version = (
        FileVersion.objects.select_for_update().filter(pk=attachment.current_version_id).first()
    )
    reading = version.latest_reading() if version else None
    if reading is None:
        raise NotValidatable(N_("This file has not been read yet."))
    values = list(values)
    if not values:
        raise NotValidatable(N_("Unknown field."))
    rows = {f.get("code"): f for f in reading.fields if f.get("code")}
    for code, _value in values:
        if (rows and code not in rows) or (not rows and code != WHOLE_DOCUMENT):
            raise NotValidatable(N_("Unknown field."))
    current = reading.current_validations()
    out = {}
    for code, value in values:
        value = (value or "").strip()[:500] if rows else ""
        if code in current and current[code].value == value:
            out[code] = current[code]
            continue
        row = rows.get(code, {})
        estimated = row.get("value")
        if estimated in (None, "") and row.get("candidates"):
            estimated = row["candidates"][0]
        out[code] = current[code] = FieldValidation.objects.create(
            reading=reading,
            field_code=code,
            field_label=row.get("label", ""),
            estimated_value="" if estimated is None else str(estimated),
            value=value,
            validated_by=person,
        )
    refresh_stage(version)
    return out


def validated_values(reading: FileReading | None) -> dict:
    """The values to use from a reading: what a person validated, else what was read.

    Returns:
        ``{field code: value}`` without empty values.
    """
    if reading is None:
        return {}
    values = {f["code"]: f.get("value") for f in reading.fields if f.get("code")}
    for code, validation in reading.current_validations().items():
        if code != WHOLE_DOCUMENT:
            values[code] = validation.value
    return {k: str(v) for k, v in values.items() if v not in (None, "")}
