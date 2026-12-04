import sys

import pytest
from conftest import needs

from file_reader_service import CorruptedFile, EncryptedFile, FileReader, Limits, MissingDependency


@needs["fitz"]
def test_pdf_pages_text_and_metadata(make_pdf):
    result = FileReader.read(make_pdf())
    assert result.format == "pdf" and result.metadata["page_count"] == 2
    assert [p.number for p in result.pages] == [1, 2]
    assert "Hello PDF page one" in result.pages[0].text
    assert "Second page text" in result.content
    assert result.metadata["title"] == "Sample title"
    assert result.metadata["scanned_pages"] == []


@needs["fitz"]
def test_pdf_scanned_pages_and_page_limit(make_pdf):
    result = FileReader.read(make_pdf(pages=("text here long enough to count", "", "x")),
                             limits=Limits(max_pages=2))
    assert len(result.pages) == 2 and result.warnings
    assert result.metadata["scanned_pages"] == [2]


@needs["fitz"]
def test_pdf_ocr_without_rapidocr_says_so(make_pdf, monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)  # as if not installed
    with pytest.raises(MissingDependency, match="rapidocr"):
        FileReader.read(make_pdf(pages=("",)), ocr=True)


@needs["fitz"]
def test_pdf_truncated_or_encrypted(tmp_path, make_pdf):
    data = make_pdf().read_bytes()
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(data[:40])
    with pytest.raises(CorruptedFile):
        FileReader.read(broken)

    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    locked = tmp_path / "locked.pdf"
    doc.save(str(locked), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    with pytest.raises(EncryptedFile):
        FileReader.read(locked)


@needs["fitz"]
def test_pdf_table_detection(tmp_path):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    x0, y0, w, h = 72, 72, 120, 24
    for r in range(3):
        for c in range(2):
            rect = pymupdf.Rect(x0 + c * w, y0 + r * h, x0 + (c + 1) * w, y0 + (r + 1) * h)
            page.draw_rect(rect, color=(0, 0, 0), width=1)
            page.insert_text((rect.x0 + 4, rect.y1 - 7), f"r{r}c{c}", fontsize=10)
    path = tmp_path / "table.pdf"
    doc.save(str(path))
    result = FileReader.read(path)
    assert result.tables, result.warnings
    cells = [cell for row in result.tables[0].rows for cell in row]
    if result.tables[0].header:
        cells += result.tables[0].header
    assert "r2c1" in cells


@needs["docx"]
def test_docx(make_docx):
    result = FileReader.read(make_docx())
    assert "First paragraph with café." in result.content
    assert result.metadata["title"] == "Doc title"
    assert result.metadata["headings"][0]["text"] == "Main heading"
    assert result.tables[0].rows == [["Name", "Value"], ["a", "1"]]


@needs["docx"]
def test_docx_corrupted(tmp_path, make_docx):
    broken = tmp_path / "broken.docx"
    broken.write_bytes(make_docx().read_bytes()[:300])
    with pytest.raises(CorruptedFile):
        FileReader.read(broken)


def test_doc_without_libreoffice_says_so(tmp_path, monkeypatch):
    import shutil

    from file_reader_service.core.detector import Detection
    from file_reader_service.readers.word import DocReader

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    path = tmp_path / "old.doc"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    from file_reader_service import ReadContext

    with pytest.raises(MissingDependency, match="soffice"):
        DocReader().read(path, ReadContext(detection=Detection("doc", "application/msword",
                                                                "doc", "signature")))


@needs["soffice"]
@needs["docx"]
def test_doc_via_libreoffice(tmp_path, make_docx):
    import subprocess

    source = make_docx()
    subprocess.run(["soffice", "--headless", "--convert-to", "doc", "--outdir", str(tmp_path),
                    str(source)], check=True, capture_output=True, timeout=120)
    result = FileReader.read(tmp_path / "sample.doc")
    assert "First paragraph" in result.content


@needs["openpyxl"]
def test_xlsx_sheets_rows_and_dates(make_xlsx):
    result = FileReader.read(make_xlsx())
    data = result.tables[0]
    assert data.name == "Data" and data.rows[0] == ["Name", "Amount", "Date"]
    assert data.rows[1] == ["Ana", 10.5, "2026-01-02T00:00:00"]
    assert result.metadata["sheets"] == ["Data", "Empty"]
    assert result.tables[1].rows == []
    assert "Ana\t10.5" in result.content


@needs["openpyxl"]
def test_xlsx_row_limit(make_xlsx):
    result = FileReader.read(make_xlsx(), limits=Limits(max_rows=1))
    assert result.tables[0].truncated and len(result.tables[0].rows) == 1


def test_xls_corrupted(tmp_path):
    path = tmp_path / "bad.xls"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    with pytest.raises(CorruptedFile):
        FileReader.read(path)


@needs["pptx"]
def test_pptx_slides_notes_tables(make_pptx):
    result = FileReader.read(make_pptx())
    assert [p.number for p in result.pages] == [1, 2]
    assert "Slide title" in result.pages[0].text and "Bullet text" in result.content
    assert result.pages[0].metadata["notes"] == "Speaker notes"
    assert result.pages[0].metadata["title"] == "Slide title"
    assert result.tables[0].rows[0][0] == "H1" and result.tables[0].page == 2


def test_html(tmp_path):
    path = tmp_path / "p.html"
    path.write_text(
        "<html lang='pt'><head><title>Título</title><meta name='description' content='d'>"
        "<style>.x{}</style></head><body><script>alert(1)</script><h1>Olá</h1><p>Um "
        "<a href='/a'>link</a></p><table><tr><th>A</th><th>B</th></tr><tr><td>1</td>"
        "<td>2</td></tr></table></body></html>", encoding="utf-8")
    result = FileReader.read(path)
    assert result.metadata["title"] == "Título" and result.metadata["language"] == "pt"
    assert "alert" not in result.content and "Olá" in result.content
    assert result.metadata["links"] == ["/a"]
    assert result.tables[0].header == ["A", "B"] and result.tables[0].rows == [["1", "2"]]
