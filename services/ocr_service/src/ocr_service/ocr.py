"""OCRExtractor: RapidOCR text with positions and confidences.

The observations are kept exactly as RapidOCR returns them; no AI ever
replaces them with "corrected" text.
"""

from __future__ import annotations

from functools import lru_cache

from ocr_service.contracts import OCRObservation, OCRResult


class OCRExtractor:
    engine = "rapidocr"

    def extract(self, images) -> OCRResult:
        observations: list[OCRObservation] = []
        for page, image in enumerate(images, start=1):
            found, _elapsed = _engine()(image)
            for box, text, score in found or []:
                observations.append(
                    OCRObservation(
                        id=f"ocr_{len(observations) + 1:03d}",
                        page=page,
                        text=str(text),
                        confidence=max(0.0, min(1.0, float(score))),
                        bbox=[[float(x), float(y)] for x, y in box],
                    )
                )
        return OCRResult(engine=self.engine, observations=observations)


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()  # loads the ONNX models once per process (accepts PIL images)
