"""file_writer_service: filters, writing a .docx template, reading its Jinja source."""

import io
import zipfile

import pytest
from docx import Document
from docx.shared import Pt

from file_writer_service import (
    Missing,
    Value,
    por_extenso,
    template_lines,
    template_source,
    template_variables,
    write_docx,
)
from file_writer_service.__main__ import main
from file_writer_service.filters import (
    data,
    data_extenso,
    montante,
    nacionalidade,
    numero_descricao,
    ou,
)


def template(*paragraphs: str, header: str = "") -> bytes:
    """A .docx whose paragraphs are the given texts, in Verdana 8 pt."""
    doc = Document()
    if header:
        doc.sections[0].header.paragraphs[0].text = header
    for text in paragraphs:
        run = doc.add_paragraph().add_run(text)
        run.font.name, run.font.size = "Verdana", Pt(8)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def text_of(content: bytes) -> list[str]:
    return [p.text for p in Document(io.BytesIO(content)).paragraphs]


# -- filters -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "n, words",
    [
        (0, "zero"),
        (1, "um"),
        (15, "quinze"),
        (21, "vinte e um"),
        (100, "cem"),
        (101, "cento e um"),
        (1000, "mil"),
        (1500, "mil e quinhentos"),
        (1520, "mil quinhentos e vinte"),
        (80970, "oitenta mil novecentos e setenta"),
        (185000, "cento e oitenta e cinco mil"),
        (1_000_000, "um milhão"),
        (2_000_001, "dois milhões e um"),
        (2_350_000, "dois milhões trezentos e cinquenta mil"),
    ],
)
def test_por_extenso(n, words):
    assert por_extenso(n) == words


def test_filters_keep_the_path_and_pass_missing_through():
    v = Value("185000", "escritura.valor")
    assert montante(v) == "185.000,00 (cento e oitenta e cinco mil)"
    assert montante(v).path == "escritura.valor"
    assert montante(Value("€80.970,00", "x")) == "80.970,00 (oitenta mil novecentos e setenta)"
    assert montante(Value("10,50", "x")) == "10,50 (dez euros e cinquenta cêntimos)"
    assert data_extenso(Value("2000-12-12", "x")) == "12 de dezembro de 2000"
    assert data(Value("01 04 2034", "x")) == "01/04/2034"  # as the CC prints it
    assert data(Value("2018/11/30", "x")) == "30/11/2018"
    assert numero_descricao(Value("3084/20011111", "x")) == "3084"
    assert nacionalidade(Value("PRT", "x")) == "portuguesa"
    missing = Missing("imovel.caderneta_predial.concelho")
    assert montante(missing) is missing and not missing and str(missing) == "…"
    assert missing.deeper.path == "imovel.caderneta_predial.concelho.deeper"


def test_ou_takes_the_first_value_and_names_both_when_neither():
    assert ou(Value("A", "a"), Value("B", "b")) == "A"
    assert ou(Missing("a"), Value("B", "b")) == "B"
    assert ou(Missing("a"), Missing("b")).path == "a | b"


# -- writing ------------------------------------------------------------------------------


def test_write_fills_values_and_reports_what_is_missing():
    tpl = template(
        "Pelo preço de {{ escritura.valor|montante }} euros.",
        "Fração {{ imovel.fracao }}, artigo {{ imovel.artigo|ou(imovel.matriz) }}.",
        "Em {{ escritura.data|data_extenso }}.",
    )
    context = {
        "escritura": {
            "valor": Value("185000", "escritura.valor"),
            "data": Missing("escritura.data"),
        },
        "imovel": {"fracao": Value("M", "imovel.fracao")},
    }
    written = write_docx(tpl, context)
    assert text_of(written.content) == [
        "Pelo preço de 185.000,00 (cento e oitenta e cinco mil) euros.",
        "Fração M, artigo ….",
        "Em ….",
    ]
    assert written.filled == ["escritura.valor", "imovel.fracao"]
    # A name the context lacks altogether is missing too, with its whole path.
    assert written.missing == ["escritura.data", "imovel.artigo | imovel.matriz"]


