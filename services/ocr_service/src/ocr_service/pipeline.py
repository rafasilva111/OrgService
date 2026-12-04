"""preprocess → RapidOCR → field reader (printed labels + MRZ) → decision. No AI.

Field values are never logged.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager

from ocr_service import __version__
from ocr_service.contracts import ExtractionReport, StageName, StageTiming
from ocr_service.decision import DecisionEngine
from ocr_service.ocr import OCRExtractor
from ocr_service.preprocess import DocumentProcessor
from ocr_service.reader import READER_VERSION, OCRFieldReader
from ocr_service.schemas import DocumentSchema
from ocr_service.validators import parse_mrz

logger = logging.getLogger(__name__)


class ExtractionPipeline:
    def __init__(
        self, *, processor: DocumentProcessor | None = None, ocr: OCRExtractor | None = None
    ):
        self.processor = processor or DocumentProcessor()
        self.ocr = ocr or OCRExtractor()

    def run(self, data: bytes, filename: str, schema: DocumentSchema) -> ExtractionReport:
        timings: list[StageTiming] = []

        @contextmanager
        def stage(name: StageName):
            started = time.perf_counter()
            try:
                yield
            finally:
                timings.append(
                    StageTiming(stage=name, seconds=round(time.perf_counter() - started, 3))
                )

        with stage(StageName.PREPROCESS):
            document = self.processor.prepare(data, filename)
        with stage(StageName.OCR):
            ocr = self.ocr.extract(document.images)
        report = ExtractionReport(
            service_version=__version__,
            document_type=schema.code,
            schema_version=schema.effective_version,
            prompt_version=READER_VERSION,
            file_format=document.format,
            pages=document.pages,
            warnings=document.warnings,
            ocr=ocr,
            ocr_text=ocr.text,
            mrz=parse_mrz(ocr.text),
        )
        report.timings = timings  # the same list: later stages append to it
        if not schema.fields:
            return report  # OCR only
        with stage(StageName.FIELD_READER):
            report.ocr_extraction, report.mrz_extraction, report.fields = OCRFieldReader().read(
                schema, ocr, report.mrz
            )
        with stage(StageName.DECISION):
            report.decision = DecisionEngine().decide(schema, report.fields, report.mrz)
        logger.info(
            "document %s: %s (%d fields, %d accepted)",
            schema.code,
            report.decision.value,
            len(report.fields),
            sum(1 for f in report.fields if not f.requires_human_confirmation),
        )
        return report


def extract(data: bytes, filename: str, schema: dict | DocumentSchema) -> dict:
    """Read one file: the report as a JSON-ready dict.

    Args:
        data: The file (PDF or image).
        filename: Its name (only the extension is used, as a hint).
        schema: What to look for (``DocumentType.extraction_schema()``); an empty
            ``fields`` list runs OCR only.

    Raises:
        pydantic.ValidationError: The schema is invalid.
        ocr_service.UnsupportedDocument: Not a PDF or an image, too large, corrupt.
    """
    if not isinstance(schema, DocumentSchema):
        schema = DocumentSchema.model_validate(schema)
    return ExtractionPipeline().run(data, filename, schema).model_dump(mode="json")
