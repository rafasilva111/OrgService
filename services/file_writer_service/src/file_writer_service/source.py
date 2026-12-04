"""A ``.docx`` template read back as its Jinja source.

Word stores the template as XML split into runs; this gives it back as text,
one line per paragraph, with every Jinja tag whole: what a person needs to
review which variables the document uses and where.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

#: ``{{ … }}`` and ``{% … %}`` tags.
TAG = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})")
#: A variable path inside an expression (``imovel.caderneta_predial.nip``).
PATH = re.compile(r"\b[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+\b")


@dataclass(frozen=True)
class Line:
    """One paragraph of the template.

    Attributes:
        part: ``"body"``, ``"header"`` or ``"footer"``.
        text: The paragraph's text, tags included.
    """

    part: str
    text: str

    def segments(self) -> list[tuple[str, bool]]:
        """The text split into ``(piece, is a Jinja tag)``."""
        return [(piece, bool(TAG.fullmatch(piece))) for piece in TAG.split(self.text) if piece]


def template_lines(template: str | Path | bytes) -> list[Line]:
    """Every paragraph of a ``.docx`` template, in order (headers first, then the
    body, then the footers), blank lines kept."""
    from docx import Document

    doc = Document(io.BytesIO(template) if isinstance(template, bytes) else str(template))
    lines: list[Line] = []

    def walk(container, part):
        for paragraph in container.paragraphs:
            lines.append(Line(part, paragraph.text))
        for table in getattr(container, "tables", []):
            for row in table.rows:
                for cell in row.cells:
                    walk(cell, part)

    for section in doc.sections:
        if not section.header.is_linked_to_previous:
            walk(section.header, "header")
    walk(doc, "body")
    for section in doc.sections:
        if not section.footer.is_linked_to_previous:
            walk(section.footer, "footer")
    return lines


def template_source(template: str | Path | bytes) -> str:
    """The template as Jinja text: one line per paragraph."""
    return "\n".join(line.text for line in template_lines(template))


def template_variables(template: str | Path | bytes) -> list[str]:
    """Every variable path the template's tags use, in order of first use
    (filters and ``ou`` alternatives included: ``a|ou(b)`` gives ``a`` and ``b``)."""
    found: dict[str, None] = {}
    for line in template_lines(template):
        for piece, is_tag in line.segments():
            if is_tag:
                found.update(dict.fromkeys(PATH.findall(piece)))
    return list(found)
