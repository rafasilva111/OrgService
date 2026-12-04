"""PowerPoint PPTX with python-pptx: one Page per slide (text, tables, notes)."""

from __future__ import annotations

from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile
from file_reader_service.core.models import FileResult, ImageInfo, Page, Table
from file_reader_service.core.registry import register_reader


@register_reader
class PptxReader(BaseReader):
    formats = ("pptx",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        pptx = self.require("pptx", package="python-pptx", extra="office")
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        result = self.new_result(path, context)
        try:
            presentation = pptx.Presentation(str(path))
        except Exception as exc:
            raise CorruptedFile(f"Cannot open the presentation: {exc}") from exc

        texts = []
        for number, slide in enumerate(presentation.slides, start=1):
            if number > context.limits.max_pages:
                result.warnings.append(f"Only the first {number - 1} slides were read.")
                break
            lines, title = [], ""
            for shape in _walk(slide.shapes, MSO_SHAPE_TYPE):
                if shape.has_text_frame:
                    text = shape.text_frame.text.strip()
                    if text:
                        lines.append(text)
                        if (
                            not title
                            and getattr(shape, "is_placeholder", False)
                            and shape.placeholder_format.type is not None
                            and "TITLE" in str(shape.placeholder_format.type)
                        ):
                            title = text
                if getattr(shape, "has_table", False) and shape.has_table:
                    rows = [[c.text.strip() for c in row.cells] for row in shape.table.rows]
                    result.tables.append(Table(rows=rows, name=shape.name, page=number))
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    size = getattr(shape.image, "size", None) or (0, 0)
                    result.images.append(
                        ImageInfo(
                            width=size[0], height=size[1], format=shape.image.ext, page=number
                        )
                    )
            notes = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text.strip()
            text = "\n".join(lines)
            result.pages.append(
                Page(number=number, text=text, metadata={"title": title, "notes": notes})
            )
            texts.append(text)
        result.content = "\n\n".join(t for t in texts if t)[: context.limits.max_text_chars]
        props = presentation.core_properties
        result.metadata.update(
            {
                k: v
                for k, v in {
                    "title": props.title,
                    "author": props.author,
                    "slides": len(presentation.slides),
                }.items()
                if v not in (None, "")
            }
        )
        return result


def _walk(shapes, MSO_SHAPE_TYPE):
    """Shapes, descending into groups."""
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk(shape.shapes, MSO_SHAPE_TYPE)
        else:
            yield shape
