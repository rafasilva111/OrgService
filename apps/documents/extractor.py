"""Document extraction: ``ocr_service`` in this process.

RapidOCR reads the file, and each field of the document type's schema
(``DocumentType.extraction_schema()``) is matched to the document's printed
labels and MRZ. No AI, no other service. ``EXTRACTOR_ENABLED=0`` turns it off:
scans are then not read and the extraction step blocks.
"""

from __future__ import annotations

from django.conf import settings


class ExtractorError(Exception):
    """The document was refused (bad file, bad schema): don't retry."""


class ExtractorUnavailable(ExtractorError):
    """Extraction is turned off or OCR cannot run here: try again later."""


class ExtractorClient:
    def __init__(self, enabled: bool | None = None):
        self.enabled = getattr(settings, "EXTRACTOR_ENABLED", True) if enabled is None else enabled

    @property
    def configured(self) -> bool:
        return self.enabled

    def extract(self, data: bytes, filename: str, document_type=None) -> dict:
        """The report for one file. Without a document type (or with a type that
        has no fields) only the OCR runs."""
        schema = (
            document_type.extraction_schema()
            if document_type is not None
            else {"code": "unknown", "fields": []}
        )
        return self._extract(data, filename, schema)

    def ocr(self, data: bytes, filename: str) -> dict:
        """OCR only: no fields."""
        return self._extract(data, filename, {"code": "ocr_only", "fields": []})

    def _extract(self, data: bytes, filename: str, schema: dict) -> dict:
        if not self.enabled:
            raise ExtractorUnavailable("Document extraction is turned off (EXTRACTOR_ENABLED).")
        try:
            from pydantic import ValidationError

            import ocr_service
            from file_reader_service.core.exceptions import MissingDependency
        except ImportError as exc:  # pragma: no cover - installed with the project
            raise ExtractorUnavailable(f"ocr_service is not installed: {exc}") from exc
        try:
            return ocr_service.extract(data, filename, schema)
        except (ocr_service.UnsupportedDocument, ValidationError) as exc:
            raise ExtractorError(str(exc)) from exc
        except (MissingDependency, ImportError, OSError) as exc:
            raise ExtractorUnavailable(f"OCR is not available: {exc}") from exc
