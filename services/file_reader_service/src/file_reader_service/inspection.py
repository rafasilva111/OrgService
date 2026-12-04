"""Generic checks on a file: does it open, is its real format accepted, has it content and text.

    from file_reader_service import FileReader
    inspection = FileReader.inspect_bytes(data, "cc.pdf", accepted_formats={"pdf", "png"})
    if inspection.needs_ocr:
        ...                                   # run an OCR of your choice, then:
        inspection.set_text(ocr_text, ocr=True)   # or inspection.ocr_failed(error)
    inspection.finish_text(required=True, ocr_available=True)
    inspection.state, [c.to_dict() for c in inspection.checks]

Nothing here knows what a document *should* be (an ID card, a deed…): callers add
their own checks with :meth:`Inspection.add`. Messages are English source text
with ``%(name)s`` placeholders, so callers can translate them before filling in
``params``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from file_reader_service.core.exceptions import FileReaderError, MissingDependency
from file_reader_service.core.models import FileResult
from file_reader_service.utils.mime import format_for_extension

OK, PROBLEM, UNVERIFIED = "ok", "problem", "unverified"
#: Below this many letters, a file has "no readable text".
MIN_LETTERS = 20


def letters(text: str | None) -> int:
    """Count the alphabetic characters of a text (``None`` counts as empty)."""
    return sum(c.isalpha() for c in text or "")


@dataclass
class Check:
    """One check of an inspection.

    Attributes:
        code: What was checked (``readable``, ``format``, ``content``, ``text`` or
            a caller's own code).
        state: ``"ok"``, ``"problem"`` or ``"unverified"`` (could not be confirmed).
        message: English source text with ``%(name)s`` placeholders.
        params: Values for the placeholders.
    """

    code: str
    state: str
    message: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"code": self.code, "state": self.state, "message": self.message,
                "params": dict(self.params)}


@dataclass
class Inspection:
    """What :meth:`FileReader.inspect_bytes` found about one file.

    Attributes:
        filename: The file's name.
        result: What the reader read, or ``None`` when the file could not be read.
        checks: The checks so far, in order.
        text: The file's text (its own, or OCR's once :meth:`set_text` is called).
        ocr: Whether ``text`` came from OCR.
        accepted: Whether the real format is one of the accepted formats.
        blank: A PDF with neither text nor images: there is nothing to OCR.
    """

    filename: str
    result: FileResult | None = None
    checks: list[Check] = field(default_factory=list)
    text: str = ""
    ocr: bool = False
    accepted: bool = False
    blank: bool = False

    @property
    def format(self) -> str:
        return self.result.format if self.result else ""

    @property
    def readable(self) -> bool:
        return self.result is not None

    @property
    def has_text(self) -> bool:
        return letters(self.text) >= MIN_LETTERS

    @property
    def needs_ocr(self) -> bool:
        """Read, accepted and not blank, but without enough text of its own."""
        return self.readable and self.accepted and not self.blank and not self.has_text

    @property
    def state(self) -> str:
        """The worst state of the checks: problem, then unverified, then ok."""
        states = {c.state for c in self.checks}
        return PROBLEM if PROBLEM in states else UNVERIFIED if UNVERIFIED in states else OK

    def add(self, code: str, state: str, message: str, **params) -> Check:
        """Record a check (the caller's own, e.g. "does it look like an ID card")."""
        check = Check(code, state, message, params)
        self.checks.append(check)
        return check

    def set_text(self, text: str, *, ocr: bool) -> None:
        """Replace the text, e.g. with what an OCR read from a scan."""
        self.text, self.ocr = text or "", ocr

    def ocr_failed(self, error: str) -> None:
        """Record that the OCR the file needed did not work."""
        self.add("text", UNVERIFIED, "OCR failed: %(error)s", error=error)

    def finish_text(self, *, required: bool, ocr_available: bool) -> None:
        """Add the ``text`` check, once any OCR is done.

        Args:
            required: Whether this file must have readable text. When it need not,
                a file without text gets no ``text`` check.
            ocr_available: Whether an OCR could have been run (changes the message).
        """
        if not self.readable or self.blank or any(c.code == "text" for c in self.checks):
            return
        if self.has_text:
            self.add("text", OK, "Readable text found.")
        elif required:
            if self.ocr or ocr_available:
                self.add("text", UNVERIFIED, "No readable text found.")
            else:
                self.add("text", UNVERIFIED,
                         "No text layer and no OCR available to read the file.")

    def to_dict(self) -> dict:
        return {"filename": self.filename, "format": self.format, "state": self.state,
                "text": self.text, "ocr": self.ocr,
                "checks": [c.to_dict() for c in self.checks]}


def inspect_bytes(
    data: bytes,
    filename: str,
    *,
    accepted_formats: set[str] | frozenset[str] | None = None,
    **options,
) -> Inspection:
    """Read in-memory content and check it.

    Checks that it opens (``readable``), that its real format is accepted and
    matches its extension (``format``) and, for PDFs, that it is not blank
    (``content``). The text check comes last, from :meth:`Inspection.finish_text`,
    after the caller had the chance to OCR it.

    Args:
        data: The file's bytes.
        filename: Its name (gives the extension; never used as a path).
        accepted_formats: Real formats accepted (``"pdf"``, ``"png"``…); ``None``
            accepts every format the reader supports.
        **options: Passed to :meth:`FileReader.read_bytes`.

    Returns:
        The :class:`Inspection`.
    """
    from file_reader_service.facade import FileReader

    inspection = Inspection(filename=filename)
    try:
        result = FileReader.read_bytes(data, filename, **options)
    except MissingDependency as exc:
        inspection.add("readable", UNVERIFIED, "Could not be read here: %(error)s",
                       error=str(exc))
        return inspection
    except FileReaderError as exc:
        inspection.add("readable", PROBLEM, "The file cannot be read: %(error)s",
                       error=str(exc))
        return inspection
    inspection.result = result
    inspection.text = result.text
    inspection.add("readable", OK, "The file opens correctly.")

    inspection.accepted = accepted_formats is None or result.format in accepted_formats
    if not inspection.accepted:
        inspection.add("format", PROBLEM, "Format not accepted: %(format)s.",
                       format=result.format)
    elif format_for_extension(result.extension) not in (None, result.format):
        inspection.add("format", PROBLEM,
                       "The file name says one format but the content is %(format)s.",
                       format=result.format)
    else:
        inspection.add("format", OK, "Real format: %(format)s.", format=result.format)

    if result.format == "pdf" and not inspection.has_text and not result.images:
        inspection.blank = True
        inspection.add("content", PROBLEM,
                       "The document is blank: it has no text and no images.")
    return inspection
