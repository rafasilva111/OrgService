"""Document types: what a file uploaded with a request is, and what to read from it.

A request-form question of type Attachment can name a ``DocumentType``
(``OfferingFormField.document_type``). When a file is uploaded for it, the
reading (``apps.requests.reading``) checks the text looks like that type
(``keywords``) and, if the type is machine readable and has fields, the
extraction service (``ocr_service``) reads them; a person then validates each
value. «Preencher documento» uses the validated values.
"""

import hashlib
import json

from django.db import models
from django.utils.translation import gettext_lazy as _


class DocumentType(models.Model):
    """A kind of supporting document (death certificate, transfer permit…)."""

    code = models.SlugField(_("code"), max_length=64, unique=True)
    label = models.CharField(_("label"), max_length=255)
    description = models.CharField(_("description"), max_length=255, blank=True, default="")
    machine_readable = models.BooleanField(
        _("machine readable"),
        default=False,
        help_text=_("Its fields can be read from the file (text or OCR)."),
    )
    # Phrases that identify the type in a file's text (any one is enough;
    # accents and case are ignored). Empty: the content is not checked.
    keywords = models.JSONField(_("recognition phrases"), default=list, blank=True)

    class Meta:
        verbose_name = _("document type")
        verbose_name_plural = _("document types")
        ordering = ("label",)

    def __str__(self):
        return self.label

    def extraction_schema(self) -> dict:
        """What the extraction service looks for in a file of this type. The
        version is a hash of the fields, so later changes are traceable."""
        fields = [
            {
                "code": f.code,
                "label": f.label,
                "description": f.description,
                "verifiable": f.validator != FieldValidator.NONE,
                "validator": f.validator,
                "layout": f.layout(),
            }
            for f in self.fields.order_by("order", "pk")
        ]
        version = hashlib.sha256(
            json.dumps(
                {"code": self.code, "fields": fields}, sort_keys=True, ensure_ascii=False
            ).encode()
        ).hexdigest()[:16]
        return {"code": self.code, "label": self.label, "version": version, "fields": fields}

    @property
    def has_coded_rules(self) -> bool:
        """Whether the extraction service has a rules module of its own for this
        type (it then wins over the reading template configured here)."""
        from ocr_service.rules import CC_DOCUMENT_TYPES, rules_for

        return self.code in CC_DOCUMENT_TYPES or rules_for(self.code) is not None

    def snapshot(self) -> "SchemaSnapshot":
        """The frozen copy of this type's current schema (created the first time).
        Readings point at it, so what was asked of a file stays known."""
        schema = self.extraction_schema()
        snapshot, _created = SchemaSnapshot.objects.get_or_create(
            version=schema["version"], defaults={"document_type": self, "schema": schema}
        )
        return snapshot


class ValuePosition(models.TextChoices):
    """Where a field's value is printed (the reading template)."""

    AFTER = "after", _("After the label (or under it)")
    BELOW = "below", _("On the line below the label")
    AFTER_TEXT = "after_text", _("On the line after a text (no label)")


class ValueFormat(models.TextChoices):
    TEXT = "text", _("Text")
    DATE = "date", _("Date")
    DATE_PARTS = "date_parts", _("Date in day / month / year cells")
    NUMBER = "number", _("Number")
    NIF = "nif", _("NIF (9 digits)")
    TIME = "time", _("Time (06:45)")


class FieldValidator(models.TextChoices):
    NONE = "", _("None (confirmed by a person)")
    NIF = "nif", _("NIF / NIPC checksum")
    PT_CC_NUMBER = "pt_cc_number", _("Cartão de Cidadão number check digits")
    MRZ_DATE = "mrz_date", _("Date proven by the MRZ")


class DocumentField(models.Model):
    """A field to read from a document type («Nome do falecido»)."""

    document_type = models.ForeignKey(DocumentType, on_delete=models.CASCADE, related_name="fields")
    code = models.SlugField(_("code"), max_length=64)
    label = models.CharField(
        _("label"), max_length=128, help_text=_("As printed on the document, before its value.")
    )
    description = models.CharField(_("description"), max_length=255, blank=True, default="")
    validator = models.CharField(
        _("validator"),
        max_length=32,
        choices=FieldValidator.choices,
        blank=True,
        default=FieldValidator.NONE,
    )
    order = models.PositiveSmallIntegerField(_("order"), default=0)
    # The reading template: how the value is printed on the document. Without
    # printed labels, the field's own label is looked for.
    labels = models.JSONField(
        _("printed labels"),
        default=list,
        blank=True,
        help_text=_(
            "Every way the label is printed, e.g. «Local do óbito», «Local de falecimento»."
        ),
    )
    position = models.CharField(
        _("value position"),
        max_length=16,
        choices=ValuePosition.choices,
        default=ValuePosition.AFTER,
    )
    anchor = models.CharField(
        _("text before the value"),
        max_length=128,
        blank=True,
        default="",
        help_text=_("For values with no label: the text printed on the line before them."),
    )
    value_format = models.CharField(
        _("format"), max_length=16, choices=ValueFormat.choices, default=ValueFormat.TEXT
    )
    occurrence = models.PositiveSmallIntegerField(
        _("occurrence of the label"),
        default=1,
        help_text=_(
            "Which printed occurrence holds the value: 2 when the label is also "
            "printed in a heading before it."
        ),
    )
    multiline = models.BooleanField(
        _("continues on the next lines"),
        default=False,
        help_text=_("The value goes on over the following lines (an address, notes)."),
    )

    class Meta:
        verbose_name = _("document field")
        verbose_name_plural = _("document fields")
        ordering = ("document_type", "order")
        constraints = [
            models.UniqueConstraint(
                fields=["document_type", "code"], name="u_document_field_type_code"
            ),
        ]

    def __str__(self):
        return f"{self.document_type.code}.{self.code}"

    def layout(self) -> dict:
        """The reading template sent to the extraction service."""
        return {
            "labels": [str(lbl).strip() for lbl in self.labels or [] if str(lbl).strip()],
            "position": self.position,
            "anchor": self.anchor,
            "format": self.value_format,
            "occurrence": max(self.occurrence - 1, 0),
            "multiline": self.multiline,
        }


class SchemaSnapshot(models.Model):
    """A document type's extraction schema as it was when a file was read.
    Never edited or deleted while a reading points at it."""

    document_type = models.ForeignKey(
        DocumentType, on_delete=models.PROTECT, related_name="schema_snapshots"
    )
    version = models.CharField(_("version"), max_length=64, unique=True)
    schema = models.JSONField(_("schema"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("schema snapshot")
        verbose_name_plural = _("schema snapshots")
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.document_type} · {self.version}"
