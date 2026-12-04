import sys

import pytest
from conftest import needs

from file_reader_service import FileReader, MissingDependency
from file_reader_service.processors.ocr import OcrProcessor


@needs["rapidocr"]
@needs["PIL"]
def test_ocr_reads_rendered_text(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(image).text((20, 60), "FILE READER 2026", fill="black",
                               font=ImageFont.load_default(size=60))
    path = tmp_path / "t.png"
    image.save(path)
    result = FileReader.read(path, ocr=True)
    assert "READER" in result.content.replace(" ", "").upper()
    assert result.ocr[0].language == "rapidocr" and result.ocr[0].confidence > 50


def test_without_rapidocr_ocr_is_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)  # as if not installed
    assert OcrProcessor.available() is False
    with pytest.raises(MissingDependency, match="rapidocr"):
        OcrProcessor.require()
