"""Known formats: their MIME types, extensions and file signatures."""

from __future__ import annotations

import mimetypes

# format -> (mime type, extensions). The first extension is the canonical one.
FORMATS: dict[str, tuple[str, tuple[str, ...]]] = {
    "text": ("text/plain", ("txt", "text")),
    "markdown": ("text/markdown", ("md", "markdown")),
    "log": ("text/plain", ("log",)),
    "json": ("application/json", ("json",)),
    "xml": ("application/xml", ("xml",)),
    "yaml": ("application/yaml", ("yaml", "yml")),
    "csv": ("text/csv", ("csv", "tsv")),
    "html": ("text/html", ("html", "htm")),
    "pdf": ("application/pdf", ("pdf",)),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ("docx",),
    ),
    "doc": ("application/msword", ("doc",)),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ("xlsx", "xlsm")),
    "xls": ("application/vnd.ms-excel", ("xls",)),
    "pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ("pptx",),
    ),
    "png": ("image/png", ("png",)),
    "jpeg": ("image/jpeg", ("jpg", "jpeg", "jpe")),
    "gif": ("image/gif", ("gif",)),
    "tiff": ("image/tiff", ("tif", "tiff")),
    "bmp": ("image/bmp", ("bmp",)),
    "webp": ("image/webp", ("webp",)),
    "eml": ("message/rfc822", ("eml",)),
    "msg": ("application/vnd.ms-outlook", ("msg",)),
    "zip": ("application/zip", ("zip",)),
    "7z": ("application/x-7z-compressed", ("7z",)),
    "rar": ("application/vnd.rar", ("rar",)),
}

IMAGE_FORMATS = frozenset({"png", "jpeg", "gif", "tiff", "bmp", "webp"})
# Formats recognised by their text, not by a binary signature.
TEXT_FORMATS = frozenset({"text", "markdown", "log", "json", "xml", "yaml", "csv", "html", "eml"})
# Formats that are a ZIP container / an OLE2 compound file inside.
ZIP_FORMATS = frozenset({"zip", "docx", "xlsx", "pptx"})
OLE_FORMATS = frozenset({"doc", "xls", "msg"})

EXTENSION_TO_FORMAT = {ext: fmt for fmt, (_mime, exts) in FORMATS.items() for ext in exts}

# (offset, signature, format). Checked in order; the first match wins.
SIGNATURES: list[tuple[int, bytes, str]] = [
    (0, b"%PDF-", "pdf"),
    (0, b"\x89PNG\r\n\x1a\n", "png"),
    (0, b"\xff\xd8\xff", "jpeg"),
    (0, b"GIF87a", "gif"),
    (0, b"GIF89a", "gif"),
    (0, b"II*\x00", "tiff"),
    (0, b"MM\x00*", "tiff"),
    (0, b"BM", "bmp"),
    (0, b"7z\xbc\xaf\x27\x1c", "7z"),
    (0, b"Rar!\x1a\x07", "rar"),
    (0, b"PK\x03\x04", "zip"),
    (0, b"PK\x05\x06", "zip"),  # empty archive
    (0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
]


def mime_for(fmt: str) -> str:
    return FORMATS.get(fmt, ("application/octet-stream", ()))[0]


def format_for_extension(extension: str) -> str | None:
    ext = extension.lower().lstrip(".")
    if ext in EXTENSION_TO_FORMAT:
        return EXTENSION_TO_FORMAT[ext]
    guessed, _ = mimetypes.guess_type(f"x.{ext}")
    for fmt, (mime, _exts) in FORMATS.items():
        if guessed == mime:
            return fmt
    return None


def match_signature(head: bytes) -> str | None:
    for offset, signature, fmt in SIGNATURES:
        if head[offset : offset + len(signature)] == signature:
            # BMP's two-byte magic is weak: also require a sane header size.
            if fmt == "bmp" and (len(head) < 26 or head[14] not in (12, 40, 52, 56, 64, 108, 124)):
                continue
            return fmt
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None
