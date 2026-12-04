"""OCR-only reader: schema fields matched to the Cartão de Cidadão's printed
labels and to its MRZ, no AI. The observations reproduce RapidOCR's output on a
real card (mangled labels, dropped spaces, glued columns); the values are invented."""

from datetime import date

import pytest

from ocr_service.contracts import Decision, FieldStatus, OCRObservation, OCRResult
from ocr_service.pipeline import ExtractionPipeline, extract
from ocr_service.reader import OCRFieldReader, card_field_for, label_score
from ocr_service.schemas import DocumentSchema, FieldSpec
from ocr_service.validators import cc_number_valid, mrz_check_digit, parse_mrz

CIVIL = "12345678"


def cc_number() -> str:
    """«12345678 9 ZZ d» with a valid civil check digit and final check digit."""
    for check in "0123456789":
        for last in "0123456789":
            if cc_number_valid(f"{CIVIL}{check}ZZ{last}"):
                return f"{CIVIL}{check}ZZ{last}"
    raise AssertionError


NUMBER = cc_number()  # 12 characters


def mrz(surname="SILVA<COSTA", given="ANA<MARIA", birth="900305", expiry="310101", sex="F"):
    """TD1 with the extended document number the CC uses (number goes on after a «<»)."""
    l1 = f"I<PRT{NUMBER[:9]}<{NUMBER[9:]}{mrz_check_digit(NUMBER)}".ljust(30, "<")
    l2 = f"{birth}{mrz_check_digit(birth)}{sex}{expiry}{mrz_check_digit(expiry)}PRT".ljust(29, "<")
    l2 += str(mrz_check_digit(l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29]))
    l3 = f"{surname}<<{given}".ljust(30, "<")
    return [l1, l2, l3]


def card(**over):
    """(text, x0, y0, x1, y1) as RapidOCR returned them on the sample card."""
    m = over.pop("mrz", mrz())
    rows = [
        ("CARTAO DE CIDADAO", 161, 68, 377, 90),
        ("ARELIDOISI/SURNAME", 461, 91, 618, 116),
        (over.get("surname", "SilvaCosta"), 462, 114, 617, 143),
        ("HONESGIVENNAME", 461, 203, 616, 229),
        (over.get("given", "Ana Maria"), 465, 228, 605, 255),
        ("SEXOI", 461, 293, 505, 311),
        ("ALTURA", 502, 292, 564, 312),
        ("NACIONALIDADE", 582, 292, 696, 312),
        ("DATADENASCIMENTO", 724, 291, 874, 311),
        ("HEIGHT", 506, 308, 561, 326),
        ("NATIONALITY.", 583, 307, 676, 327),
        ("DATEOFBIRTN", 725, 307, 827, 327),
        ("F1.72", 462, 327, 561, 354),  # sex + height glued
        ("PRT", 588, 327, 635, 352),
        (over.get("birth", "05031990"), 729, 326, 845, 352),
        ("NDOCUIENTO/DOCUMENTNs", 459, 357, 684, 381),
        ("DATADE VALIDADE", 724, 355, 854, 380),
        ("NIDCIVIL/CIVILIDNo.", 461, 371, 633, 394),
        ("EXPIRY OATE", 727, 374, 816, 391),
        (NUMBER + "01012031", 468, 392, 857, 420),  # number + expiry glued
        ("FILIACAO/ PARENTS", 346, 601, 487, 620),
        ("Joao Silva*Maria", 348, 620, 784, 649),
        ("da Costa", 348, 647, 612, 674),
        ("N.IDENTIFICACAOFISCAL", 345, 765, 527, 785),
        ("N.SEGURANCA SOCIAL", 545, 763, 708, 784),
        ("N.UTENTE SAUDE", 749, 764, 880, 784),
        ("TAXID", 347, 781, 395, 799),
        ("SOCIAL SECURITYID", 548, 781, 688, 798),
        ("HEALTHID", 748, 777, 827, 799),
        (over.get("nif", "123456789"), 349, 798, 500, 825),
        ("12345678901", 544, 795, 733, 824),
        ("123456789", 760, 796, 912, 822),
        (m[0], 170, 888, 915, 926),
        (m[1], 170, 930, 915, 967),
        (m[2], 169, 975, 917, 1011),
    ]
    return OCRResult(
        observations=[
            OCRObservation(
                id=f"ocr_{i:03d}",
                page=1,
                text=t,
                confidence=0.95,
                bbox=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            )
            for i, (t, x0, y0, x1, y1) in enumerate(rows, start=1)
        ]
    )


