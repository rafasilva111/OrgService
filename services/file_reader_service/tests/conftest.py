"""Sample files built on the fly (no binary fixtures in the repository)."""

from __future__ import annotations

import io
import shutil

import pytest


def has_module(name: str) -> bool:
    try:
        __import__(name)
    except ImportError:
        return False
    return True


needs = {
    "fitz": pytest.mark.skipif(not has_module("pymupdf"), reason="PyMuPDF not installed"),
    "docx": pytest.mark.skipif(not has_module("docx"), reason="python-docx not installed"),
    "openpyxl": pytest.mark.skipif(not has_module("openpyxl"), reason="openpyxl not installed"),
    "pptx": pytest.mark.skipif(not has_module("pptx"), reason="python-pptx not installed"),
    "PIL": pytest.mark.skipif(not has_module("PIL"), reason="Pillow not installed"),
    "py7zr": pytest.mark.skipif(not has_module("py7zr"), reason="py7zr not installed"),
    "rapidocr": pytest.mark.skipif(
        not has_module("rapidocr_onnxruntime"), reason="rapidocr_onnxruntime not installed"
    ),
    "soffice": pytest.mark.skipif(
        shutil.which("soffice") is None and shutil.which("libreoffice") is None,
        reason="LibreOffice is not installed",
    ),
}


@pytest.fixture
def make_pdf(tmp_path):
    def _make(name="sample.pdf", pages=("Hello PDF page one, with a text layer",
                                        "Second page text, also searchable")):
        import pymupdf

        doc = pymupdf.open()
        for text in pages:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        doc.set_metadata({"title": "Sample title", "author": "Tester"})
        path = tmp_path / name
        doc.save(str(path))
        doc.close()
        return path

    return _make


@pytest.fixture
def make_docx(tmp_path):
    def _make(name="sample.docx"):
        import docx

        document = docx.Document()
        document.core_properties.title = "Doc title"
        document.add_heading("Main heading", level=1)
        document.add_paragraph("First paragraph with café.")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = "Name", "Value"
        table.cell(1, 0).text, table.cell(1, 1).text = "a", "1"
        path = tmp_path / name
        document.save(str(path))
        return path

    return _make


@pytest.fixture
def make_xlsx(tmp_path):
    def _make(name="sample.xlsx"):
        import datetime as dt

        import openpyxl

        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(["Name", "Amount", "Date"])
        sheet.append(["Ana", 10.5, dt.date(2026, 1, 2)])
        sheet.append(["Rui", 3, None])
        workbook.create_sheet("Empty")
        path = tmp_path / name
        workbook.save(str(path))
        return path

    return _make


@pytest.fixture
def make_pptx(tmp_path):
    def _make(name="sample.pptx"):
        from pptx import Presentation
        from pptx.util import Inches

        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = "Slide title"
        slide.placeholders[1].text = "Bullet text"
        slide.notes_slide.notes_text_frame.text = "Speaker notes"
        second = presentation.slides.add_slide(presentation.slide_layouts[5])
        shape = second.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(1))
        shape.table.cell(0, 0).text = "H1"
        shape.table.cell(1, 1).text = "v"
        path = tmp_path / name
        presentation.save(str(path))
        return path

    return _make


@pytest.fixture
def make_image(tmp_path):
    def _make(name="sample.png", fmt="PNG", size=(40, 30)):
        from PIL import Image

        path = tmp_path / name
        Image.new("RGB", size, (200, 10, 10)).save(path, fmt)
        return path

    return _make


def png_bytes(size=(10, 10)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, "PNG")
    return buffer.getvalue()
