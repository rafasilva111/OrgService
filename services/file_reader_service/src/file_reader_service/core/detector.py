"""Identify a file's real format: signature first, then extension, then a text sniff."""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from file_reader_service.core.exceptions import DetectionMismatch, UnsupportedFormat
from file_reader_service.utils import mime
from file_reader_service.utils.validation import decode_text, looks_binary

HEAD_BYTES = 8192

# Text formats that may legitimately be read as one another (a ``.log`` that
# is plain text, a ``.md`` without markup…): no mismatch warning between them.
_TEXT_FAMILY = {"text", "markdown", "log", "csv"}
_EMAIL_HEADERS = (
    b"from:",
    b"received:",
    b"return-path:",
    b"message-id:",
    b"mime-version:",
    b"delivered-to:",
    b"subject:",
    b"to:",
    b"date:",
)


@dataclass
class Detection:
    format: str
    mime_type: str
    extension: str
    by: str  # "signature", "container", "extension", "content"
    warnings: list[str] = field(default_factory=list)


class FileDetector:
    """``FileDetector().detect(path)`` → :class:`Detection`.

    ``strict=True`` raises :class:`DetectionMismatch` when the extension and the
    content disagree; otherwise the content wins and a warning is recorded.
    """

    def __init__(self, *, strict: bool = False):
        self.strict = strict

    def detect(self, path: Path) -> Detection:
        path = Path(path)
        extension = path.suffix.lower().lstrip(".")
        by_extension = mime.format_for_extension(extension) if extension else None
        with path.open("rb") as handle:
            head = handle.read(HEAD_BYTES)

        fmt, by = self._from_content(path, head, by_extension)
        if fmt is None:
            if by_extension is not None and by_extension in mime.TEXT_FORMATS:
                if looks_binary(head):
                    raise UnsupportedFormat(
                        f"{path.name} has a .{extension} name but binary content."
                    )
                fmt, by = by_extension, "extension"
            elif by_extension is not None:
                # e.g. a .docx that is not a ZIP: it can only be corrupt.
                fmt, by = by_extension, "extension"
            elif not looks_binary(head):
                fmt, by = self._sniff_text(head), "content"
            else:
                raise UnsupportedFormat(f"Unknown binary format: {path.name}")

        detection = Detection(fmt, mime.mime_for(fmt), extension, by)
        if by_extension and by_extension != fmt and by != "extension":
            if not (by_extension in _TEXT_FAMILY and fmt in _TEXT_FAMILY):
                message = (
                    f"{path.name}: the extension says {by_extension} but the content is {fmt}; "
                    f"reading it as {fmt}."
                )
                if self.strict:
                    raise DetectionMismatch(message, by_extension=by_extension, by_content=fmt)
                detection.warnings.append(message)
        return detection

    # -- content ------------------------------------------------------------

    def _from_content(self, path, head, by_extension):
        fmt = mime.match_signature(head)
        if fmt == "zip":
            return self._zip_kind(path), "container"
        if fmt == "ole":
            return self._ole_kind(path, by_extension), "container"
        if fmt is not None:
            return fmt, "signature"
        if by_extension in mime.TEXT_FORMATS or not head:
            return None, ""
        # Text without a trustworthy extension: look at the first characters.
        if not looks_binary(head):
            sniffed = self._sniff_text(head)
            if sniffed != "text":
                return sniffed, "content"
        return None, ""

    @staticmethod
    def _zip_kind(path: Path) -> str:
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, OSError):
            return "zip"
        if "[Content_Types].xml" in names:
            for prefix, fmt in (("word/", "docx"), ("xl/", "xlsx"), ("ppt/", "pptx")):
                if any(n.startswith(prefix) for n in names):
                    return fmt
        return "zip"

    @staticmethod
    def _ole_kind(path: Path, by_extension: str | None) -> str:
        try:
            import olefile
        except ImportError:  # olefile comes with extract-msg; fall back to the name
            return by_extension if by_extension in mime.OLE_FORMATS else "doc"
        try:
            with olefile.OleFileIO(str(path)) as ole:
                streams = {"/".join(s) for s in ole.listdir()}
        except Exception:
            return by_extension if by_extension in mime.OLE_FORMATS else "doc"
        if "WordDocument" in streams:
            return "doc"
        if "Workbook" in streams or "Book" in streams:
            return "xls"
        if any(s.startswith("__substg1.0_") or s.startswith("__properties") for s in streams):
            return "msg"
        return by_extension if by_extension in mime.OLE_FORMATS else "doc"

    @staticmethod
    def _sniff_text(head: bytes) -> str:
        text, _encoding = decode_text(head)
        stripped = text.lstrip("﻿ \t\r\n")
        lower = stripped[:200].lower()
        if lower.startswith(("<!doctype html", "<html")):
            return "html"
        if lower.startswith("<?xml") or (
            stripped.startswith("<") and stripped.rstrip().endswith(">")
        ):
            return "html" if "<html" in lower else "xml"
        if stripped.startswith(("{", "[")):
            import json

            try:
                json.loads(text)
                return "json"
            except ValueError:
                pass  # may be truncated at HEAD_BYTES; still JSON-looking
            return "json"
        first_lines = [
            ln.strip().lower().encode() for ln in stripped.splitlines()[:5] if ln.strip()
        ]
        if first_lines and sum(ln.startswith(_EMAIL_HEADERS) for ln in first_lines) >= 2:
            return "eml"
        if stripped.startswith("---") or stripped.startswith("%YAML"):
            return "yaml"
        return "text"
