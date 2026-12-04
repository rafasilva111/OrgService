"""Plain text, Markdown and log files."""

from __future__ import annotations

import re
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.models import FileResult
from file_reader_service.core.registry import register_reader
from file_reader_service.utils.validation import decode_text

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$", re.M)


def read_text_file(path: Path, context: ReadContext) -> tuple[str, str, bool]:
    """``(text, encoding, truncated)``. Reads at most what the char limit needs."""
    limit = context.limits.max_text_chars
    with path.open("rb") as handle:
        data = handle.read(limit * 4 + 4)  # UTF-8 is at most 4 bytes per char
        truncated = bool(handle.read(1))
    text, encoding = decode_text(data)
    if len(text) > limit:
        text, truncated = text[:limit], True
    return text, encoding, truncated


@register_reader
class TextReader(BaseReader):
    formats = ("text", "markdown", "log")
    extensions = ("txt", "text", "md", "markdown", "log", "ini", "cfg", "conf")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        text, encoding, truncated = read_text_file(path, context)
        result.content = text
        result.metadata.update(
            {
                "encoding": encoding,
                "lines": text.count("\n") + (1 if text else 0),
                "characters": len(text),
                "truncated": truncated,
            }
        )
        if truncated:
            result.warnings.append(f"Text truncated to {len(text)} characters.")
        if result.format == "markdown":
            result.metadata["headings"] = [
                {"level": len(m.group(1)), "text": m.group(2)} for m in _HEADING.finditer(text)
            ]
        return result
