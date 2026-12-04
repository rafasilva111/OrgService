"""The document schema: what to look for.

The reader knows the Cartão de Cidadão's labels, but only reads the fields asked for. NotService builds the schema
from its document type (``DocumentType.extraction_schema()``, the page
``notary/document-types/<pk>/``).

Each field's ``validator`` places it in a validation group:

- **A** — proven by a checksum (``nif``, ``pt_cc_number``).
- **B** — a date proven only by an MRZ read with valid check digits (``mrz_date``).
- **C** — no validator: always confirmed by a person.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class Validator(StrEnum):
    NONE = ""
    NIF = "nif"
    PT_CC_NUMBER = "pt_cc_number"
    MRZ_DATE = "mrz_date"


class Group(StrEnum):
    A = "A"  # checksum
    B = "B"  # date proven by MRZ
    C = "C"  # human confirmation


GROUP_OF = {
    Validator.NIF: Group.A,
    Validator.PT_CC_NUMBER: Group.A,
    Validator.MRZ_DATE: Group.B,
    Validator.NONE: Group.C,
}


class Position(StrEnum):
    """Where a field's value is printed, relative to its label."""

    AFTER = "after"            # after the label on its line, else under it (its column)
    BELOW = "below"            # the whole line under the label
    AFTER_TEXT = "after_text"  # no label: the line printed after a text («CERTIDÃO DE ÓBITO»)


class ValueFormat(StrEnum):
    TEXT = "text"
    DATE = "date"              # 14/08/2024, 2024-08-14
    DATE_PARTS = "date_parts"  # day, month and year in separate cells after the label
    NUMBER = "number"
    NIF = "nif"                # 9 digits
    TIME = "time"              # 06:45, 6h45


class FieldLayout(BaseModel):
    """How a field is printed, set by the caller's catalogue (a reading template
    configured without code). A document type's rules module, when there is one,
    wins over it."""

    labels: list[str] = Field(default_factory=list, max_length=20)
    position: Position = Position.AFTER
    anchor: str = Field(default="", max_length=128)
    format: ValueFormat = ValueFormat.TEXT
    # Which printed occurrence of the label holds the value (0: the first): a
    # label also printed in a heading («FILIAÇÃO E RESIDÊNCIA»).
    occurrence: int = Field(default=0, ge=0, le=9)
    # The value goes on over the following lines until one starts with a label.
    multiline: bool = False


class FieldSpec(BaseModel):
    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=255)
    verifiable: bool = False
    validator: Validator = Validator.NONE
    layout: FieldLayout | None = None

    @property
    def group(self) -> Group:
        return GROUP_OF[self.validator]


class DocumentSchema(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=255)
    version: str = Field(default="", max_length=64)
    fields: list[FieldSpec] = Field(default_factory=list, max_length=100)

    @field_validator("fields")
    @classmethod
    def _unique_codes(cls, fields: list[FieldSpec]) -> list[FieldSpec]:
        codes = [f.code for f in fields]
        if len(codes) != len(set(codes)):
            raise ValueError("field codes must be unique")
        return fields

    def fingerprint(self) -> str:
        """Hash of the fields (used when the caller sent no ``version``)."""
        payload = json.dumps([f.model_dump(mode="json") for f in self.fields], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    @property
    def effective_version(self) -> str:
        return self.version or self.fingerprint()

    def field(self, code: str) -> FieldSpec | None:
        return next((f for f in self.fields if f.code == code), None)


def ocr_only(code: str = "unknown") -> DocumentSchema:
    """A schema with no fields: only OCR runs (used to check the document type)."""
    return DocumentSchema(code=code)
