"""What a document's rules say: how each field is printed on the paper.

The schema (NotService's catalogue) says *what* to read; the rules say *where it
is*. They meet by field code. A schema field without a rule is still read, by its
own label (:func:`ocr_service.rules.generic.rule_for`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from ocr_service.layout import Parsed, Read, Section
from ocr_service.validators import compact, parse_date


@dataclass(frozen=True)
class Rule:
    """How one field is printed.

    Attributes:
        code: The schema field code.
        labels: Printed labels, as on the paper («Av./Rua/Praça»); several are
            variants. Matched compacted (letters and digits), tolerating OCR noise.
        section: The section it is printed in (``None``: anywhere). Needed when a
            label is printed more than once («Freguesia» of the prédio, of the
            artigo de origem…).
        occurrence: Which occurrence of the label in its section (0: the first).
        below: When nothing follows the label on its line: ``"column"`` reads the
            next line under the label, ``"line"`` the whole next line (a value
            that wraps to the left margin), ``"none"`` gives up. ``None``: the
            document's default (:attr:`DocumentRules.default_below`).
        multiline: The value goes on over the following lines until a line that
            starts with a label.
        parse: Text → (value, has the expected form), or ``None`` to reject it.
        pattern: A regex (one group) for a value with no label, matched on the
            line upper-cased without accents; with labels, used when the label
            gave nothing, and then looked for on the whole document.
        pattern_next: The pattern finds the line before the value.
        extract: A reader of its own, ``(document, rule) → Read | None``, for
            what neither labels nor a pattern can describe (a table row).
    """

    code: str
    labels: tuple[str, ...] = ()
    section: str | None = None
    occurrence: int = 0
    below: str | None = None
    multiline: bool = False
    parse: Callable[[str], Parsed] = None  # type: ignore[assignment]
    pattern: str | None = None
    pattern_next: bool = False
    extract: Callable[..., Read | None] | None = None

    def __post_init__(self):
        if self.parse is None:
            object.__setattr__(self, "parse", text)

    @property
    def key(self) -> str:
        """Fields printed under the same label («AP.» gives the number and the
        fact) share one key, so the label is found once for all of them."""
        return "|".join(self.compact_labels)

    @property
    def compact_labels(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(c for c in (label_key(lbl) for lbl in self.labels) if c))


@dataclass(frozen=True)
class DocumentRules:
    """Every rule of one document type.

    Attributes:
        code: The document type code (``caderneta_predial``), as NotService sends
            it in the schema: the form field the file was uploaded to decides it.
        sections: ``(name, printed headings)`` in printed order; the first one
            starts at the top (its headings may be empty).
        rules: The field rules.
        default_below: ``Rule.below`` for the rules that don't set it.
    """

    code: str
    sections: tuple[tuple[str, tuple[str, ...]], ...]
    rules: tuple[Rule, ...]
    default_below: str = "column"

    def rule(self, code: str) -> Rule | None:
        found = next((r for r in self.rules if r.code == code), None)
        if found is not None and found.below is None:
            found = replace(found, below=self.default_below)
        return found

    def layout_sections(self) -> list[Section]:
        return [Section(name, tuple(label_key(h) for h in heads)) for name, heads in self.sections]


def label_key(label: str) -> str:
    """A printed label compacted. «º» would compact to «O», but OCR reads it as
    «°» (dropped) as often as not, so it is left out: «Nº» → «N»."""
    return compact(re.sub(r"[ºª°]", "", label))


def labels_by_section(rules) -> dict[str | None, dict[str, tuple[str, ...]]]:
    """{section: {label key: compacted labels}} for :class:`ocr_service.layout.Document`."""
    out: dict[str | None, dict[str, tuple[str, ...]]] = {}
    for rule in rules:
        if rule.labels:
            out.setdefault(rule.section, {})[rule.key] = rule.compact_labels
    return out


# -- parsers: printed text → (value, has the expected form) ----------------------------


def text(value: str) -> Parsed:
    value = " ".join(value.split())
    return (value, True) if value else None


def number(value: str) -> Parsed:
    """A number as printed («65,5800», «7»)."""
    m = re.search(r"\d[\d.,]*", value)
    if not m:
        return (value, False) if value else None
    return m[0].rstrip(".,"), True


def area(value: str) -> Parsed:
    """An area: the number and «m²» («815,2000 m²»). OCR reads «m²» as «m2», «m»
    or «M2»."""
    m = re.search(r"(\d[\d.,]*)", value)
    if not m:
        return (value, False) if value else None
    # «m» read as «N» on poor scans.
    return f"{m[1].rstrip('.,')} m²", bool(re.search(r"\d\s*[mMnN]", value))


def money(value: str) -> Parsed:
    """An amount in euros («€80.970,00»; OCR reads «€» as «E» or «C»)."""
    m = re.search(r"(\d{1,3}(?:[.\s]?\d{3})*,\d{2})", value)
    return (f"€{m[1].replace(' ', '.')}", True) if m else ((value, False) if value else None)


def year(value: str) -> Parsed:
    m = re.search(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)", value)
    return (m[1], True) if m else ((value, False) if value else None)


def date(value: str) -> Parsed:
    """A date as printed: «2018/03/06» or «19-09-2019» (kept in that form)."""
    for m in re.finditer(r"(\d{4})\s*[/.-]\s*(\d{2})\s*[/.-]\s*(\d{2})", value):
        if parse_date(f"{m[3]} {m[2]} {m[1]}"):
            return m[0].replace(" ", ""), True
    for m in re.finditer(r"(\d{2})\s*[/.-]\s*(\d{2})\s*[/.-]\s*(\d{4})", value):
        if parse_date(f"{m[1]} {m[2]} {m[3]}"):
            return m[0].replace(" ", ""), True
    return (value, False) if value else None


def digits(n: int) -> Callable[[str], Parsed]:
    """``n`` digits (a NIF, a NIPC): a shorter run is kept, flagged."""

    def parse(value: str) -> Parsed:
        runs = re.findall(r"\d+", value.replace(" ", ""))
        exact = [r for r in runs if len(r) == n]
        if exact:
            return exact[0], True
        longest = max(runs, key=len, default="")
        return (longest, False) if longest else None

    return parse


def strip_prefix(prefix: str, then: Callable[[str], Parsed] = text) -> Callable[[str], Parsed]:
    """Drop a leading word the label leaves behind («de Oeiras» → «Oeiras»)."""
    rx = re.compile(rf"^\s*{prefix}\b\s*", re.I)

    def parse(value: str) -> Parsed:
        return then(rx.sub("", value))

    return parse


# -- readers of their own (``Rule.extract``) ------------------------------------------

#: How many lines under the date's label the day, month and year may be spread.
DATE_LINES = 10


def date_parts(document, rule) -> Read | None:
    """A date after its label: on the same line («Data do óbito: 14/08/2024»), on
    one of the next lines, or split in day / month / year cells (in that order)."""
    for index, line in enumerate(document.lines):
        hit = next((h for h in line.hits if h.key == rule.key), None)
        if hit is None:
            continue
        lines = [line] + [
            nxt
            for nxt in document.lines[index + 1 : index + 1 + DATE_LINES]
            if nxt.page == line.page
        ]
        parts, used = [], []
        for n, current in enumerate(lines):
            text = current.text[hit.end :] if n == 0 else current.text
            if n and any(h.start <= 2 and h.key != rule.key for h in current.hits):
                break  # the next field's label
            whole = date(text)
            if whole and whole[1]:
                boxes = current.ids(0, len(current.text))
                return _read_of(whole[0], boxes, 1.0)
            # Day, month and year cells; times («06:45») are not part of it.
            for token in re.findall(r"(?<![\d:])\d{1,4}(?![\d:])", text):
                parts.append(token)
                used += current.ids(0, len(current.text))
                if len(parts) == 3:
                    break
            if len(parts) == 3:
                break
        if len(parts) == 3:
            day, month, year = parts
            if len(year) == 4 and parse_date(f"{int(day):02d} {int(month):02d} {year}"):
                return _read_of(f"{int(day):02d}/{int(month):02d}/{year}", used, 0.9)
    return None


def _read_of(value, boxes, factor) -> Read:
    confidence = min((b.obs.confidence for b in boxes), default=0.0) * factor
    return Read(value, round(confidence, 3), list(dict.fromkeys(b.obs.id for b in boxes)))
