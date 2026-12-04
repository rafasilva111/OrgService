"""The reader contract and the helpers every reader shares."""

from __future__ import annotations

import importlib
import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

from file_reader_service.core.detector import Detection
from file_reader_service.core.exceptions import MissingDependency
from file_reader_service.core.models import FileResult
from file_reader_service.utils import mime
from file_reader_service.utils.validation import DEFAULT_LIMITS, Limits


@dataclass(frozen=True)
class ReadContext:
    """Options for one read, passed down to readers (and nested reads)."""

    limits: Limits = DEFAULT_LIMITS
    ocr: bool = False
    recurse: bool = False
    strict: bool = False
    depth: int = 0
    detection: Detection | None = field(default=None, compare=False)

    def nested(self) -> ReadContext:
        return replace(self, depth=self.depth + 1, detection=None)


class BaseReader(ABC):
    """Subclass, declare ``formats`` (keys of ``utils.mime.FORMATS`` or new
    ones) and implement :meth:`read`. Register with ``@register_reader``."""

    formats: ClassVar[tuple[str, ...]] = ()
    #: Extra extensions this reader accepts besides its formats' defaults.
    extensions: ClassVar[tuple[str, ...]] = ()

    @abstractmethod
    def read(self, path: Path, context: ReadContext) -> FileResult:
        """Read ``path`` (already detected as one of ``formats``)."""

    def supports(self, extension: str) -> bool:
        ext = extension.lower().lstrip(".")
        if ext in self.extensions:
            return True
        return any(ext in mime.FORMATS.get(fmt, ("", ()))[1] for fmt in self.formats)

    # -- helpers -------------------------------------------------------------

    def new_result(self, path: Path, context: ReadContext) -> FileResult:
        detection = context.detection
        fmt = detection.format if detection else (self.formats[0] if self.formats else "")
        return FileResult(
            filename=path.name,
            extension=path.suffix.lower().lstrip("."),
            mime_type=detection.mime_type if detection else mime.mime_for(fmt),
            format=fmt,
            warnings=list(detection.warnings) if detection else [],
        )

    @staticmethod
    def require(module: str, *, package: str, extra: str):
        """Import an optional library or raise :class:`MissingDependency`."""
        try:
            return importlib.import_module(module)
        except ImportError as exc:
            raise MissingDependency(
                f"Reading this format needs the Python package {package!r}",
                dependency=package,
                hint=f"pip install 'file-reader-service[{extra}]'",
            ) from exc

    @staticmethod
    def require_program(*names: str, hint: str) -> str:
        """Path of the first program found on PATH, or :class:`MissingDependency`."""
        for name in names:
            found = shutil.which(name)
            if found:
                return found
        raise MissingDependency(
            f"Reading this format needs the program {names[0]!r}", dependency=names[0], hint=hint
        )
