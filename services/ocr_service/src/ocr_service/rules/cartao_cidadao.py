"""Cartão de Cidadão: its printed labels (Portuguese and English, as RapidOCR
mangles them), the value printed *below* each label, and the MRZ on the back.

Schema → card field: by field code first (``apelidos``, ``nif``…), then by the
field's label against the card's printed labels. A schema field that matches no
card field is still looked for on the card, by its own label.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass

from ocr_service.contracts import MRZResult, OCRResult
from ocr_service.layout import Parsed, label_score
from ocr_service.schemas import FieldSpec
from ocr_service.validators import compact, parse_date, plain

CODE = "documento_identificacao"
SCHEMA_THRESHOLD = 0.85  # fuzzy score for a schema label to name a card field


# -- value parsers: text under the label → (value, has the expected form) ------


def _date(text: str) -> Parsed:
    for m in re.finditer(r"(?=(\d{2})[\s./-]*(\d{2})[\s./-]*(\d{4}))", text):
        if parse_date(f"{m[1]} {m[2]} {m[3]}"):
            return f"{m[1]} {m[2]} {m[3]}", True
    return None


def _digits(n: int) -> Callable[[str], Parsed]:
    def parse(text: str) -> Parsed:
        # Spaces separate observations (a neighbour's digits may leak in): never join across them.
        runs = re.findall(r"\d+", re.sub(r"(?<=\d)\.(?=\d)", "", text))
        exact = [r for r in runs if len(r) == n]
        if exact:
            return exact[0], True
        longest = max(runs, key=len, default="")
        return (longest, False) if len(longest) >= n - 2 else None

    return parse


def _cc_number(text: str) -> Parsed:
    m = re.search(r"(\d{8})\s*(\d)\s*([A-Z0-9]{2})\s*(\d)", compact(text))
    return (f"{m[1]} {m[2]} {m[3]}{m[4]}", True) if m else None


def _civil_id(text: str) -> Parsed:
    """The 8-digit civil identification number: the start of the document
    number «42634925 3 ZY8», without its check digit («3»)."""
    m = re.search(r"(?<!\d)(\d{8})", text)
    return (m[1], True) if m else None


def _sex(text: str) -> Parsed:
    m = re.search(r"[MFX]", plain(text))
    return (m[0], True) if m else None


def _height(text: str) -> Parsed:
    m = re.search(r"(\d)\s*[.,]\s*(\d{2})", text)
    return (f"{m[1]},{m[2]}", True) if m else None


def _country(text: str) -> Parsed:
    m = re.search(r"\b[A-Z]{3}\b", plain(text))
    return (m[0], True) if m else None


def _name(text: str) -> Parsed:
    value = " ".join(text.split())
    return (value, bool(re.fullmatch(r"[^\d]+", value))) if value else None


def _parents(text: str) -> Parsed:
    value = " ".join(re.sub(r"\s*\*\s*", " * ", text).split())
    return (value, "*" in value) if value else None


def any_text(text: str) -> Parsed:
    value = " ".join(text.split())
    return (value, True) if value else None


# -- the card ---------------------------------------------------------------------


@dataclass(frozen=True)
class CardField:
    key: str
    codes: tuple[str, ...]  # schema field codes that mean this field
    labels: tuple[str, ...]  # printed labels, compacted (and synonyms for the schema)
    parse: Callable[[str], Parsed]
    compare: str = "text"  # text | name | date | code
    multiline: bool = False
    mrz: str | None = None  # attribute of the MRZ reading
    derive_from: str | None = None  # card field to fall back on when the label is missing


CC_FIELDS: tuple[CardField, ...] = (
    CardField(
        "surname",
        ("apelidos", "apelido", "surname", "sobrenome"),
        ("APELIDOS", "APELIDO", "SURNAME"),
        _name,
        "name",
        True,
        "surname",
    ),
    CardField(
        "given_names",
        ("nomes", "nome_proprio", "nomes_proprios", "given_names"),
        ("NOMES", "GIVENNAMES", "GIVENNAME", "NOMEPROPRIO"),
        _name,
        "name",
        True,
        "given_names",
    ),
    CardField("sex", ("sexo", "sex"), ("SEXO",), _sex, mrz="sex"),
    CardField("height", ("altura", "height"), ("ALTURA", "HEIGHT"), _height),
    CardField(
        "nationality",
        ("nacionalidade", "nationality"),
        ("NACIONALIDADE", "NATIONALITY"),
        _country,
        mrz="nationality",
    ),
    CardField(
        "birth_date",
        ("data_nascimento", "data_de_nascimento", "birth_date", "date_of_birth"),
        ("DATADENASCIMENTO", "DATEOFBIRTH"),
        _date,
        "date",
        mrz="birth_date",
    ),
    CardField(
        "document_number",
        ("n_identificacao", "numero_documento", "n_documento", "document_number", "numero_cc"),
        ("NDOCUMENTO", "DOCUMENTNO", "NUMERODODOCUMENTO", "NDODOCUMENTO"),
        _cc_number,
        "code",
        mrz="document_number",
    ),
    CardField(
        "expiry_date",
        ("validade", "data_validade", "data_de_validade", "expiry_date"),
        ("DATADEVALIDADE", "EXPIRYDATE", "VALIDADE"),
        _date,
        "date",
        mrz="expiry_date",
    ),
    CardField(
        "civil_id",
        ("n_id_civil", "numero_identificacao_civil", "civil_id"),
        ("IDCIVIL", "CIVILIDNO", "IDENTIFICACAOCIVIL"),
        _civil_id,
        "code",
        mrz="civil_id",
        derive_from="document_number",
    ),
    CardField(
        "parents", ("filiacao", "parents"), ("FILIACAO", "PARENTS"), _parents, multiline=True
    ),
    CardField(
        "nif",
        ("nif", "n_identificacao_fiscal", "tax_id"),
        ("IDENTIFICACAOFISCAL", "TAXID", "TAXNO"),
        _digits(9),
        "code",
    ),
    CardField(
        "niss",
        ("niss", "n_seguranca_social", "social_security_number"),
        ("SEGURANCASOCIAL", "SOCIALSECURITY"),
        _digits(11),
        "code",
    ),
    CardField(
        "health_number",
        ("n_utente_saude", "utente_saude", "n_sns", "health_number"),
        ("UTENTESAUDE", "UTENTEDESAUDE", "HEALTHID", "HEALTHNO"),
        _digits(9),
        "code",
    ),
)
BY_KEY = {f.key: f for f in CC_FIELDS}


def card_field_for(spec: FieldSpec) -> CardField | None:
    """The card field a schema field asks for: by code, else by its label."""
    for card in CC_FIELDS:
        if spec.code in card.codes:
            return card
    wanted = compact(spec.label)
    best, score = None, 0.0
    for card in CC_FIELDS:
        s = max(label_score(wanted, lbl) for lbl in card.labels)
        if s > score:
            best, score = card, s
    return best if score >= SCHEMA_THRESHOLD else None


def generic_card(spec: FieldSpec) -> CardField:
    """A schema field the card doesn't know: its own label is the anchor."""
    parts = [compact(p) for p in re.split(r"[/()]", spec.label)]
    labels = tuple(dict.fromkeys(p for p in [compact(spec.label), *parts] if p))
    return CardField(f"schema:{spec.code}", (spec.code,), labels, any_text)


