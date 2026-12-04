"""The reading engine: where labels are on the page and where their values are.

It knows nothing about any document: the rules (``ocr_service.rules``) say which
labels to look for and how each value is laid out. Two layouts:

- **below** (:class:`Page`): the label on one line, the value on the line(s)
  under it, in the label's column (the Cartão de Cidadão).
- **inline** (:class:`Document`): ``Label: value`` on the same line, as the
  caderneta predial and the certidão print them. RapidOCR glues neighbouring
  labels and values into one box (``DISTRITO:11-LISBOACONCELHO:``), so the boxes
  of a row are joined into one line and every known label is located in it; a
  value runs from its label to the next label. When nothing follows the label,
  the value is looked for on the next line.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from ocr_service.contracts import OCRObservation
from ocr_service.validators import compact

LABEL_THRESHOLD = 0.8  # fuzzy score for an observation to be a printed label (below)


def label_score(text: str, label: str) -> float:
    """How well ``label`` (compacted) appears in ``text`` (compacted): 1.0 when
    contained, else the best fuzzy ratio of a same-length window. Labels shorter
    than 5 characters must be contained exactly."""
    if not text or not label:
        return 0.0
    if label in text:
        return 1.0
    if len(label) < 5:
        return 0.0
    best = 0.0
    for size in {len(label) - 1, len(label), len(label) + 1}:
        for i in range(max(1, len(text) - size + 1)):
            best = max(best, SequenceMatcher(None, text[i : i + size], label).ratio())
    return best


# -- boxes ---------------------------------------------------------------------------


@dataclass
class Box:
    obs: OCRObservation
    x0: float
    y0: float
    x1: float
    y1: float
    key: str = field(default="")

    @classmethod
    def of(cls, obs: OCRObservation) -> Box:
        xs = [p[0] for p in obs.bbox]
        ys = [p[1] for p in obs.bbox]
        return cls(obs, min(xs), min(ys), max(xs), max(ys), compact(obs.text))

    @property
    def h(self) -> float:
        return max(self.y1 - self.y0, 1.0)

    def same_row(self, other: Box) -> bool:
        overlap = min(self.y1, other.y1) - max(self.y0, other.y0)
        return overlap >= 0.5 * min(self.h, other.h)

    def char_x(self, i: int) -> float:
        """Estimated centre of character ``i`` (RapidOCR gives one box per run)."""
        step = (self.x1 - self.x0) / max(len(self.obs.text), 1)
        return self.x0 + (i + 0.5) * step

    def cut(self, left: float, right: float) -> str:
        """The characters whose estimated centre lies in [left, right)."""
        return "".join(c for i, c in enumerate(self.obs.text) if left <= self.char_x(i) < right)


# -- below: the value under its label ------------------------------------------------


@dataclass
class Read:
    value: str
    confidence: float
    ids: list[str]
    warnings: list[str] = field(default_factory=list)


Parsed = tuple[str, bool] | None


class Page:
    """One page read the Cartão de Cidadão way: value below the label."""

    def __init__(self, boxes: list[Box], label_sets: list[tuple[str, ...]]):
        self.boxes = boxes
        self.is_label = {
            id(b): any(
                label_score(b.key, lbl) >= LABEL_THRESHOLD
                for labels in label_sets
                for lbl in labels
            )
            for b in boxes
        }

    def anchor(self, labels: tuple[str, ...]) -> tuple[list[Box], float] | None:
        scored = [(max(label_score(b.key, lbl) for lbl in labels), b) for b in self.boxes]
        scored = [(s, b) for s, b in scored if s >= LABEL_THRESHOLD]
        if not scored:
            return None
        score, best = max(scored, key=lambda sb: (sb[0], -sb[1].y0))
        group = [best]
        # A bilingual label printed on two lines (ALTURA / HEIGHT) is one anchor.
        for _s, b in sorted(scored, key=lambda sb: sb[1].y0):
            if b is best:
                continue
            near = (
                abs(b.y0 - max(g.y1 for g in group)) < best.h
                or abs(min(g.y0 for g in group) - b.y1) < best.h
            )
            if near and b.x0 < best.x1 and best.x0 < b.x1:
                group.append(b)
        return group, score

    def read(
        self,
        labels: tuple[str, ...],
        parse: Callable[[str], Parsed],
        multiline: bool = False,
        loose_form: float = 0.6,
    ) -> tuple[Read | None, str]:
        found = self.anchor(labels)
        if not found:
            return None, "label not found"
        group, score = found
        primary = group[0]
        line_h = primary.h
        top = max(b.y1 for b in group) - 0.5 * line_h
        left = min(b.x0 for b in group) - line_h
        right = min(
            (
                b.x0
                for b in self.boxes
                if self.is_label[id(b)] and b.x0 > primary.x0 + line_h and b.same_row(primary)
            ),
            default=float("inf"),
        )

        below = sorted(
            (
                b
                for b in self.boxes
                if b.y0 >= top and b.x1 > left and b.x0 < right and b not in group
            ),
            key=lambda b: b.y0,
        )
        lines: list[list[Box]] = []
        anchor_bottom = max(g.y1 for g in group)
        for b in below:
            if self.is_label[id(b)]:
                if b.y0 < anchor_bottom:
                    continue  # a neighbouring label on the same lines (N.º ID CIVIL)
                break  # the next label in this column
            gap_from = lines[-1][0].y1 if lines else max(g.y1 for g in group)
            if lines and b.same_row(lines[-1][0]):
                lines[-1].append(b)
                continue
            if b.y0 - gap_from > (1.2 if lines else 2.0) * line_h:
                break
            if lines and not multiline:
                break
            lines.append([b])
        if not lines:
            return None, "nothing printed below the label"

        used = [b for line in lines for b in line]
        text = "\n".join(
            " ".join(t for t in (b.cut(left, right) for b in sorted(line, key=lambda b: b.x0)) if t)
            for line in lines
        )
        parsed = parse(text.replace("\n", " "))
        if parsed is None:
            return None, "the text below the label has not the expected form"
        value, well_formed = parsed
        warnings = [] if well_formed else ["the value has not the expected form"]
        confidence = (
            min(b.obs.confidence for b in used) * score * (1.0 if well_formed else loose_form)
        )
        return Read(value, round(confidence, 3), [b.obs.id for b in used], warnings), ""


# -- inline: «Label: value» ----------------------------------------------------------


def fold(ch: str) -> str:
    """One character upper-cased without its accent, always one character long
    (so offsets in the folded text are offsets in the original)."""
    decomposed = unicodedata.normalize("NFKD", ch)
    base = "".join(c for c in decomposed if not unicodedata.combining(c))
    return (base[:1] or ch).upper()[:1]


def _edit_window(text: str, label: str, max_err: int) -> tuple[int, int, int] | None:
    """Best approximate occurrence of ``label`` in ``text`` (Sellers' algorithm):
    ``(start, end, edits)`` or ``None`` above ``max_err`` edits."""
    n = len(text)
    prev = [0] * (n + 1)  # edits, empty label matches anywhere
    prev_start = list(range(n + 1))
    for i, lc in enumerate(label, start=1):
        cur = [i] + [0] * n
        cur_start = [0] + [0] * n
        for j in range(1, n + 1):
            sub = prev[j - 1] + (text[j - 1] != lc)
            dele = prev[j] + 1  # label char missing in text
            ins = cur[j - 1] + 1  # extra char in text
            if sub <= dele and sub <= ins:
                cur[j], cur_start[j] = sub, prev_start[j - 1]
            elif dele <= ins:
                cur[j], cur_start[j] = dele, prev_start[j]
            else:
                cur[j], cur_start[j] = ins, cur_start[j - 1]
        prev, prev_start = cur, cur_start
    m = len(label)
    best = min(range(1, n + 1), key=lambda j: (prev[j], abs(j - prev_start[j] - m)), default=None)
    if best is None or prev[best] > max_err:
        return None
    return prev_start[best], best, prev[best]


def _max_edits(n: int, at_box_start: bool = True) -> int:
    """Edits a label of ``n`` compact characters tolerates: fewer in the middle
    of a box, where prose («finalidade») can look like a label («nacionalidade»)."""
    if n < 5:
        return 0
    if not at_box_start:
        return 1 if n < 10 else int(n * 0.2)
    if n < 8:
        return 1
    if n < 10:
        return 2
    return int(n * 0.3)


@dataclass
class Hit:
    key: str  # the rule's label key (or «§section» for a section heading)
    start: int  # offsets in the line's text
    end: int
    score: float
    exact: bool


@dataclass
class Line:
    page: int
    boxes: list[Box]
    text: str
    char_box: list[int]  # index in ``boxes`` of each character (-1: separator)
    section: str | None = None
    hits: list[Hit] = field(default_factory=list)

    @property
    def y0(self) -> float:
        return min(b.y0 for b in self.boxes)

    @property
    def y1(self) -> float:
        return max(b.y1 for b in self.boxes)

    @property
    def h(self) -> float:
        return max(sorted(b.h for b in self.boxes)[len(self.boxes) // 2], 1.0)

    def x_of(self, i: int) -> float:
        """Estimated x of character ``i``."""
        i = max(0, min(i, len(self.text) - 1))
        k = self.char_box[i]
        while k < 0 and i > 0:
            i -= 1
            k = self.char_box[i]
        box = self.boxes[max(k, 0)]
        first = self.char_box.index(k) if k >= 0 else 0
        return box.char_x(i - first)

    def ids(self, start: int, end: int) -> list[Box]:
        """The boxes holding characters [start, end)."""
        ks = sorted({self.char_box[i] for i in range(start, end) if self.char_box[i] >= 0})
        return [self.boxes[k] for k in ks]

    @property
    def box_starts(self) -> frozenset[int]:
        return frozenset(
            i
            for i, k in enumerate(self.char_box)
            if k >= 0 and (i == 0 or self.char_box[i - 1] != k)
        )

    def next_hit(self, after: int, skip: str = "") -> int:
        """Offset of the first label starting at or after ``after`` (else the
        end); labels with key ``skip`` don't count."""
        return min(
            (h.start for h in self.hits if h.start >= after and h.key != skip),
            default=len(self.text),
        )

    def box_has_label_before(self, i: int) -> bool:
        """Character ``i`` is in a box that has a label before it: it belongs to
        that label's value."""
        k = self.char_box[i]
        first = self.char_box.index(k)
        return any(first <= h.start < i for h in self.hits)


def build_lines(observations: Iterable[OCRObservation]) -> list[Line]:
    """Boxes grouped into rows (top to bottom, page by page), each row one line
    with its boxes joined left to right by a space."""
    by_page: dict[int, list[Box]] = {}
    for obs in observations:
        by_page.setdefault(obs.page, []).append(Box.of(obs))
    lines: list[Line] = []
    for page in sorted(by_page):
        rows: list[list[Box]] = []
        for box in sorted(by_page[page], key=lambda b: ((b.y0 + b.y1) / 2, b.x0)):
            if rows and box.same_row(rows[-1][0]):
                rows[-1].append(box)
            else:
                rows.append([box])
        for row in rows:
            row.sort(key=lambda b: b.x0)
            text, char_box = "", []
            for k, box in enumerate(row):
                if text:
                    text += " "
                    char_box.append(-1)
                text += box.obs.text
                char_box.extend([k] * len(box.obs.text))
            lines.append(Line(page, row, text, char_box))
    return lines


def locate(
    text: str, labels: dict[str, tuple[str, ...]], box_starts: frozenset[int] = frozenset({0})
) -> list[Hit]:
    """Every label of ``labels`` ({key: compacted variants}) found in ``text``,
    without overlaps: the longest match first (a short label inside a longer
    one gives way). ``box_starts``: offsets where an OCR box begins."""
    folded = "".join(fold(c) for c in text)
    cmp_chars, index = [], []
    for i, c in enumerate(folded):
        if "A" <= c <= "Z" or "0" <= c <= "9":
            cmp_chars.append(c)
            index.append(i)
    cmp = "".join(cmp_chars)
    if not cmp:
        return []
    grams = {cmp[i : i + 3] for i in range(len(cmp) - 2)}
    found: list[tuple[Hit, int, int]] = []
    for key, variants in labels.items():
        for label in variants:
            n = len(label)
            start = cmp.find(label)
            exact = start >= 0
            while start >= 0:
                s, e = index[start], index[start + n - 1] + 1
                if n >= 5 or _bounded(folded, s, e):
                    found.append((Hit(key, s, e, 1.0, True), start, start + n))
                start = cmp.find(label, start + 1)
            if exact or n < 5 or not any(label[i : i + 3] in grams for i in range(n - 2)):
                continue
            window = _edit_window(cmp, label, _max_edits(n))
            if window:
                cs, ce, edits = window
                at_start = any(index[cs] - 2 <= b <= index[cs] for b in box_starts)
                # A short label only read approximately must end in «:» («Morada:»,
                # not «Moradia»).
                colon = folded[index[ce - 1] + 1 :].lstrip()[:1] == ":"
                if ce > cs and edits <= _max_edits(n, at_start) and (n >= 8 or colon):
                    found.append(
                        (Hit(key, index[cs], index[ce - 1] + 1, 1 - edits / n, False), cs, ce)
                    )
    # An approximate reading never cuts through another label printed as is
    # («SEPULTAMENTO/CREMAÇÃO» read over «SEPULTAMENTO DECLARAN|TE»); a short
    # label lying wholly inside it still gives way, as below.
    exact = [(h.key, cs, ce) for h, cs, ce in found if h.exact]
    found = [
        f
        for f in found
        if f[0].exact
        or not any(
            key != f[0].key and cs < f[2] and f[1] < ce and not (f[1] <= cs and ce <= f[2])
            for key, cs, ce in exact
        )
    ]
    found.sort(key=lambda f: ((f[2] - f[1]) * f[0].score, f[0].exact), reverse=True)
    taken: list[tuple[int, int]] = []
    hits = []
    for hit, cs, ce in found:
        if all(ce <= a or cs >= b for a, b in taken):
            taken.append((cs, ce))
            hits.append(hit)
    return sorted(hits, key=lambda h: h.start)


def _bounded(folded: str, s: int, e: int) -> bool:
    """A short label is a word of its own: no letter right before or after it
    («SUL:» yes, «CONSULTA» no)."""
    before = folded[s - 1] if s > 0 else " "
    after = folded[e] if e < len(folded) else " "
    return not before.isalpha() and not after.isalpha()


_LEAD = re.compile(r"^[\s:;.,'’\"*•·\-–—ºª°)\]]+")
_TRAIL = re.compile(r"[\s:;,'’\"*•·\-–—]+$")


def clean(value: str, after_n: bool = False) -> str:
    """Punctuation the OCR leaves around a value removed («: 3131-AMADORA-1.»
    → «3131-AMADORA-1»). After a label ending in «N» (``N.º``), the «º» read as
    «o» is dropped too."""
    value = _LEAD.sub("", value)
    if after_n:
        value = re.sub(r"^[oO°º]\s*[:.]?\s*(?=\S)", "", value)
        value = _LEAD.sub("", value)
    value = _TRAIL.sub("", value)
    # Trailing dots go, except after an initial («Rua F.»).
    value = re.sub(r"\.+$", "", value) if not re.search(r"\b[A-Z]\.$", value) else value
    return " ".join(value.split())


@dataclass
class Section:
    name: str
    headings: tuple[str, ...]  # compacted printed headings («IDENTIFICACAODOPREDIO»)


class Document:
    """Every page of a document as lines, split into its sections, with the
    labels of each section located on each line."""

    def __init__(
        self,
        observations: Iterable[OCRObservation],
        sections: list[Section],
        labels: dict[str | None, dict[str, tuple[str, ...]]],
    ):
        """
        Args:
            observations: The OCR output.
            sections: In printed order; the first one starts at the top of the
                document, each other one at its heading.
            labels: {section name (``None``: every section): {key: variants}}.
        """
        self.lines = build_lines(observations)
        headings = {f"§{s.name}": s.headings for s in sections if s.headings}
        current = sections[0].name if sections else None
        pos = 0
        for line in self.lines:
            starts = line.box_starts
            # A heading is only looked for after the previous one (a heading
            # printed twice, «ÁREAS (em m²)», opens the next section each time).
            for i in range(pos + 1, len(sections)):
                if sections[i].headings and any(
                    h.start <= 2 for h in locate(line.text, {"h": sections[i].headings}, starts)
                ):
                    pos, current = i, sections[i].name
                    break
            line.section = current
            scope = dict(labels.get(None, {}))
            scope.update(labels.get(current, {}))
            scope.update(headings)
            line.hits = locate(line.text, scope, starts)
        # A label printed as is somewhere: elsewhere, a word only similar to it
        # is another word («DECLARAÇÃO» is not «DECLARANTE»).
        printed = {h.key for line in self.lines for h in line.hits if h.exact}
        for line in self.lines:
            line.hits = [h for h in line.hits if h.exact or h.key not in printed]

    def lines_in(self, section: str | None) -> list[Line]:
        return [line for line in self.lines if section is None or line.section == section]

    def following(self, line: Line, max_gap: float = 2.0) -> Line | None:
        """The next line on the same page, if it is not further than
        ``max_gap`` line heights below."""
        i = self.lines.index(line)
        if i + 1 < len(self.lines):
            nxt = self.lines[i + 1]
            if nxt.page == line.page and nxt.y0 - line.y1 <= max_gap * line.h:
                return nxt
        return None

    # -- reading one field ------------------------------------------------------

    def read(self, rule) -> tuple[Read | None, str]:
        """Read one field by its rule (``ocr_service.rules.base.Rule``)."""
        if rule.extract is not None:
            got = rule.extract(self, rule)
            return (got, "") if got else (None, "not found")
        why = "label not found"
        if rule.labels:
            got, why = self._read_labelled(rule)
            if got:
                return got, ""
        if rule.pattern:
            got = self._read_pattern(rule)
            if got:
                if rule.labels:
                    got.warnings.append("read from its pattern, not next to its label")
                return got, ""
            if not rule.labels:
                why = "not found"
        return None, why

    def _read_labelled(self, rule) -> tuple[Read | None, str]:
        """The label printed as is wins over one only similar (OCR noise) that
        comes earlier: «Moradia» is not «Morada:»."""
        hits = [
            (line, hit)
            for line in self.lines_in(rule.section)
            for hit in line.hits
            if hit.key == rule.key
        ]
        exact = [lh for lh in hits if lh[1].exact]
        for group in (exact, [lh for lh in hits if not lh[1].exact]):
            if len(group) > rule.occurrence:
                line, hit = group[rule.occurrence]
                return self._value_at(rule, line, hit)
        return None, "label not found"

    def _value_at(self, rule, line: Line, hit: Hit) -> tuple[Read | None, str]:
        after_n = bool(re.search(r"N$", compact(line.text[hit.start : hit.end])))
        end = line.next_hit(hit.end, rule.key)
        raw = line.text[hit.end : end]
        used: list[Box] = line.ids(hit.start, end)
        value = clean(raw, after_n)
        last = line
        if not value and (rule.below or "column") != "none":
            nxt = self.following(line)
            if nxt is not None:
                text, boxes = self._below(rule, line, hit, nxt)
                value = clean(text, after_n)
                if value:
                    used += boxes
                    last = nxt
        if not value:
            return None, "nothing printed after the label"
        if rule.multiline:
            while (nxt := self.following(last, 0.8)) is not None:
                if any(h.start <= 2 for h in nxt.hits):
                    break  # the next line starts with a label
                end = nxt.next_hit(0, rule.key)
                more = clean(nxt.text[:end])
                if not more:
                    break
                value += " " + more
                used += nxt.ids(0, end)
                last = nxt
        got = self._finish(rule, value, used, hit.score)
        return (got, "") if got else (None, "the text after the label has not the expected form")

    @staticmethod
    def _below(rule, line: Line, hit: Hit, nxt: Line) -> tuple[str, list[Box]]:
        """The text under a label with nothing after it."""
        if rule.below == "line" or len(line.boxes) == 1:
            start, stop = 0, len(nxt.text)
        else:
            # In the label's column: from the label to the next label of its row.
            left = line.x_of(hit.start) - line.h
            following = [h for h in line.hits if h.start >= hit.end]
            # Half a line height short of the next label: a value printed right
            # under it belongs to its column, not to this one.
            right = line.x_of(following[0].start) - line.h / 2 if following else float("inf")
            inside = [
                i
                for i in range(len(nxt.text))
                if nxt.char_box[i] >= 0 and left <= nxt.x_of(i) < right
            ]
            if not inside:
                return "", []
            start, stop = inside[0], inside[-1] + 1
        if any(start <= h.start <= start + 2 for h in nxt.hits):
            return "", []  # another label, not a value
        if nxt.box_has_label_before(start):
            return "", []  # the tail of another label's value
        stop = min(stop, nxt.next_hit(start, rule.key))
        return nxt.text[start:stop], nxt.ids(start, stop)

    def _read_pattern(self, rule) -> Read | None:
        """A value with no label, recognised by its form (a regex with one group,
        matched on the text upper-cased without accents). With ``pattern_next``,
        the pattern finds the line *before* the value. As the fallback of a
        labelled field, it is looked for on the whole document."""
        regex = re.compile(rule.pattern)
        seen = 0
        for line in self.lines_in(None if rule.labels else rule.section):
            folded = "".join(fold(c) for c in line.text)
            m = regex.search(folded)
            if not m:
                continue
            if seen < rule.occurrence:
                seen += 1
                continue
            if rule.pattern_next:
                nxt = self.following(line)
                if nxt is None:
                    return None
                end = nxt.next_hit(0)
                return self._finish(rule, clean(nxt.text[:end]), nxt.ids(0, end), 1.0)
            s, e = m.span(1) if m.groups() else m.span()
            return self._finish(rule, clean(line.text[s:e]), line.ids(s, e), 1.0)
        return None

    @staticmethod
    def _finish(rule, value: str, used: list[Box], score: float) -> Read | None:
        if not value:
            return None
        parsed = rule.parse(value)
        if parsed is None:
            return None
        value, well_formed = parsed
        confidence = (
            min((b.obs.confidence for b in used), default=0.0)
            * score
            * (1.0 if well_formed else 0.6)
        )
        warnings = [] if well_formed else ["the value has not the expected form"]
        return Read(
            value, round(confidence, 3), list(dict.fromkeys(b.obs.id for b in used)), warnings
        )
