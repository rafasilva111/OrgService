"""Caderneta predial and certidão predial read by their own rules («Label: value»).

The fixtures are RapidOCR's output on two sample documents (one row per box:
x0 y0 x1 y1 confidence | text), kept with the OCR's own mistakes. The caderneta
sample has most of its values blanked out; those fields must stay empty. The
certidão is a low-resolution image: its values carry OCR typos. Personal data in
the certidão were replaced by invented values.
"""

from pathlib import Path

import pytest

from ocr_service.contracts import FieldStatus, OCRObservation, OCRResult
from ocr_service.layout import _edit_window, clean, locate
from ocr_service.reader import OCRFieldReader
from ocr_service.rules import REGISTRY, rules_for
from ocr_service.rules.base import label_key
from ocr_service.schemas import DocumentSchema, FieldSpec

FIXTURES = Path(__file__).parent / "fixtures"


def ocr_from(name: str) -> OCRResult:
    observations = []
    for i, row in enumerate((FIXTURES / name).read_text().splitlines(), start=1):
        coords, text = row.split(" | ", 1)
        x0, y0, x1, y1, conf = (float(v) for v in coords.split())
        observations.append(
            OCRObservation(
                id=f"ocr_{i:03d}",
                page=1,
                text=text,
                confidence=conf,
                bbox=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            )
        )
    return OCRResult(observations=observations)


def read(code: str):
    rules = rules_for(code)
    schema = DocumentSchema(
        code=code,
        fields=[FieldSpec(code=r.code, label=r.code.replace("_", " ")) for r in rules.rules],
    )
    viz, mrz, fields = OCRFieldReader().read(schema, ocr_from(f"{code}.txt"), None)
    return viz, mrz, {f.name: f.value for f in fields}


def test_caderneta_reads_every_printed_value():
    _viz, mrz, v = read("caderneta_predial")
    assert mrz.fields == []
    expected = {
        "servico_financas": "3131-AMADORA-1",
        "distrito": "11-LISBOA",
        "crp": "AMADORA",
        "origem_distrito": "11-LISBOA",  # same label, its own section
        "origem_concelho": "15-AMADORA",
        "origem_freguesia": "08-VENTEIRA(EXTINTA)",
        "origem_tipo": "URBANO",  # wrapped to the next line
        "tipo_predio": "Predio em Regime de Prop.Horiz",
        "numero_pisos_artigo": "7",
        "area_total_terreno": "815.2000 m²",
        "area_implantacao_edificio": "663.7000 m²",
        "area_bruta_privativa_total": "3.484.4250 m²",
        "area_terreno_integrante_fraccoes": "151.5000 m²",
        "fracao_autonoma": "M",
        "afectacao": "Habitacao",
        "permilagem": "65,5800",
        "numero_pisos_fracao": "1",
        "area_terreno_integrante": "0.0000 m²",  # second «ÁREAS (em m²)» section
        "area_bruta_privativa": "98.4000 m²",  # not «… privativa total»
        "area_bruta_dependente": "25,0000 m²",
        "ano_inscricao_matriz": "2007",
        "valor_patrimonial_actual": "€80.970,00",
        "ano_determinacao": "2018",
        "tipo_coeficiente_localizacao": "Habitacao",
        "data_entrega": "2018/03/06",
        "data_avaliacao": "2018/06/17",
        "vt": "80.970,00",
        "vc": "603.00",
        "ca": "1,00",
        "ci": "1,50",
        "cq": "1,000",
        "cv": "0.85",
        "artigo_matricial": "1730",  # its box is blank: from the reference
        "referencia_documento": "111517-VENTERA-U-1730-M",
    }
    assert {k: v[k] for k in expected} == expected


def test_caderneta_blank_boxes_stay_empty():
    """The sample blanks these out: the next line is never taken as their value."""
    _viz, _mrz, v = read("caderneta_predial")
    blank = [
        "concelho",
        "freguesia",
        "nip",
        "numero_registo",
        "origem_artigo",
        "predio_rua",
        "predio_lote",
        "predio_lugar",
        "predio_codigo_postal",
        "confrontacao_norte",
        "confrontacao_sul",
        "confrontacao_nascente",
        "confrontacao_poente",
        "fracao_rua",
        "fracao_lote",
        "fracao_lugar",
        "fracao_codigo_postal",
        "fracao_andar_divisao",
        "tipologia_divisoes",
        "coordenada_x",
        "coordenada_y",
        "mod_1_imi_numero",
        "ficha_avaliacao_numero",
    ]
    assert {k: v[k] for k in blank} == dict.fromkeys(blank)


