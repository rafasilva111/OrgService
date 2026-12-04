"""Recognise a document type from the text read from a file.

Each ``DocumentType`` lists the phrases that identify it (``keywords``). Used
when a file is read (:mod:`apps.requests.reading`) to add the ``type`` check.
"""

from __future__ import annotations

import re
import unicodedata


def normalise(text: str) -> str:
    """Normalise text for OCR-friendly matching.

    Args:
        text: Any text (``None`` is treated as empty).

    Returns:
        The text upper-cased, without accents, with whitespace collapsed.
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.upper().split())


def _loose(phrase: str):
    """Build a regex that tolerates how OCR mangles a phrase.

    Spaces are dropped and every vowel (or Ç read as C) becomes optional, so
    "CARTAO DE CIDADAO" also matches "CARTODECIDADO". Only phrases with at least
    six consonants get one, so the pattern stays specific.

    Args:
        phrase: A normalised keyword phrase.

    Returns:
        The compiled pattern, or ``None`` for phrases too short to match loosely.
    """
    letters = [c for c in phrase if c.isalnum()]
    if sum(c not in "AEIOU" for c in letters) < 6:
        return None
    return re.compile("".join(f"{c}?" if c in "AEIOU" else c for c in letters))


def looks_like(doc_type, text: str) -> str | None:
    """The phrase that identifies ``doc_type`` (a ``DocumentType``) in ``text``,
    or ``None`` when nothing matches."""
    upper = normalise(text)
    compact = re.sub(r"[^A-Z0-9<]", "", upper)
    for raw in doc_type.keywords or ():
        phrase = normalise(str(raw))
        if not phrase:
            continue
        if re.search(rf"(?<![A-Z]){re.escape(phrase)}(?![A-Z])", upper):
            return phrase
        loose = _loose(phrase)
        if loose is not None and loose.search(compact):
            return phrase
    return None


def can_recognise(doc_type) -> bool:
    """Whether a document type has phrases to recognise it by (so its text matters)."""
    return bool(doc_type is not None and any(str(k).strip() for k in doc_type.keywords or ()))
