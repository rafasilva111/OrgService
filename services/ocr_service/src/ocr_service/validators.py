"""Deterministic checks: Portuguese NIF, Cartão de Cidadão number, ICAO 9303 MRZ.

Pure functions, no AI. A field may only be accepted automatically when one of
these proves its value.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from ocr_service.contracts import MRZResult

# -- normalisation --------------------------------------------------------------


def plain(text: str | None) -> str:
    """Upper case, accents removed, whitespace collapsed."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.upper().split())


def compact(text: str | None) -> str:
    """Only letters and digits (OCR drops spaces and punctuation)."""
    return re.sub(r"[^A-Z0-9]", "", plain(text))


# -- NIF ------------------------------------------------------------------------


def nif_valid(value: str | None) -> bool:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) != 9 or len(re.sub(r"[\s.\-]", "", value or "")) != 9:
        return False
    total = sum(int(d) * w for d, w in zip(digits[:8], range(9, 1, -1), strict=True))
    remainder = total % 11
    check = 0 if remainder < 2 else 11 - remainder
    return check == int(digits[8])


# -- Cartão de Cidadão document number ------------------------------------------


def _char_value(c: str) -> int:
    if c.isdigit():
        return int(c)
    return ord(c) - ord("A") + 10


def cc_number_valid(value: str | None) -> bool:
    """«12345678 9 ZZ4»: civil number, check digit, version, check digit (AMA rule)."""
    number = compact(value)
    if not re.fullmatch(r"\d{9}[A-Z0-9]{2}\d", number):
        return False
    total, double = 0, False
    for c in reversed(number):
        v = _char_value(c)
        if double:
            v *= 2
            if v > 9:
                v -= 9
        total += v
        double = not double
    return total % 10 == 0


# -- dates ----------------------------------------------------------------------

_MONTHS = {
    "JAN": 1,
    "FEV": 2,
    "FEB": 2,
    "MAR": 3,
    "ABR": 4,
    "APR": 4,
    "MAI": 5,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AGO": 8,
    "AUG": 8,
    "SET": 9,
    "SEP": 9,
    "OUT": 10,
    "OCT": 10,
    "NOV": 11,
    "DEZ": 12,
    "DEC": 12,
}


def parse_date(value: str | None) -> date | None:
    """A date as printed on documents (DD MM YYYY, DD/MM/YYYY, DD MAR YYYY, ISO)."""
    text = plain(value)
    if not text:
        return None
    try:
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})[\s/.\-]+(\d{1,2})[\s/.\-]+(\d{4})", text)
        if m:
            return date(int(m[3]), int(m[2]), int(m[1]))
        m = re.fullmatch(r"(\d{1,2})[\s/.\-]+([A-Z]{3})[A-Z]*[\s/.\-]+(\d{4})", text)
        if m and m[2] in _MONTHS:
            return date(int(m[3]), _MONTHS[m[2]], int(m[1]))
    except ValueError:  # 31/02
        return None
    return None


# -- MRZ (ICAO 9303) --------------------------------------------------------------

_WEIGHTS = (7, 3, 1)


def mrz_check_digit(data: str) -> int:
    total = 0
    for i, c in enumerate(data):
        v = 0 if c == "<" else _char_value(c)
        total += v * _WEIGHTS[i % 3]
    return total % 10


def _check(data: str, digit: str) -> bool:
    return digit.isdigit() and mrz_check_digit(data) == int(digit)


def _mrz_date(yymmdd: str, *, expiry: bool, today: date | None = None) -> date | None:
    if not re.fullmatch(r"\d{6}", yymmdd):
        return None
    today = today or date.today()
    yy, mm, dd = int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:])
    if expiry:
        year = 2000 + yy
    else:  # a birth date is never in the future
        year = 2000 + yy if 2000 + yy <= today.year else 1900 + yy
    try:
        return date(year, mm, dd)
    except ValueError:
        return None


def mrz_lines(text: str) -> list[str]:
    """Candidate MRZ lines in OCR text (spaces removed; strict 30/44 characters)."""
    out = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s", "", raw.upper())
        if re.fullmatch(r"[A-Z0-9<]{30}|[A-Z0-9<]{44}", line) and "<" in line:
            out.append(line)
    return out


def parse_mrz(text: str, *, today: date | None = None) -> MRZResult | None:
    """The MRZ of an ID card (TD1, 3×30) or passport (TD3, 2×44), with check digits."""
    lines = mrz_lines(text)
    td1 = [line for line in lines if len(line) == 30]
    td3 = [line for line in lines if len(line) == 44]
    for i in range(len(td1) - 1):
        l1, l2 = td1[i], td1[i + 1]
        if l1[0] in "IAC" and re.fullmatch(r"\d{6}.", l2[:7]):
            number, number_check = _td1_document_number(l1)
            birth, expiry = l2[0:6], l2[8:14]
            composite = l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29]
            names = td1[i + 2] if i + 2 < len(td1) else ""
            surname, given = _mrz_names(names)
            return MRZResult(
                kind="TD1",
                lines=td1[i : i + 3],
                document_number=number.replace("<", "") or None,
                document_number_valid=_check(number, number_check),
                birth_date=_iso(_mrz_date(birth, expiry=False, today=today)),
                birth_date_valid=_check(birth, l2[6]),
                expiry_date=_iso(_mrz_date(expiry, expiry=True, today=today)),
                expiry_date_valid=_check(expiry, l2[14]),
                composite_valid=_check(composite, l2[29]),
                sex=l2[7] if l2[7] in "MFX" else None,
                nationality=l2[15:18].replace("<", "") or None,
                surname=surname,
                given_names=given,
                name_line=names or None,
            )
    for i in range(len(td3) - 1):
        l1, l2 = td3[i], td3[i + 1]
        if l1[0] == "P":
            number, birth, expiry = l2[0:9], l2[13:19], l2[21:27]
            composite = l2[0:10] + l2[13:20] + l2[21:43]
            return MRZResult(
                kind="TD3",
                lines=[l1, l2],
                document_number=number.replace("<", "") or None,
                document_number_valid=_check(number, l2[9]),
                birth_date=_iso(_mrz_date(birth, expiry=False, today=today)),
                birth_date_valid=_check(birth, l2[19]),
                expiry_date=_iso(_mrz_date(expiry, expiry=True, today=today)),
                expiry_date_valid=_check(expiry, l2[27]),
                composite_valid=_check(composite, l2[43]),
                sex=l2[20] if l2[20] in "MFX" else None,
                nationality=l2[10:13].replace("<", "") or None,
                surname=_mrz_names(l1[5:])[0],
                given_names=_mrz_names(l1[5:])[1],
                name_line=l1[5:],
            )
    return None


def _td1_document_number(l1: str) -> tuple[str, str]:
    """The document number and its check digit, following the ICAO extended
    format: when position 15 is a filler the number goes on in the optional data
    (the Cartão de Cidadão's «426349253<ZY89» is number «426349253ZY8», check 9)."""
    if l1[14] == "<" and l1[15] != "<":
        rest = l1[15:].split("<", 1)[0]
        if len(rest) >= 2:
            return l1[5:14] + rest[:-1], rest[-1]
    return l1[5:14], l1[14]


def _mrz_names(line: str) -> tuple[str | None, str | None]:
    """«BARROS<FREITAS<<ANA<CAROLINA» → («BARROS FREITAS», «ANA CAROLINA»)."""
    if not line:
        return None, None
    surname, _, given = line.partition("<<")
    clean = lambda part: " ".join(t for t in part.split("<") if t) or None  # noqa: E731
    return clean(surname), clean(given)


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None