CC_FIELDS = [
    ("apelidos", "Apelido(s)", ""),
    ("nomes", "Nome(s)", ""),
    ("sexo", "Sexo", ""),
    ("altura", "Altura", ""),
    ("nacionalidade", "Nacionalidade", ""),
    ("data_nascimento", "Data de nascimento", "mrz_date"),
    ("n_identificacao", "N.º do documento", "pt_cc_number"),
    ("validade", "Validade", "mrz_date"),
    ("n_id_civil", "N.º de Identificação Civil", ""),
    ("filiacao", "Filiação", ""),
    ("nif", "N.º de Identificação Fiscal (NIF)", "nif"),
    ("niss", "N.º de Segurança Social", ""),
    ("n_utente_saude", "N.º de Utente de Saúde", ""),
]


@pytest.fixture
def schema():
    return DocumentSchema(
        code="documento_identificacao",
        fields=[FieldSpec(code=c, label=lbl, validator=v) for c, lbl, v in CC_FIELDS],
    )


def read(schema, ocr):
    from ocr_service.decision import DecisionEngine

    m = parse_mrz(ocr.text, today=date(2026, 11, 19))
    viz, mrz_reading, fields = OCRFieldReader().read(schema, ocr, m)
    DecisionEngine().decide(schema, fields, m)
    return viz, mrz_reading, {f.name: f for f in fields}


def test_reads_every_cc_field(schema):
    _viz, _mrz, f = read(schema, card())
    values = {k: v.value for k, v in f.items()}
    assert (
        values
        == {
            "apelidos": "Silva Costa",  # spaces restored from the MRZ
            "nomes": "Ana Maria",
            "sexo": "F",
            "altura": "1,72",
            "nacionalidade": "PRT",
            "data_nascimento": "05 03 1990",
            "n_identificacao": f"{NUMBER[:8]} {NUMBER[8]} {NUMBER[9:]}",
            "validade": "01 01 2031",
            "n_id_civil": CIVIL,  # 8 digits, without the check digit
            "filiacao": "Joao Silva * Maria da Costa",
            "nif": "123456789",
            "niss": "12345678901",
            "n_utente_saude": "123456789",
        }
    )
    for field in f.values():
        assert 0 < field.confidence <= 1


def test_decisions_and_confidence(schema):
    _viz, _mrz, f = read(schema, card())
    # Both readings agree and a check digit proves them.
    for code in ("data_nascimento", "validade", "n_identificacao"):
        assert f[code].status is FieldStatus.AGREEMENT
        assert f[code].decision is Decision.AUTO_ACCEPTED, f[code].reasons
        assert f[code].confidence > 0.99
    # Names agree with the MRZ but are never proven.
    assert f["apelidos"].status is FieldStatus.AGREEMENT
    assert f["apelidos"].decision is Decision.REVIEW_REQUIRED
    # The MRZ doesn't carry the NIF: one reading, checksum valid, still reviewed.
    assert f["nif"].status is FieldStatus.PARTIAL and f["nif"].verified_by == "NIF checksum"
    assert "MRZ does not carry" in f["nif"].reconciler_note
    # Agreement raises the confidence above either reading alone.
    assert f["sexo"].confidence > 0.95


def test_mrz_filler_read_as_k_still_matches(schema):
    ocr = card(given="AnaMaria", mrz=mrz(given="ANAKMARIA"))
    _viz, _mrz, f = read(schema, ocr)
    assert f["nomes"].status is FieldStatus.AGREEMENT and f["nomes"].value == "Ana Maria"


def test_conflict_with_mrz_keeps_no_value(schema):
    _viz, _mrz, f = read(schema, card(birth="06031990"))
    assert f["data_nascimento"].status is FieldStatus.CONFLICT
    assert f["data_nascimento"].value is None and f["data_nascimento"].confidence is None
    assert set(f["data_nascimento"].candidates) == {"06 03 1990", "05 03 1990"}


