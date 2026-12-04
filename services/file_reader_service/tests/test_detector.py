import pytest
from conftest import needs

from file_reader_service import DetectionMismatch, FileDetector, UnsupportedFormat


def detect(path, **kw):
    return FileDetector(**kw).detect(path)


@pytest.mark.parametrize(
    "name,content,fmt",
    [
        ("a.txt", b"hello", "text"),
        ("a.md", b"# Title", "markdown"),
        ("a.log", b"2026-01-01 INFO ok", "log"),
        ("a.json", b'{"a": 1}', "json"),
        ("a.xml", b"<?xml version='1.0'?><r/>", "xml"),
        ("a.yaml", b"a: 1", "yaml"),
        ("a.csv", b"a,b\n1,2", "csv"),
        ("a.html", b"<html><body>x</body></html>", "html"),
    ],
)
def test_text_formats_by_extension(tmp_path, name, content, fmt):
    path = tmp_path / name
    path.write_bytes(content)
    assert detect(path).format == fmt


@pytest.mark.parametrize(
    "content,fmt",
    [
        (b'{"a": [1, 2]}', "json"),
        (b"<?xml version='1.0'?><root/>", "xml"),
        (b"<!DOCTYPE html><html></html>", "html"),
        (b"From: a@b.pt\nTo: c@d.pt\nSubject: hi\n\nbody", "eml"),
        (b"just words", "text"),
    ],
)
def test_text_sniffed_without_extension(tmp_path, content, fmt):
    path = tmp_path / "noext"
    path.write_bytes(content)
    assert detect(path).format == fmt


@needs["fitz"]
def test_signature_beats_extension(tmp_path, make_pdf):
    pdf = make_pdf()
    renamed = tmp_path / "really.txt"
    renamed.write_bytes(pdf.read_bytes())
    detection = detect(renamed)
    assert detection.format == "pdf" and detection.by == "signature"
    assert detection.warnings and "pdf" in detection.warnings[0]
    with pytest.raises(DetectionMismatch) as exc:
        detect(renamed, strict=True)
    assert exc.value.by_extension == "text" and exc.value.by_content == "pdf"


@needs["docx"]
@needs["openpyxl"]
@needs["pptx"]
def test_office_containers_are_told_apart(make_docx, make_xlsx, make_pptx, tmp_path):
    assert detect(make_docx()).format == "docx"
    assert detect(make_xlsx()).format == "xlsx"
    assert detect(make_pptx()).format == "pptx"
    # A DOCX renamed .zip is still a DOCX.
    renamed = tmp_path / "x.zip"
    renamed.write_bytes(make_docx().read_bytes())
    assert detect(renamed).format == "docx"


@needs["PIL"]
@pytest.mark.parametrize(
    "ext,fmt,pil",
    [
        ("png", "png", "PNG"),
        ("jpg", "jpeg", "JPEG"),
        ("gif", "gif", "GIF"),
        ("tiff", "tiff", "TIFF"),
        ("bmp", "bmp", "BMP"),
        ("webp", "webp", "WEBP"),
    ],
)
def test_image_signatures(make_image, ext, fmt, pil):
    assert detect(make_image(f"x.{ext}", pil)).format == fmt


def test_unknown_binary_is_unsupported(tmp_path):
    path = tmp_path / "blob.bin"
    path.write_bytes(bytes(range(256)) * 4)
    with pytest.raises(UnsupportedFormat):
        detect(path)


def test_binary_with_text_extension_is_refused(tmp_path):
    path = tmp_path / "fake.txt"
    path.write_bytes(b"\x00\x01\x02\x03" * 100)
    with pytest.raises(UnsupportedFormat):
        detect(path)


def test_text_family_names_do_not_warn(tmp_path):
    path = tmp_path / "notes.log"
    path.write_bytes(b"plain")
    assert detect(path).warnings == []
