"""Word: DOCX with python-docx; legacy DOC converted by LibreOffice first."""

from __future__ import annotations

import subprocess
import tempfile
import zipfile
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, FileReaderError
from file_reader_service.core.models import FileResult, Table
from file_reader_service.core.registry import register_reader

SOFFICE_HINT = "install LibreOffice ('apt install libreoffice-writer-nogui')"
CONVERT_TIMEOUT = 120


@register_reader
class DocxReader(BaseReader):
    formats = ("docx",)
    extensions = ("docx", "docm")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        docx = self.require("docx", package="python-docx", extra="office")
        result = self.new_result(path, context)
        try:
            document = docx.Document(str(path))
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise CorruptedFile(f"Cannot open the Word document: {exc}") from exc
        except Exception as exc:  # python-docx raises PackageNotFoundError and lxml errors
            raise CorruptedFile(f"Cannot open the Word document: {exc}") from exc
        self.fill(document, result, context)
        return result

    @staticmethod
    def fill(document, result: FileResult, context: ReadContext) -> None:
        paragraphs, headings = [], []
        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if not text:
                continue
            paragraphs.append(text)
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            if style.lower().startswith(("heading", "título", "title")):
                headings.append({"style": style, "text": text})
        for index, table in enumerate(document.tables, start=1):
            rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
            max_rows = context.limits.max_rows
            result.tables.append(
                Table(rows=rows[:max_rows], name=f"Table {index}", truncated=len(rows) > max_rows)
            )
        text = "\n".join(paragraphs)
        limit = context.limits.max_text_chars
        if len(text) > limit:
            text = text[:limit]
            result.warnings.append(f"Text truncated to {limit} characters.")
        result.content = text
        props = document.core_properties
        meta = {
            "title": props.title,
            "author": props.author,
            "subject": props.subject,
            "created": props.created.isoformat() if props.created else None,
            "modified": props.modified.isoformat() if props.modified else None,
            "last_modified_by": props.last_modified_by,
        }
        result.metadata.update({k: v for k, v in meta.items() if v})
        result.metadata.update(
            {
                "paragraphs": len(paragraphs),
                "headings": headings,
                "sections": len(document.sections),
                "inline_images": len(document.inline_shapes),
            }
        )


@register_reader
class DocReader(BaseReader):
    """Legacy binary .doc: LibreOffice converts it to DOCX in a temp folder."""

    formats = ("doc",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        soffice = self.require_program("soffice", "libreoffice", hint=SOFFICE_HINT)
        docx = self.require("docx", package="python-docx", extra="office")
        result = self.new_result(path, context)
        with tempfile.TemporaryDirectory(prefix="file_reader_service_doc_") as folder:
            converted = convert_with_libreoffice(soffice, path, Path(folder), "docx")
            try:
                document = docx.Document(str(converted))
            except Exception as exc:
                raise CorruptedFile(f"LibreOffice output unreadable: {exc}") from exc
            DocxReader.fill(document, result, context)
        result.metadata["converted_with"] = "libreoffice"
        return result


def convert_with_libreoffice(soffice: str, source: Path, folder: Path, target: str) -> Path:
    """Convert ``source`` into ``folder`` (isolated profile, no network, timeout)."""
    profile = folder / "profile"
    command = [
        soffice,
        f"-env:UserInstallation=file://{profile.as_posix()}",
        "--headless",
        "--norestore",
        "--convert-to",
        target,
        "--outdir",
        str(folder),
        str(source),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=CONVERT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise FileReaderError(f"LibreOffice took longer than {CONVERT_TIMEOUT}s.") from exc
    except subprocess.CalledProcessError as exc:
        raise CorruptedFile(f"LibreOffice could not convert {source.name}.") from exc
    out = folder / f"{source.stem}.{target}"
    if not out.exists():
        raise CorruptedFile(f"LibreOffice could not convert {source.name}.")
    return out
