"""file_reader_service: read many file formats through one interface.

    from file_reader_service import FileReader
    result = FileReader.read("document.pdf")
    result.content, result.pages, result.tables, result.metadata
"""

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.detector import Detection, FileDetector
from file_reader_service.core.exceptions import (
    CorruptedFile,
    DetectionMismatch,
    EncryptedFile,
    FileNotReadable,
    FileReaderError,
    FileTooLarge,
    MissingDependency,
    SecurityError,
    UnsupportedFormat,
)
from file_reader_service.core.factory import ReaderFactory
from file_reader_service.core.models import Attachment, FileResult, ImageInfo, OcrText, Page, Table
from file_reader_service.core.registry import ReaderRegistry, register_reader, registry
from file_reader_service.facade import FileReader
from file_reader_service.inspection import Check, Inspection, inspect_bytes
from file_reader_service.utils.validation import Limits

__version__ = "0.1.0"

__all__ = [
    "Attachment",
    "BaseReader",
    "Check",
    "CorruptedFile",
    "Detection",
    "DetectionMismatch",
    "EncryptedFile",
    "FileDetector",
    "FileNotReadable",
    "FileReader",
    "FileReaderError",
    "FileResult",
    "FileTooLarge",
    "ImageInfo",
    "Inspection",
    "Limits",
    "MissingDependency",
    "OcrText",
    "Page",
    "ReadContext",
    "ReaderFactory",
    "ReaderRegistry",
    "SecurityError",
    "Table",
    "UnsupportedFormat",
    "__version__",
    "inspect_bytes",
    "register_reader",
    "registry",
]