def test_certidao_reads_header_description_and_inscriptions():
    _viz, _mrz, v = read("certidao_predial")
    expected = {
        "conservatoria_registo_predial": "Oeiras",
        "freguesia": "Barcarena",  # OCR: «Preguesia»
        "codigo_certidao": "3084/20011111",
        "tipo_certidao": "Certidao Permanente",
        "tipo_predio": "URBANO",
        "denominacao": "Lote 42",  # OCR: «DRNCMINACAO»
        "area_coberta": "126,68 m²",  # OCR: «ARBA CCBBRTA»
        "area_descoberta": "381,32 m²",
        "confrontacao_norte": "Rua F",  # four labels on one line
        "confrontacao_sul": "Lote 42",
        "confrontacao_nascente": "Via pedonal 2",
        "desanexado_numero": "1887 de Barcarens",
        "inscricao_ap": "19 de 2001/11/23",  # first «AP.»
        "inscricao_tipo": "Autorizacao de Loteamento",
        "alvara_loteamento_numero": "12/2001",
        "alvara_loteamento_data": "1/08",
        "responsavel_cargo": "Ajudante.por delegacko",
        "responsavel_registo": "Maria Exemplo dos Santos",
        "conservatoria_registo_aquisicao": "Oeiras",
        "aquisicao_ap": "5176 de 2018/11/30",  # second «AP.»
        "data_registo_sistema": "2018/11/30 19:58:45 UTC",
        "sujeito_ativo_nome": "Ana Exemplo",  # under its label
        "sujeito_ativo_nacionalidade": "PORTUGUESA",
        "sujeito_ativo_morada": "Rua do Exemplo,1-2308,Lisboa",  # «Morada:», not «Moradia»
        "sujeito_ativo_localidade": "Portugal",
        "data_disponibilizacao_certidao": "19-09-2019",
        "data_validade_certidao": "31-03-2021",
    }
    assert {k: v[k] for k in expected} == expected
    assert v["composicao"].startswith("Moradia unifamiliar")
    assert v["condicoes_fixadas"].endswith("constantes da planta")  # three lines, no more


def test_short_numbers_are_kept_but_flagged():
    viz, _mrz, v = read("certidao_predial")
    assert v["sujeito_ativo_nif"] == "1234567"  # 7 digits on the sample: not a NIF
    assert "the value has not the expected form" in viz.get("sujeito_ativo_nif").warnings


def test_field_without_rule_is_read_by_its_schema_label():
    schema = DocumentSchema(
        code="certidao_predial", fields=[FieldSpec(code="causa_do_registo", label="Causa")]
    )
    viz, _mrz, fields = OCRFieldReader().read(schema, ocr_from("certidao_predial.txt"), None)
    assert fields[0].value == "Conpra" and fields[0].status is FieldStatus.PARTIAL
    assert viz.get("causa_do_registo").evidence.region == "schema:causa_do_registo"


def test_unknown_document_type_is_read_generically():
    schema = DocumentSchema(
        code="licenca_de_utilizacao", fields=[FieldSpec(code="freguesia", label="Freguesia")]
    )
    _viz, _mrz, fields = OCRFieldReader().read(schema, ocr_from("certidao_predial.txt"), None)
    assert fields[0].value == "Barcarena"


@pytest.mark.parametrize("code", sorted(REGISTRY))
def test_rules_are_well_formed(code):
    rules = REGISTRY[code]
    codes = [r.code for r in rules.rules]
    assert len(codes) == len(set(codes)), "one rule per field"
    sections = {name for name, _heads in rules.sections}
    for rule in rules.rules:
        assert rule.section is None or rule.section in sections, rule.code
        assert rule.labels or rule.pattern or rule.extract, rule.code


def test_locate_prefers_the_longer_label_and_short_labels_need_a_boundary():
    labels = {
        "t": (label_key("TIPO"),),
        "tp": (label_key("TIPO DE PRÉDIO"),),
        "s": (label_key("SUL"),),
    }
    hits = locate("Tipo dePredlo: Prédio em Regime", labels)
    assert [h.key for h in hits] == ["tp"]
    assert locate("CONSULTA", labels) == []
    assert [h.key for h in locate("Norte:Rua F:Sul:Lote 42", labels)] == ["s"]


def test_edit_window_and_clean():
    assert _edit_window("XXPREGUESIABARCARENA", "FREGUESIA", 2)[:2] == (2, 11)
    assert _edit_window("COMPLETELYOTHER", "FREGUESIA", 2) is None
    assert clean(": 3131-AMADORA-1.") == "3131-AMADORA-1"
    assert clean("º 12/2001", after_n=True) == "12/2001"
    assert clean("o 1887 de X", after_n=True) == "1887 de X"
