"""OCR with RapidOCR (``rapidocr_onnxruntime``), separate from image *reading*.

pip-only: the ONNX models ship inside the package and run on the CPU, with no
system program to install. It reads Latin text well but tends to drop accented
letters and spaces ("CARTÃO DE CIDADÃO" → "CARTODECIDADO"); callers matching
words should allow for that.
"""

from __future__ import annotations

from functools import lru_cache

from file_reader_service.core.base import BaseReader
from file_reader_service.core.exceptions import FileReaderError
from file_reader_service.core.models import OcrText

ENGINE = "rapidocr"


class OcrProcessor:
    """``OcrProcessor().run(pil_image)`` → :class:`OcrText`."""

    @staticmethod
    def available() -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            return False
        return True

    @staticmethod
    def require() -> None:
        """Raise :class:`MissingDependency` now (not mid-document) when OCR is missing."""
        BaseReader.require("rapidocr_onnxruntime", package="rapidocr_onnxruntime", extra="ocr")

    def run(self, image, *, page: int | None = None) -> OcrText:
        self.require()
        from PIL import ImageOps

        prepared = ImageOps.exif_transpose(image).convert("RGB")
        try:
            found, _elapsed = _engine()(prepared)
        except Exception as exc:  # onnxruntime / opencv errors
            raise FileReaderError(f"OCR failed: {exc}") from exc
        found = found or []
        scores = [float(score) for _box, _text, score in found]
        return OcrText(
            text="\n".join(str(text) for _box, text, _score in found),
            confidence=round(100 * sum(scores) / len(scores), 1) if scores else None,
            language=ENGINE,
            page=page,
        )


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()  # loads the ONNX models once per process
