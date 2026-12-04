"""Jinja filters for Portuguese documents.

Every filter keeps a missing value missing and keeps a value's path, so the
writer can still report it.

- ``data``: a date as DD/MM/AAAA («01 04 2034», «2018/11/30» → «30/11/2018»);
- ``data_extenso``: «2000-12-12» → «12 de dezembro de 2000»;
- ``montante``: an amount with its words, «€80.970,00» → «80.970,00 (oitenta mil
  novecentos e setenta)»;
- ``nacionalidade``: an ICAO code as written in a deed, «PRT» → «portuguesa»;
- ``numero_descricao``: «3084/20011111» → «3084»;
- ``ou``: ``a|ou(b)`` is ``b`` when ``a`` has no value (both named when neither has).
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from file_writer_service.values import Missing, Value, is_missing, path_of

MONTHS = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


def parse_date(text: str) -> date | None:
    """A date written ``AAAA-MM-DD``/``AAAA/MM/DD`` or ``DD-MM-AAAA``/``DD MM AAAA``."""
    text = text.strip()
    for rx, order in (
        (r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", "ymd"),
        (r"(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4})", "dmy"),
    ):
        m = re.search(rx, text)
        if m:
            a, b, c = (int(g) for g in m.groups())
            y, mo, d = (a, b, c) if order == "ymd" else (c, b, a)
            try:
                return date(y, mo, d)
            except ValueError:
                return None
    return None


def _passthrough(fn):
    """A filter keeps a missing value missing, and keeps a value's path."""

    def wrapped(value, *args):
        if is_missing(value):
            return value if isinstance(value, Missing) else Missing(path_of(value))
        out = fn(str(value), *args)
        if out is None:
            return Missing(path_of(value))
        return Value(out, path_of(value))

    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    return wrapped


@_passthrough
def data(text: str) -> str | None:
    d = parse_date(text)
    return d.strftime("%d/%m/%Y") if d else text


@_passthrough
def data_extenso(text: str) -> str | None:
    d = parse_date(text)
    return f"{d.day} de {MONTHS[d.month - 1]} de {d.year}" if d else text


UNITS = (
    "zero",
    "um",
    "dois",
    "três",
    "quatro",
    "cinco",
    "seis",
    "sete",
    "oito",
    "nove",
    "dez",
    "onze",
    "doze",
    "treze",
    "catorze",
    "quinze",
    "dezasseis",
    "dezassete",
    "dezoito",
    "dezanove",
)
TENS = (
    "",
    "",
    "vinte",
    "trinta",
    "quarenta",
    "cinquenta",
    "sessenta",
    "setenta",
    "oitenta",
    "noventa",
)
HUNDREDS = (
    "",
    "cento",
    "duzentos",
    "trezentos",
    "quatrocentos",
    "quinhentos",
    "seiscentos",
    "setecentos",
    "oitocentos",
    "novecentos",
)


def _below_1000(n: int) -> str:
    if n == 100:
        return "cem"
    h, r = divmod(n, 100)
    parts = [HUNDREDS[h]] if h else []
    if r:
        if r < 20:
            parts.append(UNITS[r])
        else:
            t, u = divmod(r, 10)
            parts.append(TENS[t] + (f" e {UNITS[u]}" if u else ""))
    return " e ".join(parts)


def por_extenso(n: int) -> str:
    """An integer in Portuguese words (PT-PT): 80970 → «oitenta mil novecentos e setenta»."""
    if n == 0:
        return "zero"
    groups = []  # (value, words), largest first
    millions, rest = divmod(n, 1_000_000)
    thousands, units = divmod(rest, 1000)
    if millions:
        groups.append(
            (millions, "um milhão" if millions == 1 else f"{por_extenso(millions)} milhões")
        )
    if thousands:
        groups.append((thousands, "mil" if thousands == 1 else f"{_below_1000(thousands)} mil"))
    if units:
        groups.append((units, _below_1000(units)))
    out = groups[0][1]
    for value, words in groups[1:]:
        # «mil e quinhentos», «mil quinhentos e vinte», «dois milhões e um»
        out += (" e " if value < 100 or value % 100 == 0 else " ") + words
    return out


def parse_amount(text: str) -> Decimal | None:
    """«€80.970,00», «185000», «10.5» → a Decimal."""
    raw = re.sub(r"[^\d,.]", "", text)
    if not raw:
        return None
    if "," in raw:  # 80.970,00
        raw = raw.replace(".", "").replace(",", ".")
    elif raw.count(".") > 1:  # 80.970.000
        raw = raw.replace(".", "")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


@_passthrough
def montante(text: str) -> str | None:
    amount = parse_amount(text)
    if amount is None:
        return text
    euros = int(amount)
    cents = int((amount - euros) * 100)
    figure = f"{euros:,}".replace(",", ".") + f",{cents:02d}"
    words = por_extenso(euros)
    if cents:
        words += f" euros e {por_extenso(cents)} cêntimos"
    return f"{figure} ({words})"


#: ICAO nationality codes on the Cartão de Cidadão → as written in a deed.
NATIONALITIES = {
    "PRT": "portuguesa",
    "BRA": "brasileira",
    "ESP": "espanhola",
    "FRA": "francesa",
    "GBR": "britânica",
    "DEU": "alemã",
    "ITA": "italiana",
    "AGO": "angolana",
    "CPV": "cabo-verdiana",
    "MOZ": "moçambicana",
    "CHN": "chinesa",
    "UKR": "ucraniana",
    "USA": "norte-americana",
}


@_passthrough
def nacionalidade(text: str) -> str | None:
    return NATIONALITIES.get(text.strip().upper(), text)


@_passthrough
def numero_descricao(text: str) -> str | None:
    m = re.match(r"\s*(\d+)\s*/", text)
    return m[1] if m else text


def ou(value, fallback):
    """``a|ou(b)``: ``b`` when ``a`` has no value; both named when neither has."""
    if not is_missing(value):
        return value
    if is_missing(fallback):
        return Missing(f"{path_of(value)} | {path_of(fallback)}")
    return fallback


FILTERS = {
    "ou": ou,
    "data": data,
    "data_extenso": data_extenso,
    "montante": montante,
    "nacionalidade": nacionalidade,
    "numero_descricao": numero_descricao,
}
