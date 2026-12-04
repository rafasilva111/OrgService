"""Fields with no rule of their own.

Used for every field of a document type with no rules module, and for a schema
field its document's rules don't know (a field added to the catalogue later).

- With a ``layout`` (a reading template configured in the caller's catalogue):
  its printed labels, where the value is (after the label, on the line below, or
  on the line after a text) and its format.
- Without one: by the schema label, ``Label: value``.
"""

from __future__ import annotations

import re
import unicodedata

from ocr_service.layout import Parsed
from ocr_service.rules.base import Rule, date, date_parts, digits, number, text
from ocr_service.schemas import FieldSpec, Position, ValueFormat


def time(value: str) -> Parsed:
    """A time of day as printed («ÀS 06:45 HORAS», «6h45») → «06:45»."""
    m = re.search(r"(?<!\d)([01]?\d|2[0-3])\s*[:hH]\s*([0-5]\d)(?!\d)", value)
    return (f"{int(m[1]):02d}:{m[2]}", True) if m else ((value, False) if value else None)


PARSERS = {
    ValueFormat.TEXT: text,
    ValueFormat.TIME: time,
    ValueFormat.DATE: date,
    ValueFormat.NUMBER: number,
    ValueFormat.NIF: digits(9),
}


def anchor_pattern(anchor: str) -> str:
    """A text printed before the value, as a regex on the line folded (upper
    case, no accents), tolerant of spaces OCR adds or drops."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", anchor.upper()) if not unicodedata.combining(c)
    )
    letters = [re.escape(c) for c in plain if c.isalnum()]
    return r"\s*".join(letters) if letters else r"(?!)"


def rule_for(spec: FieldSpec) -> Rule:
    """The field's rule: from its layout, else from its label (and the label's
    last part: «Sujeito ativo: NIF» → also «NIF»)."""
    layout = spec.layout
    if layout is None:
        parts = [p.strip() for p in re.split(r"[:]", spec.label) if p.strip()]
        labels = tuple(dict.fromkeys([spec.label, *parts[-1:]]))
        return Rule(spec.code, labels)
    labels = tuple(dict.fromkeys(lbl.strip() for lbl in layout.labels if lbl.strip()))
    if layout.position == Position.AFTER_TEXT:
        return Rule(
            spec.code,
            labels if labels else (),
            occurrence=layout.occurrence,
            pattern=anchor_pattern(layout.anchor),
            pattern_next=True,
            parse=PARSERS.get(layout.format, text),
        )
    labels = labels or (spec.label,)
    if layout.format == ValueFormat.DATE_PARTS:
        return Rule(spec.code, labels, occurrence=layout.occurrence, extract=date_parts)
    return Rule(
        spec.code,
        labels,
        occurrence=layout.occurrence,
        below="line" if layout.position == Position.BELOW else "column",
        multiline=layout.multiline,
        parse=PARSERS.get(layout.format, text),
    )
