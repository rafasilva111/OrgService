"""Caderneta predial urbana (Autoridade Tributária).

Printed as ``LABEL: value`` in boxed sections; a value is always on its label's
line (an empty box stays empty: the line below is never its value), except the
two that wrap to the next line. Several labels repeat (Distrito,
Concelho, Freguesia, Lote, Código Postal, Áreas…), so each field names its section.
The foot of each page repeats the reference ``<freguesia> - <NOME> - U - <artigo>
- <fração>``, which also gives the artigo when its box is empty.
"""

from __future__ import annotations

import re

from ocr_service.layout import Read
from ocr_service.rules.base import DocumentRules, Rule, area, date, money, number, year

ID, ORIGEM, LOC, CONF, DESC, AREAS, FRACAO, LOC_FR, ELEM, AREAS_FR, AVAL = (
    "identificacao",
    "origem",
    "localizacao",
    "confrontacoes",
    "descricao",
    "areas",
    "fracao",
    "localizacao_fracao",
    "elementos_fracao",
    "areas_fracao",
    "avaliacao",
)

SECTIONS = (
    ("cabecalho", ()),
    (ID, ("IDENTIFICAÇÃO DO PRÉDIO",)),
    (ORIGEM, ("TEVE ORIGEM NOS ARTIGOS",)),
    (LOC, ("LOCALIZAÇÃO DO PRÉDIO",)),
    (CONF, ("CONFRONTAÇÕES",)),
    (DESC, ("DESCRIÇÃO DO PRÉDIO",)),
    (AREAS, ("ÁREAS (em m²)", "ÁREAS (em m)")),
    (FRACAO, ("FRACÇÃO AUTÓNOMA", "FRAÇÃO AUTÓNOMA")),
    (LOC_FR, ("LOCALIZAÇÃO DA FRACÇÃO", "LOCALIZAÇÃO DA FRAÇÃO")),
    (ELEM, ("ELEMENTOS DA FRACÇÃO", "ELEMENTOS DA FRAÇÃO")),
    (AREAS_FR, ("ÁREAS (em m²)", "ÁREAS (em m)")),
    (AVAL, ("DADOS DE AVALIAÇÃO",)),
)

# «111517 - VENTEIRA - U - 1730 - M» at the foot of the page.
REFERENCE = r"(\d{6}\s*-\s*[A-Z][A-Z .'()-]*?\s*-\s*[URM]\s*-\s*\d+(?:\s*-\s*[A-Z]{1,3})?)\b"
ARTIGO_IN_REFERENCE = r"\d{6}\s*-\s*[A-Z][A-Z .'()-]*?\s*-\s*[URM]\s*-\s*(\d+)"

VPT_ORDER = ("vt", "vc", "a", "ca", "ci", "cq", "cv")


def _vpt(document, rule: Rule) -> Read | None:
    """Vt = Vc × A × Ca × Cl × Cq × Cv: the row of seven numbers under the
    formula's (mangled) headings, read left to right."""
    i = VPT_ORDER.index(rule.code)
    for line in document.lines_in(AVAL):
        numbers = [
            b
            for b in line.boxes
            if re.fullmatch(r"[\d.,\s]+", b.obs.text.strip()) and re.search(r"\d", b.obs.text)
        ]
        if len(numbers) == len(VPT_ORDER):
            box = numbers[i]
            value = box.obs.text.strip()
            return Read(value, round(box.obs.confidence, 3), [box.obs.id])
    return None


def _letter(value: str):
    m = re.match(r"\s*([A-Z]{1,3})\b", value.upper())
    return (m[1], True) if m else ((value, False) if value else None)


