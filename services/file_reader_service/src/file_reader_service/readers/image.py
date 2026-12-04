"""Images with Pillow (metadata). Text extraction is the OCR processor's job."""

from __future__ import annotations

from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.models import FileResult, ImageInfo
from file_reader_service.core.registry import register_reader
from file_reader_service.processors.image import open_image


def _exif(image) -> dict:
    try:
        from PIL import ExifTags
    except ImportError:
        return {}
    try:
        raw = image.getexif()
    except Exception:
        return {}
    out = {}
    for tag, value in raw.items():
        name = ExifTags.TAGS.get(tag, str(tag))
        if isinstance(value, bytes):
            continue  # maker notes and thumbnails: binary noise
        out[name] = value if isinstance(value, (int, float, str)) else str(value)
    return out


@register_reader
class ImageReader(BaseReader):
    formats = ("png", "jpeg", "gif", "tiff", "bmp", "webp")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        image = open_image(path, context.limits)
        with image:
            frames = getattr(image, "n_frames", 1)
            meta = {
                k: v
                for k, v in image.info.items()
                if isinstance(v, (int, float, str, tuple)) and k not in ("exif", "icc_profile")
            }
            if "dpi" in meta:
                meta["dpi"] = tuple(round(float(d), 1) for d in meta["dpi"])
            exif = _exif(image)
            result.images.append(
                ImageInfo(
                    width=image.width,
                    height=image.height,
                    mode=image.mode,
                    format=image.format or "",
                    frames=frames,
                    metadata={**meta, **({"exif": exif} if exif else {})},
                )
            )
            result.metadata.update(
                {
                    "width": image.width,
                    "height": image.height,
                    "mode": image.mode,
                    "format": image.format,
                    "frames": frames,
                    "animated": frames > 1,
                }
            )
            if context.ocr:
                from file_reader_service.processors.ocr import OcrProcessor

                processor = OcrProcessor()
                for index in range(min(frames, context.limits.max_pages)):
                    if frames > 1:
                        image.seek(index)
                    found = processor.run(image.copy(), page=index + 1 if frames > 1 else None)
                    result.ocr.append(found)
                result.content = "\n\n".join(o.text for o in result.ocr if o.text)
        return result
