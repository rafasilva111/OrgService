"""Pillow helpers: open images safely and prepare them for OCR."""

from __future__ import annotations

import io
from pathlib import Path

from file_reader_service.core.base import BaseReader
from file_reader_service.core.exceptions import CorruptedFile, SecurityError
from file_reader_service.utils.validation import Limits


def pillow():
    return BaseReader.require("PIL.Image", package="Pillow", extra="images")


def open_image(source: Path | bytes, limits: Limits):
    """A loaded ``PIL.Image``; decompression bombs and broken files are refused."""
    Image = pillow()
    Image.MAX_IMAGE_PIXELS = limits.max_image_pixels
    fp = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        image = Image.open(fp)
        image.load()
    except Image.DecompressionBombError as exc:
        raise SecurityError(f"Image too large (decompression bomb?): {exc}") from exc
    except (OSError, SyntaxError, ValueError) as exc:
        raise CorruptedFile(f"Cannot decode the image: {exc}") from exc
    return image


def pdf_page_image(page, dpi: int):
    """Render a PyMuPDF page to a PIL image at ``dpi``."""
    Image = pillow()
    pixmap = page.get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
