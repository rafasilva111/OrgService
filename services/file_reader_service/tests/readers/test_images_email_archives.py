import io
import sys
import zipfile
from email.message import EmailMessage

import pytest
from conftest import needs, png_bytes

from file_reader_service import (
    CorruptedFile,
    FileReader,
    Limits,
    MissingDependency,
    SecurityError,
)

# --- images -------------------------------------------------------------------


@needs["PIL"]
def test_image_metadata(make_image):
    result = FileReader.read(make_image("p.png", "PNG", (40, 30)))
    assert result.metadata["width"] == 40 and result.metadata["height"] == 30
    assert result.images[0].mode == "RGB" and result.images[0].format == "PNG"
    assert result.ocr == [] and result.content == ""


@needs["PIL"]
def test_animated_gif_frames(tmp_path):
    from PIL import Image

    frames = [Image.new("RGB", (8, 8), c) for c in ("red", "blue", "green")]
    path = tmp_path / "a.gif"
    frames[0].save(path, save_all=True, append_images=frames[1:])
    result = FileReader.read(path)
    assert result.metadata["frames"] == 3 and result.metadata["animated"]


@needs["PIL"]
def test_image_corrupted_and_bomb(tmp_path, make_image):
    broken = tmp_path / "b.png"
    broken.write_bytes(make_image().read_bytes()[:60])
    with pytest.raises(CorruptedFile):
        FileReader.read(broken)
    big = make_image("big.png", "PNG", (2000, 2000))
    with pytest.raises(SecurityError):
        FileReader.read(big, limits=Limits(max_image_pixels=1000))


@needs["PIL"]
def test_pdf_named_png_is_read_as_image_with_warning(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(png_bytes())
    result = FileReader.read(path)
    assert result.format == "png" and result.warnings


@needs["PIL"]
def test_ocr_without_rapidocr_says_so(make_image, monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)  # as if not installed
    with pytest.raises(MissingDependency, match="rapidocr"):
        FileReader.read(make_image(), ocr=True)


# --- email --------------------------------------------------------------------


def make_eml(tmp_path, *, html=False, attachments=()):
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = "a@x.pt", "b@y.pt", "Escritura"
    message["Date"] = "Wed, 18 Nov 2026 10:00:00 +0000"
    if html:
        message.set_content("<p>Corpo <b>HTML</b></p><script>x()</script>", subtype="html")
    else:
        message.set_content("Corpo do email")
    for name, data, maintype, subtype in attachments:
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    path = tmp_path / "m.eml"
    path.write_bytes(message.as_bytes())
    return path


def test_eml_headers_body_attachments(tmp_path):
    path = make_eml(tmp_path, attachments=[("nota.txt", b"anexo", "text", "plain")])
    result = FileReader.read(path)
    assert result.metadata["subject"] == "Escritura" and result.metadata["from"] == "a@x.pt"
    assert result.content == "Corpo do email"
    attachment = result.attachments[0]
    assert attachment.name == "nota.txt" and attachment.data == b"anexo"
    assert attachment.result is None  # only with recurse=True


def test_eml_html_body_and_recursive_attachment(tmp_path):
    path = make_eml(tmp_path, html=True, attachments=[("nota.txt", b"anexo lido", "text", "plain")])
    result = FileReader.read(path, recurse=True)
    assert result.content == "Corpo\nHTML" or "Corpo" in result.content
    assert "x()" not in result.content
    assert result.attachments[0].result.content == "anexo lido"


# --- archives -----------------------------------------------------------------


def make_zip(tmp_path, members, name="a.zip", compression=zipfile.ZIP_DEFLATED):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w", compression) as archive:
        for member, data in members.items():
            archive.writestr(member, data)
    return path


def test_zip_listing_and_recursive_read(tmp_path):
    path = make_zip(tmp_path, {"docs/a.txt": "alpha", "b.json": '{"k": 1}', "empty/": ""})
    listed = FileReader.read(path)
    assert listed.metadata["file_count"] == 2 and listed.attachments == []
    assert "docs/a.txt" in listed.content
    deep = FileReader.read(path, recurse=True)
    by_name = {a.name: a for a in deep.attachments}
    assert by_name["docs/a.txt"].result.content == "alpha"
    assert by_name["b.json"].result.data == {"k": 1}


def test_zip_path_traversal_is_refused(tmp_path):
    for evil in ("../evil.txt", "/etc/passwd", "C:\\Windows\\x.txt", "a/../../b"):
        path = make_zip(tmp_path, {evil: "x"}, name="evil.zip")
        with pytest.raises(SecurityError):
            FileReader.read(path)


def test_zip_bomb_is_refused(tmp_path):
    path = make_zip(tmp_path, {"zeros.bin": b"\x00" * (20 * 1024 * 1024)})
    with pytest.raises(SecurityError, match="bomb"):
        FileReader.read(path)


def test_zip_member_count_and_depth_limits(tmp_path):
    path = make_zip(tmp_path, {f"f{i}.txt": "x" for i in range(20)})
    with pytest.raises(SecurityError):
        FileReader.read(path, limits=Limits(max_members=10))

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        archive.writestr("deep.txt", "deep")
    outer = make_zip(tmp_path, {"inner.zip": inner.getvalue()}, name="outer.zip")
    result = FileReader.read(outer, recurse=True, limits=Limits(max_depth=1))
    inner_result = result.attachments[0].result
    # Depth 1 is listed (with its bytes) but not read any deeper.
    assert inner_result.attachments[0].name == "deep.txt"
    assert inner_result.attachments[0].result is None
    assert any("deeper" in w for w in inner_result.warnings)


def test_zip_corrupted(tmp_path):
    path = make_zip(tmp_path, {"a.txt": "alpha" * 100})
    broken = tmp_path / "broken.zip"
    broken.write_bytes(path.read_bytes()[:30])
    with pytest.raises(CorruptedFile):
        FileReader.read(broken)


@needs["py7zr"]
def test_7z_listing_and_recursive_read(tmp_path):
    import py7zr

    path = tmp_path / "a.7z"
    with py7zr.SevenZipFile(path, "w") as archive:
        archive.writestr("conteudo", "notas.txt")
    result = FileReader.read(path, recurse=True)
    assert result.format == "7z" and result.metadata["file_count"] == 1
    assert result.attachments[0].result.content == "conteudo"


def test_rar_corrupted(tmp_path):
    path = tmp_path / "x.rar"
    path.write_bytes(b"Rar!\x1a\x07\x00" + b"\x00" * 50)
    with pytest.raises(CorruptedFile):
        FileReader.read(path)
