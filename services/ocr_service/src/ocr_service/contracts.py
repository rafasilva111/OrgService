"""Pydantic models of the report NotService stores (``DocumentExtraction.report``)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from ocr_service.schemas import Group


class ExtractionSource(StrEnum):
    OCR = "ocr"  # the printed text (visual inspection zone)
    MRZ = "mrz"  # the machine-readable zone


class FieldStatus(StrEnum):
    AGREEMENT = "agreement"    # both readings give the same value
    CONFLICT = "conflict"      # different values
    MISSING = "missing"        # neither found it
    PARTIAL = "partial"        # only one found it
    AMBIGUOUS = "ambiguous"    # same value but a reading flagged it


class Decision(StrEnum):
    AUTO_ACCEPTED = "auto_accepted"
    REVIEW_REQUIRED = "review_required"


class StageName(StrEnum):
    PREPROCESS = "preprocess"
    OCR = "ocr"
    FIELD_READER = "field_reader"
    DECISION = "decision"


class DocumentPage(BaseModel):
    page: int  # 1-based
    width: int
    height: int


class OCRObservation(BaseModel):
    id: str
    page: int
    text: str
    confidence: float = Field(ge=0, le=1)
    bbox: list[list[float]]  # 4 corner points [[x, y], …]


class OCRResult(BaseModel):
    engine: str = "rapidocr"
    observations: list[OCRObservation] = Field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(o.text for o in self.observations)


class FieldEvidence(BaseModel):
    observation_ids: list[str] = Field(default_factory=list)
    page: int | None = None
    region: str = ""


class ExtractedField(BaseModel):
    name: str
    value: str | None
    source: ExtractionSource
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence: FieldEvidence = Field(default_factory=FieldEvidence)
    warnings: list[str] = Field(default_factory=list)


class ExtractionResult(BaseModel):
    source: ExtractionSource
    fields: list[ExtractedField] = Field(default_factory=list)
    error: str = ""

    def get(self, name: str) -> ExtractedField | None:
        return next((f for f in self.fields if f.name == name), None)


class ReconciledField(BaseModel):
    name: str
    label: str = ""
    group: Group
    value: str | None
    status: FieldStatus
    candidates: list[str] = Field(default_factory=list)
    reconciler_status: FieldStatus | None = None
    reconciler_note: str = ""
    validation_errors: list[str] = Field(default_factory=list)
    verified_by: str = ""  # e.g. "NIF checksum", "MRZ (TD1) birth date check digit"
    confidence: float | None = Field(default=None, ge=0, le=1)  # recorded, never used to decide
    requires_human_confirmation: bool = True
    decision: Decision = Decision.REVIEW_REQUIRED
    reasons: list[str] = Field(default_factory=list)


class MRZResult(BaseModel):
    kind: str  # "TD1" / "TD3"
    lines: list[str]
    document_number: str | None = None
    document_number_valid: bool = False
    birth_date: str | None = None  # ISO
    birth_date_valid: bool = False
    expiry_date: str | None = None  # ISO
    expiry_date_valid: bool = False
    composite_valid: bool = False
    sex: str | None = None
    nationality: str | None = None
    surname: str | None = None
    given_names: str | None = None
    name_line: str | None = None


class StageTiming(BaseModel):
    stage: StageName
    seconds: float
    error: str = ""


class ExtractionReport(BaseModel):
    service_version: str
    document_type: str
    schema_version: str
    model: str = "ocr-rules"
    prompt_version: str = ""  # the reader's rules version
    file_format: str
    pages: list[DocumentPage] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    ocr: OCRResult
    ocr_text: str = ""
    mrz: MRZResult | None = None
    ocr_extraction: ExtractionResult | None = None
    mrz_extraction: ExtractionResult | None = None
    reconciliation_notes: list[str] = Field(default_factory=list)
    fields: list[ReconciledField] = Field(default_factory=list)
    decision: Decision = Decision.REVIEW_REQUIRED
    timings: list[StageTiming] = Field(default_factory=list)
