"""FileReader.inspect_bytes: generic checks, no knowledge of what a file should be."""

import io

from conftest import needs

from file_reader_service import FileReader
from file_reader_service.inspection import OK, PROBLEM, UNVERIFIED

DOCS = {"pdf", "png", "jpeg"}


def pdf_bytes(text: str = "", image: bool = False) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), text, fontsize=11)
    if image:
        from PIL import Image

        picture = io.BytesIO()
        Image.new("RGB", (200, 120), "white").save(picture, "PNG")
        page.insert_image(pymupdf.Rect(50, 50, 250, 170), stream=picture.getvalue())
    data = doc.tobytes()
    doc.close()
    return data


def states(inspection):
    return {c.code: c.state for c in inspection.checks}


@needs["fitz"]
def test_pdf_with_text_passes_every_check():
    inspection = FileReader.inspect_bytes(
        pdf_bytes("A perfectly readable paragraph of text."), "a.pdf", accepted_formats=DOCS)
    inspection.finish_text(required=True, ocr_available=False)
    assert states(inspection) == {"readable": OK, "format": OK, "text": OK}
    assert inspection.state == OK and not inspection.needs_ocr
    assert inspection.to_dict()["format"] == "pdf"


@needs["fitz"]
def test_blank_pdf_is_a_problem_and_needs_no_ocr():
    inspection = FileReader.inspect_bytes(pdf_bytes(), "a.pdf", accepted_formats=DOCS)
    assert states(inspection)["content"] == PROBLEM and inspection.blank
    assert not inspection.needs_ocr
    inspection.finish_text(required=True, ocr_available=True)
    assert "text" not in states(inspection)


@needs["fitz"]
@needs["PIL"]
def test_scan_needs_ocr_then_takes_its_text():
    inspection = FileReader.inspect_bytes(pdf_bytes(image=True), "scan.pdf",
                                          accepted_formats=DOCS)
    assert inspection.needs_ocr and inspection.state == OK
    inspection.set_text("Text read by an OCR from the scanned page.", ocr=True)
    inspection.finish_text(required=True, ocr_available=True)
    assert states(inspection)["text"] == OK and inspection.ocr


@needs["fitz"]
@needs["PIL"]
def test_scan_without_text_cannot_be_confirmed_only_when_text_is_required():
    for required, expected in ((True, UNVERIFIED), (False, None)):
        inspection = FileReader.inspect_bytes(pdf_bytes(image=True), "scan.pdf",
                                              accepted_formats=DOCS)
        inspection.finish_text(required=required, ocr_available=False)
        assert states(inspection).get("text") == expected


@needs["fitz"]
@needs["PIL"]
def test_ocr_failure_is_recorded_once():
    inspection = FileReader.inspect_bytes(pdf_bytes(image=True), "scan.pdf",
                                          accepted_formats=DOCS)
    inspection.ocr_failed("service down")
    inspection.finish_text(required=True, ocr_available=True)
    texts = [c for c in inspection.checks if c.code == "text"]
    assert len(texts) == 1 and texts[0].state == UNVERIFIED
    assert texts[0].params == {"error": "service down"}


def test_format_not_accepted_and_extension_mismatch():
    inspection = FileReader.inspect_bytes(b"just some plain text\n", "notes.txt",
                                          accepted_formats=DOCS)
    assert states(inspection)["format"] == PROBLEM
    assert inspection.checks[-1].params == {"format": inspection.format}
    assert not inspection.needs_ocr


@needs["fitz"]
def test_pdf_named_as_an_image_is_a_mismatch():
    inspection = FileReader.inspect_bytes(pdf_bytes("Some readable text in here."), "photo.png",
                                          accepted_formats=DOCS)
    check = next(c for c in inspection.checks if c.code == "format")
    assert check.state == PROBLEM and "content is" in check.message


def test_unreadable_file_stops_at_readable():
    inspection = FileReader.inspect_bytes(b"%PDF-1.4 broken", "x.pdf", accepted_formats=DOCS)
    assert [c.code for c in inspection.checks] == ["readable"]
    assert inspection.state in (PROBLEM, UNVERIFIED) and not inspection.readable


def test_callers_add_their_own_checks():
    inspection = FileReader.inspect_bytes(b"hello world", "a.txt")
    inspection.add("type", PROBLEM, "Does not look like %(doc)s.", doc="an ID card")
    assert inspection.state == PROBLEM
    assert inspection.to_dict()["checks"][-1] == {
        "code": "type", "state": PROBLEM, "message": "Does not look like %(doc)s.",
        "params": {"doc": "an ID card"}}
