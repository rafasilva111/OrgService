"""Certidão permanente do registo predial.

A header (conservatória on the left; freguesia and «<descrição>/<data>» on the
right), then the descrição (``LABEL: value``), then the inscrições, each one
opened by «AP. <n.º> de <data> - <facto>». The first inscrição is usually the
loteamento; the aquisição comes after it and repeats the conservatória.
"""

from __future__ import annotations

import re

from ocr_service.layout import Parsed
from ocr_service.rules.base import (
    DocumentRules,
    Rule,
    area,
    date,
    digits,
    number,
    strip_prefix,
)

HEAD, BODY = "cabecalho", "corpo"

SECTIONS = (
    (HEAD, ()),
    (BODY, ("DESCRIÇÕES - AVERBAMENTOS - ANOTAÇÕES",)),
)

# «AP. 5176 de 2018/11/30 19:56:45 UTC - Aquisição»
_AP = re.compile(
    r"(\d+)\s*DE\s*(\d{4}/\d{2}/\d{2})(?:\s*(\d{2}:\d{2}:\d{2})\s*UTC)?\s*[-–]\s*(.+)", re.I
)


def _ap_number(value: str) -> Parsed:
    m = _AP.search(value)
    return (f"{m[1]} de {m[2]}", True) if m else ((value, False) if value else None)


def _ap_fact(value: str) -> Parsed:
    m = _AP.search(value)
    return (m[4].strip(), True) if m else None


def _alvara_number(value: str) -> Parsed:
    m = re.search(r"(\d+\s*/\s*\d{2,4})", value)
    return (m[1].replace(" ", ""), True) if m else ((value, False) if value else None)


def _alvara_date(value: str) -> Parsed:
    m = re.search(r"\d+\s*/\s*\d{2,4}\s*DE\s*(\S+?)\.?$", value, re.I)
    return (m[1], True) if m else None


def _of(value: str) -> Parsed:
    """«de Oeiras» → «Oeiras»."""
    return strip_prefix("de")(value)


RULES = DocumentRules(
    code="certidao_predial",
    sections=SECTIONS,
    rules=(
        # Cabeçalho
        Rule(
            "conservatoria_registo_predial", ("CONSERVATÓRIA DO REGISTO PREDIAL",), HEAD, parse=_of
        ),
        Rule("freguesia", ("FREGUESIA",), HEAD),
        Rule("codigo_certidao", section=HEAD, pattern=r"(?<![\d/])(\d{1,6}/\d{8})(?![\d/])"),
        Rule("tipo_certidao", section=HEAD, pattern=r"(CERTIDAO\s*PERMANENTE)"),
        Rule(
            "codigo_acesso",
            ("CÓDIGO DE ACESSO",),
            HEAD,
            pattern=r"([A-Z0-9]{2}-\d{4}-\d{5}-\d{6}-\d{6})",
            parse=lambda v: (
                (m[0], True)
                if (m := re.search(r"[A-Z0-9]{2}-\d{4}-\d{5}-\d{6}-\d{6}", v.upper()))
                else (v, False)
            ),
        ),
        # Descrição do prédio
        Rule("tipo_predio", section=BODY, pattern=r"^\s*(URBANO|RUSTICO|MISTO)\b"),
        Rule("denominacao", ("DENOMINAÇÃO",), BODY),
        Rule("situado_em", ("SITUADO EM",), BODY, below="none"),
        # «Rua F» on the line under «SITUADO EM: Fábrica da Pólvora».
        Rule("rua", section=BODY, pattern=r"SITUADO\s*EM", pattern_next=True),
        Rule("area_total", ("ÁREA TOTAL",), BODY, parse=area),
        Rule("area_coberta", ("ÁREA COBERTA",), BODY, parse=area),
        Rule("area_descoberta", ("ÁREA DESCOBERTA",), BODY, parse=area),
        Rule("matriz_numero", ("MATRIZ Nº", "MATRIZ N"), BODY, parse=number),
        Rule("composicao", ("COMPOSIÇÃO E CONFRONTAÇÕES", "COMPOSIÇÃO"), BODY, multiline=True),
        Rule("confrontacao_norte", ("NORTE",), BODY),
        Rule("confrontacao_sul", ("SUL",), BODY),
        Rule("confrontacao_nascente", ("NASCENTE",), BODY),
        Rule("confrontacao_poente", ("POENTE",), BODY),
        Rule("desanexado_numero", ("DESANEXADO DO N",), BODY),
        # Inscrição (loteamento): the first «AP.»
        Rule("inscricao_ap", ("AP",), BODY, parse=_ap_number),
        Rule("inscricao_tipo", ("AP",), BODY, parse=_ap_fact),
        Rule(
            "alvara_loteamento_numero",
            ("ALVARÁ DE LOTEAMENTO N", "ALVARÁ DE LOTEAMENTO"),
            BODY,
            parse=_alvara_number,
        ),
        Rule(
            "alvara_loteamento_data",
            ("ALVARÁ DE LOTEAMENTO N", "ALVARÁ DE LOTEAMENTO"),
            BODY,
            parse=_alvara_date,
        ),
        Rule("condicoes_fixadas", ("CONDIÇÕES FIXADAS",), BODY, multiline=True),
        Rule("responsavel_cargo", section=BODY, pattern=r"^\s*O\s*\(A\)\s*(.+)$"),
        Rule("responsavel_registo", section=BODY, pattern=r"^\s*O\s*\(A\)", pattern_next=True),
        # Inscrição de aquisição: the second «AP.», after the conservatória again
        Rule(
            "conservatoria_registo_aquisicao",
            ("CONSERVATÓRIA DO REGISTO PREDIAL",),
            BODY,
            parse=_of,
        ),
        Rule("aquisicao_ap", ("AP",), BODY, occurrence=1, parse=_ap_number),
        Rule("aquisicao_tipo", ("AP",), BODY, occurrence=1, parse=_ap_fact),
        Rule("data_registo_sistema", ("REGISTADO NO SISTEMA EM",), BODY),
        Rule("causa", ("CAUSA",), BODY),
        Rule("sujeito_ativo_nome", ("SUJEITO(S) ATIVO(S)", "SUJEITO(S) ACTIVO(S)"), BODY),
        Rule("sujeito_ativo_nif", ("NIF",), BODY, parse=digits(9)),
        Rule("sujeito_ativo_nacionalidade", ("NACIONALIDADE",), BODY),
        Rule("sujeito_ativo_morada", ("MORADA",), BODY),
        Rule("sujeito_ativo_localidade", ("LOCALIDADE",), BODY),
        Rule("sujeito_passivo_nome", ("SUJEITO(S) PASSIVO(S)",), BODY),
        Rule("sujeito_passivo_nipc", ("NIPC",), BODY, parse=digits(9)),
        # Rodapé
        Rule("registos_pendentes", ("REGISTOS PENDENTES",), BODY),
        Rule("data_disponibilizacao_certidao", ("DISPONIBILIZADA EM",), BODY, parse=date),
        # «… disponibilizada em 19-09-2019 e válida até 31-03-2021»: the second date.
        Rule(
            "data_validade_certidao",
            ("VÁLIDA ATÉ",),
            BODY,
            parse=date,
            pattern=r"\d{2}-\d{2}-\d{4}\D+\d?(\d{2}-\d{2}-\d{4})",
        ),
    ),
)
