"""PDF with PyMuPDF: text per page, tables, embedded images, OCR for scans."""

from __future__ import annotations

from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, EncryptedFile, FileReaderError
from file_reader_service.core.models import FileResult, ImageInfo, Page, Table
from file_reader_service.core.registry import register_reader

# Pages with fewer characters than this are treated as scanned (no text layer).
MIN_TEXT_CHARS = 20


@register_reader
class PdfReader(BaseReader):
    formats = ("pdf",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        fitz = self.require("pymupdf", package="PyMuPDF", extra="pdf")
        result = self.new_result(path, context)
        try:
            document = fitz.open(str(path), filetype="pdf")
        except Exception as exc:  # fitz.FileDataError, RuntimeError…
            raise CorruptedFile(f"Cannot open the PDF: {exc}") from exc
        with document:
            if document.needs_pass:
                raise EncryptedFile(f"{path.name} is password protected.")
            meta = {k: v for k, v in (document.metadata or {}).items() if v}
            result.metadata.update({"page_count": document.page_count, **meta})
            ocr = self._ocr(context, result)
            budget, truncated = context.limits.max_text_chars, False
            texts = []
            for index, page in enumerate(document):
                if index >= context.limits.max_pages:
                    result.warnings.append(f"Only the first {index} pages were read.")
                    break
                try:
                    text = page.get_text("text")
                except Exception as exc:
                    raise CorruptedFile(f"Page {index + 1} cannot be read: {exc}") from exc
                if len(text) > budget:
                    text, truncated = text[:budget], True
                budget -= len(text)
                info = {
                    "width": page.rect.width,
                    "height": page.rect.height,
                    "rotation": page.rotation,
                }
                result.pages.append(Page(number=index + 1, text=text, metadata=info))
                texts.append(text)
                self._tables(page, index + 1, result)
                for image in page.get_images(full=True):
                    result.images.append(
                        ImageInfo(
                            width=image[2],
                            height=image[3],
                            format=str(image[8] or ""),
                            page=index + 1,
                            metadata={"xref": image[0]},
                        )
                    )
                if ocr is not None and len(text.strip()) < MIN_TEXT_CHARS:
                    from file_reader_service.processors.image import pdf_page_image

                    found = ocr.run(pdf_page_image(page, context.limits.ocr_dpi), page=index + 1)
                    result.ocr.append(found)
                    info["ocr"] = True
            if truncated:
                result.warnings.append("Text truncated at max_text_chars.")
            result.content = "\n\n".join(t.strip() for t in texts if t.strip())
            result.metadata["scanned_pages"] = [
                p.number for p in result.pages if len(p.text.strip()) < MIN_TEXT_CHARS
            ]
        return result

    @staticmethod
    def _ocr(context: ReadContext, result: FileResult):
        if not context.ocr:
            return None
        from file_reader_service.processors.ocr import OcrProcessor

        OcrProcessor.require()  # raises MissingDependency now, not mid-document
        return OcrProcessor()

    @staticmethod
    def _tables(page, number: int, result: FileResult) -> None:
        finder = getattr(page, "find_tables", None)
        if finder is None:
            return
        try:
            found = finder()
        except FileReaderError:
            raise
        except Exception as exc:  # table detection is best effort
            result.warnings.append(f"Table detection failed on page {number}: {exc}")
            return
        for table in getattr(found, "tables", []):
            rows = table.extract()
            header = getattr(table, "header", None)
            names = list(header.names) if header is not None and header.names else None
            if names and rows and rows[0] == names:
                rows = rows[1:]
            result.tables.append(Table(rows=rows, header=names, page=number))