# -- MRZ reading ---------------------------------------------------------------------


def mrz_values(mrz: MRZResult) -> dict[str, tuple[str | None, bool]]:
    """{card key: (value in the VIZ format, protected by a valid check digit)}."""

    def dmy(iso):
        return f"{iso[8:10]} {iso[5:7]} {iso[0:4]}" if iso else None

    number = mrz.document_number or ""
    m = re.fullmatch(r"(\d{8})(\d)([A-Z0-9]{2})(\d)", number)
    doc = f"{m[1]} {m[2]} {m[3]}{m[4]}" if m else (number or None)
    civil = number[:8] if re.match(r"\d{8}", number) else None
    return {
        "surname": (mrz.surname, False),
        "given_names": (mrz.given_names, False),
        "sex": (mrz.sex, False),
        "nationality": (mrz.nationality, False),
        "birth_date": (dmy(mrz.birth_date), mrz.birth_date_valid),
        "expiry_date": (dmy(mrz.expiry_date), mrz.expiry_date_valid),
        "document_number": (doc, mrz.document_number_valid),
        "civil_id": (civil, mrz.document_number_valid),
    }


def mrz_ids(ocr: OCRResult, mrz: MRZResult) -> tuple[list[str], float]:
    ids, confidences = [], []
    for obs in ocr.observations:
        if re.sub(r"\s", "", obs.text.upper()) in mrz.lines:
            ids.append(obs.id)
            confidences.append(obs.confidence)
    return ids, (min(confidences) if confidences else 0.9)


# -- comparison ---------------------------------------------------------------------


def _name_variants(mrz_name: str) -> list[str]:
    """RapidOCR reads the «<» filler as «K» now and then: try both."""
    ks = [i for i, c in enumerate(mrz_name) if c == "K"][:6]
    out = []
    for n in range(len(ks) + 1):
        for chosen in itertools.combinations(ks, n):
            out.append("".join(" " if i in chosen else c for i, c in enumerate(mrz_name)))
    return out


def _respace(viz: str, spaced: str) -> str:
    """Put the MRZ's word breaks back into a VIZ name whose spaces OCR dropped
    («BarrosFreitas» + «BARROS FREITAS» → «Barros Freitas»)."""
    breaks, pos = set(), 0
    for word in spaced.split():
        pos += len(compact(word))
        breaks.add(pos)
    out, pos = [], 0
    for c in viz:
        if c.isspace():
            continue
        if compact(c):
            if pos in breaks and pos and out and out[-1] != " ":
                out.append(" ")
            pos += 1
        out.append(c)
    return "".join(out)


def same(card: CardField, viz: str, mrz: str) -> tuple[bool, str]:
    """(agree, the value to keep)."""
    if card.compare == "date":
        return parse_date(viz) == parse_date(mrz), viz
    if card.compare == "code":
        return compact(viz) == compact(mrz), viz
    if card.compare == "name":
        for variant in _name_variants(mrz):
            if compact(viz) == compact(variant):
                return True, viz if " " in viz.strip() else _respace(viz, variant)
        return False, viz
    return plain(viz) == plain(mrz), viz
