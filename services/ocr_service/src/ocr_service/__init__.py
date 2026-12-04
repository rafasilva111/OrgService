"""ocr_service: reads a document's fields from RapidOCR text, no AI.

For the Cartão de Cidadão, each field the schema asks for is matched to the
card's printed label and read below it, then checked against the MRZ and the
deterministic validators (NIF checksum, CC check digits, MRZ check digits).
Every field gets a value, a status, a decision and a confidence score.

A library: NotService calls :func:`extract` directly (no HTTP service).
"""

__version__ = "0.1.0"

from ocr_service.contracts import ExtractionReport  # noqa: E402
from ocr_service.pipeline import ExtractionPipeline, extract  # noqa: E402
from ocr_service.preprocess import UnsupportedDocument  # noqa: E402
from ocr_service.schemas import DocumentSchema  # noqa: E402

__all__ = [
    "DocumentSchema",
    "ExtractionPipeline",
    "ExtractionReport",
    "UnsupportedDocument",
    "__version__",
    "extract",
]