def test_missing_values_are_highlighted_and_keep_the_formatting():
    written = write_docx(
        template("Letra {{ a.b }} e {{ a.c }}."), {"a": {"b": Value("A & B <x>", "a.b")}}
    )
    paragraph = Document(io.BytesIO(written.content)).paragraphs[0]
    assert paragraph.text == "Letra A & B <x> e …."  # escaped, not broken XML
    marked = [r for r in paragraph.runs if r.font.highlight_color is not None]
    assert [r.text for r in marked] == ["…"]
    assert {(r.font.name, r.font.size) for r in paragraph.runs} == {("Verdana", Pt(8))}


def test_the_package_stays_valid_for_word():
    written = write_docx(template("{{ x }}"), {})
    with zipfile.ZipFile(io.BytesIO(written.content)) as z:
        assert z.testzip() is None
        assert z.namelist().count("docProps/core.xml") == 1


def test_template_from_a_path(tmp_path):
    path = tmp_path / "t.docx"
    path.write_bytes(template("{{ a }}"))
    assert text_of(write_docx(path, {"a": Value("ok", "a")}).content) == ["ok"]


# -- reading the source -------------------------------------------------------------------


def test_template_source_and_variables():
    tpl = template(
        "Pelo preço de {{ escritura.valor|montante }} euros,",
        "",
        "artigo {{ imovel.artigo|ou(imovel.certidao.matriz) }}.",
        header="Ref. {{ pedido.numero }}",
    )
    lines = template_lines(tpl)
    assert [line.part for line in lines][0] == "header"
    assert "Pelo preço de {{ escritura.valor|montante }} euros," in template_source(tpl)
    assert lines[-1].segments() == [
        ("artigo ", False),
        ("{{ imovel.artigo|ou(imovel.certidao.matriz) }}", True),
        (".", False),
    ]
    assert template_variables(tpl) == [
        "pedido.numero",
        "escritura.valor",
        "imovel.artigo",
        "imovel.certidao.matriz",
    ]


def test_command_line_prints_the_source(tmp_path, capsys):
    path = tmp_path / "t.docx"
    path.write_bytes(template("Olá {{ a.b }}"))
    main([str(path)])
    assert "Olá {{ a.b }}" in capsys.readouterr().out
    main(["--variables", str(path)])
    assert capsys.readouterr().out.strip() == "a.b"


# -- the templates shipped ----------------------------------------------------------------


def test_minuta_is_shipped_and_reads_back_as_jinja():
    from file_writer_service import template_codes, template_path

    assert "minuta_compra_venda" in template_codes()
    path = template_path("minuta_compra_venda")
    source = template_source(path)
    assert "CONTRATO DE COMPRA E VENDA" in source and "TERMO DE AUTENTICAÇÃO" in source
    assert "{{ escritura.valor|montante }}" in source
    assert "imovel.caderneta_predial.artigo_matricial" in template_variables(path)
    with pytest.raises(FileNotFoundError):
        template_path("../etc/passwd")


# -- previewing a written document -------------------------------------------------------


def test_preview_keeps_the_text_marks_what_is_missing_and_escapes():
    from file_writer_service import docx_to_html

    tpl = template("Letra {{ a.b }} e {{ a.c }}.", header="Ref. 1/2011")
    written = write_docx(tpl, {"a": {"b": Value("A & <B>", "a.b")}})
    html = docx_to_html(written.content)
    assert '<header class="doc-header">' in html and "Ref. 1/2011" in html
    assert "Letra A &amp; &lt;B&gt; e " in html  # escaped, never raw HTML
    assert '<mark class="to-complete">…</mark>' in html  # what is still to complete
    assert "<script" not in html