RULES = DocumentRules(
    code="caderneta_predial",
    sections=SECTIONS,
    default_below="none",
    rules=(
        Rule("servico_financas", ("SERVIÇO DE FINANÇAS",), "cabecalho"),
        # Identificação do prédio
        Rule("distrito", ("DISTRITO",), ID),
        Rule("concelho", ("CONCELHO",), ID),
        Rule("freguesia", ("FREGUESIA",), ID),
        Rule(
            "artigo_matricial", ("ARTIGO MATRICIAL",), ID, parse=number, pattern=ARTIGO_IN_REFERENCE
        ),
        Rule("nip", ("NIP",), ID, parse=number),
        Rule("crp", ("DESCRITO NA C.R.P. DE", "DESCRITO NA CRP DE"), ID),
        Rule("numero_registo", ("SOB O REGISTO N", "SOB O REGISTO Nº"), ID),
        # Teve origem nos artigos
        Rule("origem_distrito", ("DISTRITO",), ORIGEM),
        Rule("origem_concelho", ("CONCELHO",), ORIGEM),
        Rule("origem_freguesia", ("FREGUESIA",), ORIGEM),
        Rule("origem_tipo", ("TIPO",), ORIGEM, below="line"),
        Rule("origem_artigo", ("ARTIGO",), ORIGEM, parse=number),
        # Localização do prédio
        Rule("predio_rua", ("AV./RUA/PRAÇA",), LOC),
        Rule("predio_lote", ("LOTE",), LOC),
        Rule("predio_lugar", ("LUGAR",), LOC),
        Rule("predio_codigo_postal", ("CÓDIGO POSTAL",), LOC),
        # Confrontações
        Rule("confrontacao_norte", ("NORTE",), CONF),
        Rule("confrontacao_sul", ("SUL",), CONF),
        Rule("confrontacao_nascente", ("NASCENTE",), CONF),
        Rule("confrontacao_poente", ("POENTE",), CONF),
        # Descrição do prédio
        Rule("tipo_predio", ("TIPO DE PRÉDIO",), DESC),
        Rule("descricao_predio", ("DESCRIÇÃO",), DESC, multiline=True),
        Rule(
            "numero_pisos_artigo",
            ("Nº DE PISOS DO ARTIGO", "N DE PISOS DO ARTIGO"),
            DESC,
            parse=number,
        ),
        # Áreas do prédio
        Rule("area_total_terreno", ("ÁREA TOTAL DO TERRENO",), AREAS, parse=area),
        Rule("area_implantacao_edificio", ("ÁREA DE IMPLANTAÇÃO DO EDIFÍCIO",), AREAS, parse=area),
        Rule(
            "area_bruta_privativa_total",
            ("ÁREA BRUTA PRIVATIVA TOTAL",),
            AREAS,
            below="line",
            parse=area,
        ),
        Rule(
            "area_terreno_integrante_fraccoes",
            ("ÁREA DE TERRENO INTEGRANTE DAS FRACÇÕES", "ÁREA DE TERRENO INTEGRANTE DAS FRAÇÕES"),
            AREAS,
            parse=area,
        ),
        # Fracção autónoma (the heading carries the letter: «FRACÇÃO AUTÓNOMA: M»)
        Rule("fracao_autonoma", ("FRACÇÃO AUTÓNOMA", "FRAÇÃO AUTÓNOMA"), FRACAO, parse=_letter),
        # Localização da fracção
        Rule("fracao_rua", ("AV./RUA/PRAÇA",), LOC_FR),
        Rule("fracao_lote", ("LOTE",), LOC_FR),
        Rule("fracao_lugar", ("LUGAR",), LOC_FR),
        Rule("fracao_codigo_postal", ("CÓDIGO POSTAL",), LOC_FR),
        Rule("fracao_andar_divisao", ("ANDAR/DIVISÃO",), LOC_FR),
        # Elementos da fracção
        Rule("afectacao", ("AFECTAÇÃO", "AFETAÇÃO"), ELEM),
        Rule("tipologia_divisoes", ("TIPOLOGIA/DIVISÕES",), ELEM),
        Rule("permilagem", ("PERMILAGEM",), ELEM, parse=number),
        Rule(
            "numero_pisos_fracao",
            ("Nº DE PISOS DA FRACÇÃO", "N DE PISOS DA FRACCAO", "N DE PISOS DA FRAÇÃO"),
            ELEM,
            parse=number,
        ),
        # Áreas da fracção
        Rule("area_terreno_integrante", ("ÁREA DO TERRENO INTEGRANTE",), AREAS_FR, parse=area),
        Rule("area_bruta_privativa", ("ÁREA BRUTA PRIVATIVA",), AREAS_FR, parse=area),
        Rule("area_bruta_dependente", ("ÁREA BRUTA DEPENDENTE",), AREAS_FR, parse=area),
        # Dados de avaliação
        Rule("ano_inscricao_matriz", ("ANO DE INSCRIÇÃO NA MATRIZ",), AVAL, parse=year),
        Rule(
            "valor_patrimonial_actual",
            ("VALOR PATRIMONIAL ACTUAL (CIMI)", "VALOR PATRIMONIAL ATUAL (CIMI)"),
            AVAL,
            parse=money,
        ),
        Rule("ano_determinacao", ("DETERMINADO NO ANO",), AVAL, parse=year),
        Rule("tipo_coeficiente_localizacao", ("TIPO DE COEFICIENTE DE LOCALIZAÇÃO",), AVAL),
        Rule("coordenada_x", ("COORDENADA X",), AVAL),
        Rule("coordenada_y", ("COORDENADA Y",), AVAL),
        Rule("mod_1_imi_numero", ("MOD 1 DO IMI Nº", "MOD 1 DO IMI N", "MOD 1"), AVAL),
        Rule("data_entrega", ("ENTREGUE EM",), AVAL, parse=date),
        Rule("ficha_avaliacao_numero", ("FICHA DE AVALIAÇÃO Nº", "FICHA DE AVALIACAO N"), AVAL),
        Rule("data_avaliacao", ("AVALIADA EM",), AVAL, parse=date),
        *(Rule(code, section=AVAL, extract=_vpt) for code in VPT_ORDER),
        Rule("referencia_documento", pattern=REFERENCE),
    ),
)