def test_bad_nif_checksum_halves_confidence(schema):
    _viz, _mrz, f = read(schema, card(nif="123456780"))
    assert f["nif"].validation_errors and f["nif"].confidence < 0.5


def test_other_documents_never_use_the_cc_fields():
    # «Sujeito ativo: nacionalidade» contains the CC's NACIONALIDADE label.
    schema = DocumentSchema(
        code="certidao_predial",
        fields=[
            FieldSpec(code="sujeito_ativo_nacionalidade", label="Sujeito ativo: nacionalidade"),
            FieldSpec(code="nif", label="NIF"),
        ],
    )
    assert card_field_for(schema.fields[0]).key == "nationality"  # the label alone would match
    viz, mrz_reading, f = read(schema, card())
    # Read by the certidão's own rules, or by the schema label: never by the CC's.
    region = viz.get("sujeito_ativo_nacionalidade").evidence.region
    assert region == "certidao_predial:sujeito_ativo_nacionalidade"
    assert viz.get("nif").evidence.region == "schema:nif"
    assert mrz_reading.fields == []
    assert all(x.reconciler_note for x in f.values())  # one reading only


def test_schema_fields_matched_by_label_or_read_generically():
    schema = DocumentSchema(
        code="documento_identificacao",
        fields=[
            FieldSpec(code="apelido_do_titular", label="Surname"),
            FieldSpec(code="contribuinte", label="Número de Identificação Fiscal"),
            FieldSpec(code="titulo", label="Cartão de Cidadão"),  # not a CC field: its own label
        ],
    )
    assert card_field_for(schema.fields[0]).key == "surname"
    assert card_field_for(schema.fields[1]).key == "nif"
    assert card_field_for(schema.fields[2]) is None
    viz, _mrz, f = read(schema, card())
    assert f["apelido_do_titular"].value == "Silva Costa"
    assert f["contribuinte"].value == "123456789"
    assert viz.get("titulo").evidence.region == "schema:titulo"


def test_label_score_tolerates_ocr_noise():
    assert label_score("DATEOFBIRTN", "DATEOFBIRTH") >= 0.8
    assert label_score("SEXOI", "SEXO") == 1.0
    assert label_score("SEXTON", "SEXO") == 0.0


def test_no_mrz_leaves_one_reading(schema):
    ocr = card()
    ocr.observations = ocr.observations[:-3]
    _viz, mrz_reading, f = read(schema, ocr)
    assert mrz_reading.error
    assert f["data_nascimento"].status is FieldStatus.PARTIAL
    assert f["data_nascimento"].decision is Decision.REVIEW_REQUIRED


def test_pipeline_runs_every_stage(schema, png_bytes):
    class OCR:
        def extract(self, images):
            return card()

    report = ExtractionPipeline(ocr=OCR()).run(png_bytes, "cc.png", schema)
    assert report.model == "ocr-rules" and report.mrz_extraction is not None
    assert [t.stage.value for t in report.timings] == [
        "preprocess",
        "ocr",
        "field_reader",
        "decision",
    ]
    assert {f.name for f in report.fields} == {c for c, _l, _v in CC_FIELDS}


def test_extract_returns_the_report_as_json(png_bytes, monkeypatch):
    from ocr_service import pipeline

    class OCR:
        def extract(self, images):
            return card()

    monkeypatch.setattr(pipeline, "OCRExtractor", OCR)
    schema = {
        "code": "documento_identificacao",
        "fields": [{"code": "nif", "label": "NIF", "validator": "nif"}],
    }
    report = extract(png_bytes, "cc.png", schema)
    assert report["fields"][0]["value"] == "123456789"
    assert report["fields"][0]["confidence"] > 0.9
    assert report["mrz"]["document_number_valid"] is True


def test_mrz_extended_document_number():
    m = parse_mrz("\n".join(mrz()), today=date(2026, 11, 19))
    assert m.document_number == NUMBER and m.document_number_valid
    assert m.surname == "SILVA COSTA" and m.given_names == "ANA MARIA" and m.sex == "F"
