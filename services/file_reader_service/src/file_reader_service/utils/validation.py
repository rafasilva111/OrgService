"""Limits, path checks and text decoding shared by the readers."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from file_reader_service.core.exceptions import FileNotReadable, FileTooLarge, SecurityError

MB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    """Safety limits. Defaults suit documents uploaded by people."""

    max_file_bytes: int = 100 * MB
    max_text_chars: int = 5_000_000
    max_pages: int = 2_000
    max_rows: int = 100_000
    max_sheets: int = 100
    # Archives / emails
    max_members: int = 10_000
    max_total_uncompressed: int = 1024 * MB
    max_compression_ratio: float = 100.0
    max_member_bytes: int = 50 * MB  # members larger than this keep no bytes
    max_depth: int = 3  # nested archives / attachments read recursively
    # Images
    max_image_pixels: int = 178_956_970  # Pillow's own default bomb limit
    ocr_dpi: int = 300


DEFAULT_LIMITS = Limits()


def check_file(path: Path, limits: Limits) -> int:
    """The file's size, after checking it exists, is a file and is not too large."""
    try:
        stat = path.stat()
    except OSError as exc:
        raise FileNotReadable(f"Cannot open {path}: {exc.strerror or exc}") from exc
    if not path.is_file():
        raise FileNotReadable(f"Not a regular file: {path}")
    if stat.st_size > limits.max_file_bytes:
        raise FileTooLarge(
            f"{path.name} is {stat.st_size} bytes; the limit is {limits.max_file_bytes}."
        )
    return stat.st_size


def check_member_name(name: str) -> str:
    """Refuse archive member names that would escape the extraction folder."""
    if "\x00" in name:
        raise SecurityError(f"Archive member name contains a NUL byte: {name!r}")
    for pure in (PurePosixPath(name), PureWindowsPath(name)):
        if pure.is_absolute() or pure.anchor or ".." in pure.parts:
            raise SecurityError(f"Unsafe archive member path: {name!r}")
    return name


def check_archive_totals(entries, limits: Limits) -> None:
    """``entries``: ``[(name, uncompressed, compressed)]``. Bomb and size guards."""
    if len(entries) > limits.max_members:
        raise SecurityError(f"Archive has {len(entries)} members; limit {limits.max_members}.")
    total = sum(e[1] for e in entries)
    if total > limits.max_total_uncompressed:
        raise SecurityError(
            f"Archive expands to {total} bytes; limit {limits.max_total_uncompressed}."
        )
    compressed = sum(e[2] or 0 for e in entries)
    if compressed and total / compressed > limits.max_compression_ratio and total > MB:
        raise SecurityError(
            f"Archive compression ratio {total / compressed:.0f}:1 looks like a "
            "decompression bomb."
        )


def decode_text(data: bytes) -> tuple[str, str]:
    """``(text, encoding)``: UTF-8 (BOM aware), UTF-16 by BOM, detection, then cp1252."""
    for bom, encoding in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if data.startswith(bom):
            return data.decode(encoding, errors="replace"), encoding
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError as exc:
        # A multi-byte character cut by a size limit is still UTF-8.
        if exc.start >= len(data) - 3 and exc.reason == "unexpected end of data":
            return data[: exc.start].decode("utf-8"), "utf-8"
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None and best.encoding:
            return str(best), best.encoding
    except ImportError:
        pass
    try:
        return data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def looks_binary(data: bytes) -> bool:
    """A NUL byte, or too many control characters, in the first bytes."""
    sample = data[:4096]
    if not sample:
        return False
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return False  # UTF-16/32 text is full of NUL bytes by design
    if b"\x00" in sample:
        return True
    control = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13, 27))
    return control / len(sample) > 0.1
