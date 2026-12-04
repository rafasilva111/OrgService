"""Word documents from a ``.docx`` Jinja template (``docxtpl``).

The template is an ordinary Word document whose text holds Jinja tags
(``{{ imovel.caderneta_predial.artigo_matricial }}``). Each value is inserted
with the formatting of the text around it; a value that is missing becomes
«…» highlighted in yellow and is listed, so a person can complete it.
"""

from __future__ import annotations

import io
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from file_writer_service.filters import FILTERS
from file_writer_service.values import PLACEHOLDER, Missing, is_missing, path_of, scoped

#: Brackets a missing value in the rendered text until it is highlighted.
MARK = "⁣"


@dataclass
class Written:
    """A written document.

    Attributes:
        content: The ``.docx`` bytes.
        filled: Variables that got a value (their paths).
        missing: Variables left «…» (``a | b`` when neither alternative had one).
    """

    content: bytes
    filled: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def write_docx(template: str | Path | bytes, context: dict) -> Written:
    """Fill a ``.docx`` template with a context.

    Args:
        template: The template's path, or its bytes.
        context: Nested dicts of :class:`~file_writer_service.values.Value` /
            :class:`~file_writer_service.values.Missing` (plain strings work too;
            they are reported without a path).

    Returns:
        The document and which variables got a value.
    """
    import jinja2
    from docxtpl import DocxTemplate

    filled, missing = [], []

    class Undefined(jinja2.ChainableUndefined):
        """A name the context doesn't have at all: missing, with its whole path."""

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return Missing(f"{self._undefined_name}.{name}")

        def __str__(self):
            return PLACEHOLDER

    def finalize(value):
        if is_missing(value):
            missing.append(path_of(value))
            return f"{MARK}{PLACEHOLDER}{MARK}"
        filled.append(getattr(value, "path", ""))
        return str(value).replace(MARK, "")

    # Autoescape: a value with «&» or «<» must not break the document's XML.
    env = jinja2.Environment(undefined=Undefined, finalize=finalize, autoescape=True)
    env.filters.update(FILTERS)
    source = io.BytesIO(template) if isinstance(template, bytes) else str(template)
    doc = DocxTemplate(source)
    doc.render(scoped(context), env)
    _highlight_marked(doc.docx)
    buffer = io.BytesIO()
    doc.save(buffer)
    return Written(buffer.getvalue(), sorted(set(filter(None, filled))), sorted(set(missing)))


def paragraphs(document):
    """Every paragraph of the body, its tables, headers and footers."""

    def walk(container):
        yield from container.paragraphs
        for table in getattr(container, "tables", []):
            for row in table.rows:
                for cell in row.cells:
                    yield from walk(cell)

    yield from walk(document)
    for section in document.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                yield from walk(part)


def _highlight_marked(document) -> None:
    """Split each run holding a marked «…» so only the «…» is highlighted; every
    piece keeps the run's own formatting (font, size…)."""
    from docx.enum.text import WD_COLOR_INDEX
    from docx.text.run import Run

    for paragraph in paragraphs(document):
        for run in list(paragraph.runs):
            if MARK not in run.text:
                continue
            for i, piece in enumerate(run.text.split(MARK)):
                if not piece:
                    continue
                element = deepcopy(run._r)
                run._r.addprevious(element)
                new = Run(element, paragraph)
                new.text = piece
                if i % 2:
                    new.font.highlight_color = WD_COLOR_INDEX.YELLOW
            run._r.getparent().remove(run._r)
