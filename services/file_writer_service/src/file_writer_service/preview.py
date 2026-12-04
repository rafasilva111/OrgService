"""A written ``.docx`` as HTML, to preview it in the browser without Word.

Not a faithful layout engine: it keeps what a reader needs to check a filled
document — paragraphs in order, their alignment, bold/italic/underline, the
yellow highlight of the values still to complete, tables, page breaks, and the
header and footer. All text is HTML-escaped: the result is safe to embed.
"""

from __future__ import annotations

import io
from html import escape
from pathlib import Path

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_ALIGN = {
    "center": "center",
    "right": "right",
    "end": "right",
    "both": "justify",
    "distribute": "justify",
}


def docx_to_html(source: str | Path | bytes) -> str:
    """The document's body (and header/footer) as HTML fragments.

    Args:
        source: The ``.docx`` path or bytes.

    Returns:
        HTML: ``<header>``, the body's paragraphs and tables, ``<footer>``.
    """
    from docx import Document

    doc = Document(io.BytesIO(source) if isinstance(source, bytes) else str(source))
    parts: list[str] = []
    section = doc.sections[0] if doc.sections else None
    if section is not None and not section.header.is_linked_to_previous:
        header = _blocks(section.header._element)
        if header.strip():
            parts.append(f'<header class="doc-header">{header}</header>')
    parts.append(_blocks(doc.element.body))
    if section is not None and not section.footer.is_linked_to_previous:
        footer = _blocks(section.footer._element)
        if footer.strip():
            parts.append(f'<footer class="doc-footer">{footer}</footer>')
    return "\n".join(parts)


def _blocks(container) -> str:
    out = []
    for child in container.iterchildren():
        if child.tag == f"{W}p":
            out.append(_paragraph(child))
        elif child.tag == f"{W}tbl":
            out.append(_table(child))
    return "\n".join(out)


def _paragraph(p) -> str:
    style = ""
    jc = p.find(f"{W}pPr/{W}jc")
    if jc is not None and _ALIGN.get(jc.get(f"{W}val")):
        style = f' style="text-align:{_ALIGN[jc.get(f"{W}val")]}"'
    inner = "".join(_run(r) for r in p.iter(f"{W}r"))
    return f"<p{style}>{inner or '&nbsp;'}</p>"


def _on(props, tag: str) -> bool:
    el = props.find(f"{W}{tag}") if props is not None else None
    return el is not None and el.get(f"{W}val", "true") not in ("false", "0", "none")


def _run(r) -> str:
    pieces = []
    for el in r:
        if el.tag == f"{W}t":
            pieces.append(escape(el.text or ""))
        elif el.tag == f"{W}tab":
            pieces.append("&emsp;")
        elif el.tag in (f"{W}br", f"{W}cr"):
            pieces.append('<hr class="page-break">' if el.get(f"{W}type") == "page" else "<br>")
    text = "".join(pieces)
    if not text:
        return ""
    props = r.find(f"{W}rPr")
    if _on(props, "b"):
        text = f"<strong>{text}</strong>"
    if _on(props, "i"):
        text = f"<em>{text}</em>"
    if _on(props, "u"):
        text = f"<u>{text}</u>"
    highlight = props.find(f"{W}highlight") if props is not None else None
    if highlight is not None and highlight.get(f"{W}val") not in (None, "none"):
        text = f'<mark class="to-complete">{text}</mark>'
    return text


def _table(tbl) -> str:
    rows = []
    for tr in tbl.iter(f"{W}tr"):
        cells = "".join(f"<td>{_blocks(tc)}</td>" for tc in tr.iter(f"{W}tc"))
        rows.append(f"<tr>{cells}</tr>")
    return f'<table class="doc-table">{"".join(rows)}</table>'
