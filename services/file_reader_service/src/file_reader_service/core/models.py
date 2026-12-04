"""The standardised output of every reader."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Page:
    """A page (PDF), slide (PPTX) or sheet-like unit of text."""

    number: int
    text: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class Table:
    """Rows of cell values. ``header`` is the first row when it is known to be one."""

    rows: list[list[Any]] = field(default_factory=list)
    name: str = ""
    header: list[Any] | None = None
    page: int | None = None
    truncated: bool = False


@dataclass
class ImageInfo:
    width: int
    height: int
    mode: str = ""
    format: str = ""
    frames: int = 1
    page: int | None = None
    metadata: dict = field(default_factory=dict)


@dataclass
class OcrText:
    """Text extracted by OCR. ``confidence`` is the mean word confidence, 0–100."""

    text: str
    confidence: float | None = None
    language: str = ""
    page: int | None = None


@dataclass
class Attachment:
    """A file inside another one (email attachment, archive member).

    ``data`` holds the bytes when they were small enough to keep; ``result`` is
    the member read recursively (``FileReader.read(..., recurse=True)``).
    """

    name: str
    size: int
    mime_type: str = ""
    compressed_size: int | None = None
    data: bytes | None = None
    result: FileResult | None = None
    error: str = ""


@dataclass
class FileResult:
    filename: str
    extension: str
    mime_type: str
    format: str = ""
    content: str = ""
    metadata: dict = field(default_factory=dict)
    pages: list[Page] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    images: list[ImageInfo] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    ocr: list[OcrText] = field(default_factory=list)
    # Parsed value for structured formats (JSON, YAML, XML as text tree…).
    data: Any = None
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """All readable text: ``content`` plus OCR text not already in it."""
        extra = [o.text for o in self.ocr if o.text and o.text not in self.content]
        return "\n\n".join(t for t in [self.content, *extra] if t)

    def to_dict(self, *, include_bytes: bool = False) -> dict:
        out = asdict(self)
        if not include_bytes:
            _strip_bytes(out)
        return out


def _strip_bytes(value):
    if isinstance(value, dict):
        for key, item in list(value.items()):
            if isinstance(item, bytes):
                value[key] = f"<{len(item)} bytes>"
            else:
                _strip_bytes(item)
    elif isinstance(value, list):
        for item in value:
            _strip_bytes(item)
