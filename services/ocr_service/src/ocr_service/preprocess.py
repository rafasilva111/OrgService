"""DocumentProcessor: check the upload and turn it into page images.

PDF pages are rendered with PyMuPDF and photos opened with Pillow (EXIF
orientation applied), all in memory: the original bytes are never changed or
written anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from file_reader_service.processors.image import open_image, pdf_page_image
from file_reader_service.utils import mime
from file_reader_service.utils.validation import Limits
from ocr_service.contracts import DocumentPage

ACCEPTED = frozenset({"pdf"}) | mime.IMAGE_FORMATS


class UnsupportedDocument(ValueError):
    """Wrong format, too large, corrupt: the caller's fault (HTTP 4xx)."""


@dataclass
class PreparedDocument:
    format: str
    original: bytes
    images: list  # PIL images, one per page
    pages: list[DocumentPage]
    warnings: list[str] = field(default_factory=list)


@dataclass
class DocumentProcessor:
    max_bytes: int = 25 * 1024 * 1024
    max_pages: int = 10
    dpi: int = 200
    limits: Limits = field(default_factory=Limits)

    def prepare(self, data: bytes, filename: str = "") -> PreparedDocument:
        if not data:
            raise UnsupportedDocument("The file is empty.")
        if len(data) > self.max_bytes:
            raise UnsupportedDocument(
                f"The file is larger than {self.max_bytes // (1024 * 1024)} MB."
            )
        fmt = mime.match_signature(data[:8192])
        if fmt not in ACCEPTED:
            raise UnsupportedDocument(
                f"Unsupported format{f' ({fmt})' if fmt else ''}: send a PDF or an image."
            )
        warnings = []
        by_name = (
            mime.format_for_extension(filename.rsplit(".", 1)[-1].lower())
            if "." in filename
            else None
        )
        if by_name and by_name != fmt:
            warnings.append(f"The name says {by_name} but the content is {fmt}.")
        images = self._pdf_pages(data, warnings) if fmt == "pdf" else [self._photo(data)]
        pages = [
            DocumentPage(page=i, width=img.width, height=img.height)
            for i, img in enumerate(images, start=1)
        ]
        return PreparedDocument(fmt, data, images, pages, warnings)

    def _photo(self, data: bytes):
        from PIL import ImageOps

        try:
            image = open_image(data, self.limits)
        except Exception as exc:  # CorruptedFile, SecurityError
            raise UnsupportedDocument(str(exc)) from exc
        return ImageOps.exif_transpose(image).convert("RGB")

    def _pdf_pages(self, data: bytes, warnings: list[str]) -> list:
        import pymupdf

        try:
            doc = pymupdf.open(stream=data, filetype="pdf")
        except Exception as exc:
            raise UnsupportedDocument(f"The PDF cannot be opened: {exc}") from exc
        try:
            if doc.needs_pass:
                raise UnsupportedDocument("The PDF is password protected.")
            if doc.page_count == 0:
                raise UnsupportedDocument("The PDF has no pages.")
            if doc.page_count > self.max_pages:
                warnings.append(
                    f"Only the first {self.max_pages} of {doc.page_count} pages are read."
                )
            return [
                pdf_page_image(doc[i], self.dpi) for i in range(min(doc.page_count, self.max_pages))
            ]
        finally:
            doc.close()
