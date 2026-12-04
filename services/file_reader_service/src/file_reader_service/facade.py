"""The public entry point: ``FileReader.read(path)``."""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from pathlib import Path, PurePath

from file_reader_service.core.base import ReadContext
from file_reader_service.core.detector import FileDetector
from file_reader_service.core.factory import ReaderFactory
from file_reader_service.core.models import FileResult
from file_reader_service.core.registry import registry
from file_reader_service.utils.validation import DEFAULT_LIMITS, Limits, check_file


class FileReader:
    """Read any supported file into a :class:`FileResult`.

    >>> result = FileReader.read("document.pdf")
    >>> result.content, result.pages, result.tables, result.metadata
    """

    @classmethod
    def read(
        cls,
        path: str | os.PathLike,
        *,
        ocr: bool = False,
        recurse: bool = False,
        strict: bool = False,
        limits: Limits | None = None,
        context: ReadContext | None = None,
    ) -> FileResult:
        """Read ``path``.

        ``ocr``: run OCR on images and on PDF pages without a text layer.
        ``recurse``: also read archive members / email attachments.
        ``strict``: raise ``DetectionMismatch`` when extension and content disagree.
        """
        context = context or ReadContext(
            limits=limits or DEFAULT_LIMITS,
            ocr=ocr,
            recurse=recurse,
            strict=strict,
        )
        path = Path(path)
        check_file(path, context.limits)
        detection = FileDetector(strict=context.strict).detect(path)
        reader = ReaderFactory(registry).create(detection.format)
        return reader.read(path, replace(context, detection=detection))

    @classmethod
    def read_bytes(cls, data: bytes, filename: str, **options) -> FileResult:
        """Read in-memory content (an upload, an archive member…).

        ``filename`` only gives the extension and the result's name; it is never
        used as a path."""
        name = PurePath(filename).name or "file"
        with tempfile.TemporaryDirectory(prefix="file_reader_service_") as folder:
            target = Path(folder) / name
            target.write_bytes(data)
            return cls.read(target, **options)

    @classmethod
    def inspect_bytes(cls, data: bytes, filename: str, **options):
        """Read in-memory content and check it (opens, real format, not blank).

        See :func:`file_reader_service.inspection.inspect_bytes`."""
        from file_reader_service.inspection import inspect_bytes

        return inspect_bytes(data, filename, **options)

    @staticmethod
    def supported_formats() -> list[str]:
        return registry.formats()
