"""OCR-only field reader: no AI.

It picks the reading rules by the schema's document type (``ocr_service.rules``)
and runs them on the layout engine (``ocr_service.layout``):

- **Cartão de Cidadão** — two independent readings from the one OCR pass: the
  printed text (value *below* each label, in its column) and the MRZ on the back.
  They are compared (agreement, partial, conflict).
- **Every other document** — ``Label: value`` on the same line, by the document's
  own rules (caderneta predial, certidão predial…) or, for a type or a field with
  no rule, by the schema label. One reading, no MRZ.

:class:`ocr_service.decision.DecisionEngine` then applies the same rules to all.

Confidence (0–1, recorded, never used to decide):

- printed text: lowest OCR confidence of the value's observations × how well the
  label matched × 1.0 if the value has the expected form (0.6 otherwise);
- MRZ: OCR confidence of the MRZ lines, halved when the field's check digit fails;
- both readings agree: ``1 − (1 − a)(1 − b)``; one reading: its own; conflict: none.
"""

from __future__ import annotations

from ocr_service.contracts import (
    ExtractedField,
    ExtractionResult,
    ExtractionSource,
    FieldEvidence,
    FieldStatus,
    MRZResult,
    OCRResult,
    ReconciledField,
)
from ocr_service.layout import Box, Document, Page, Read, label_score
from ocr_service.rules import CC_DOCUMENT_TYPES, rules_for
from ocr_service.rules.base import labels_by_section
from ocr_service.rules.cartao_cidadao import (
    BY_KEY,
    CC_FIELDS,
    CardField,
    card_field_for,
    generic_card,
    mrz_ids,
    mrz_values,
    same,
)
from ocr_service.rules.generic import rule_for
from ocr_service.schemas import DocumentSchema, FieldSpec

READER_VERSION = "ocr-rules/2026-11-20.1"

LOOSE_FORM = 0.6  # confidence factor when the value has an unexpected form

__all__ = ["READER_VERSION", "OCRFieldReader", "card_field_for", "label_score"]


class OCRFieldReader:
    """Reads the schema's fields from OCR observations (and the MRZ), no AI."""

    def read(
        self, schema: DocumentSchema, ocr: OCRResult, mrz: MRZResult | None
    ) -> tuple[ExtractionResult, ExtractionResult, list[ReconciledField]]:
        if schema.code in CC_DOCUMENT_TYPES:
            return self._read_card(schema, ocr, mrz)
        return self._read_inline(schema, ocr)

    # -- every other document: «Label: value» -----------------------------------------

    def _read_inline(
        self, schema: DocumentSchema, ocr: OCRResult
    ) -> tuple[ExtractionResult, ExtractionResult, list[ReconciledField]]:
        doc_rules = rules_for(schema.code)
        rules = {
            spec.code: (doc_rules.rule(spec.code) if doc_rules else None) or rule_for(spec)
            for spec in schema.fields
        }
        known = {
            spec.code
            for spec in schema.fields
            if doc_rules is not None and doc_rules.rule(spec.code)
        }
        # Every label of the document delimits values, even of fields not asked for.
        all_rules = list(doc_rules.rules if doc_rules else []) + [
            rules[c] for c in rules if c not in known
        ]
        document = Document(
            ocr.observations,
            doc_rules.layout_sections() if doc_rules else [],
            labels_by_section(all_rules),
        )
        fields, out = [], []
        for spec in schema.fields:
            rule = rules[spec.code]
            got, why = document.read(rule)
            region = f"{schema.code}:{spec.code}" if spec.code in known else f"schema:{spec.code}"
            extracted = self._field(spec, got, why, region)
            fields.append(extracted)
            out.append(self._reconcile(spec, None, extracted, None))
        return (
            ExtractionResult(source=ExtractionSource.OCR, fields=fields),
            ExtractionResult(
                source=ExtractionSource.MRZ,
                fields=[],
                error="this document has no machine-readable zone",
            ),
            out,
        )

    @staticmethod
    def _field(spec: FieldSpec, got: Read | None, why: str, region: str) -> ExtractedField:
        return ExtractedField(
            name=spec.code,
            value=got.value if got else None,
            source=ExtractionSource.OCR,
            confidence=got.confidence if got else None,
            evidence=FieldEvidence(observation_ids=got.ids if got else [], region=region),
            warnings=got.warnings if got else ([why] if why else []),
        )

    # -- Cartão de Cidadão: value below the label, and the MRZ ---------------------------

    def _read_card(
        self, schema: DocumentSchema, ocr: OCRResult, mrz: MRZResult | None
    ) -> tuple[ExtractionResult, ExtractionResult, list[ReconciledField]]:
        cards = {spec.code: card_field_for(spec) or generic_card(spec) for spec in schema.fields}
        label_sets = [c.labels for c in CC_FIELDS] + [c.labels for c in cards.values()]
        pages: dict[int, list[Box]] = {}
        for obs in ocr.observations:
            pages.setdefault(obs.page, []).append(Box.of(obs))
        page_readers = [Page(boxes, label_sets) for _n, boxes in sorted(pages.items())]

        values = mrz_values(mrz) if mrz else {}
        ids, conf = mrz_ids(ocr, mrz) if mrz else ([], 0.0)

        viz_fields, mrz_fields, out = [], [], []
        for spec in schema.fields:
            card = cards[spec.code]
            viz, why = self._read_viz(card, page_readers)
            viz_field = self._field(spec, viz, why, card.key)
            viz_fields.append(viz_field)

            mrz_value, protected = values.get(card.key, (None, False))
            mrz_field = None
            if card.mrz and mrz:
                warnings = []
                confidence = conf
                if (
                    mrz_value is not None
                    and card.key in ("birth_date", "expiry_date", "document_number", "civil_id")
                    and not protected
                ):
                    warnings.append("the MRZ check digit does not match")
                    confidence *= 0.5
                mrz_field = ExtractedField(
                    name=spec.code,
                    value=mrz_value,
                    source=ExtractionSource.MRZ,
                    confidence=round(confidence, 3) if mrz_value is not None else None,
                    evidence=FieldEvidence(observation_ids=ids, region="mrz"),
                    warnings=warnings,
                )
                mrz_fields.append(mrz_field)
            out.append(self._reconcile(spec, card, viz_field, mrz_field))

        return (
            ExtractionResult(source=ExtractionSource.OCR, fields=viz_fields),
            ExtractionResult(
                source=ExtractionSource.MRZ,
                fields=mrz_fields,
                error="" if mrz else "no machine-readable zone found",
            ),
            out,
        )

    @staticmethod
    def _read_viz(card: CardField, pages: list[Page]) -> tuple[Read | None, str]:
        why = "label not found"
        for page in pages:
            got, why = page.read(card.labels, card.parse, card.multiline, LOOSE_FORM)
            if got:
                return got, ""
        if card.derive_from:
            source = BY_KEY[card.derive_from]
            for page in pages:
                got, _ = page.read(source.labels, source.parse, source.multiline, LOOSE_FORM)
                if got:
                    parsed = card.parse(got.value)
                    if parsed:
                        return Read(
                            parsed[0],
                            got.confidence,
                            got.ids,
                            [f"read from the {source.key.replace('_', ' ')}"],
                        ), ""
        return None, why

    @staticmethod
    def _reconcile(
        spec: FieldSpec, card: CardField | None, viz: ExtractedField, mrz: ExtractedField | None
    ) -> ReconciledField:
        va, vb = viz.value, mrz.value if mrz else None
        a, b = viz.confidence or 0.0, (mrz.confidence or 0.0) if mrz else 0.0
        note = (
            ""
            if card is not None and card.mrz
            else ("the MRZ does not carry this field: one reading only")
        )
        if va is None and vb is None:
            status, value, confidence = FieldStatus.MISSING, None, None
        elif va is None or vb is None:
            status = FieldStatus.PARTIAL
            value, confidence = (va, a) if va is not None else (vb, b)
        else:
            agree, kept = same(card, va, vb)
            if agree:
                status, value = FieldStatus.AGREEMENT, kept
                confidence = 1 - (1 - a) * (1 - b)
                if viz.warnings or mrz.warnings:
                    status = FieldStatus.AMBIGUOUS
            else:
                status, value, confidence = FieldStatus.CONFLICT, None, None
        return ReconciledField(
            name=spec.code,
            label=spec.label,
            group=spec.group,
            value=value,
            status=status,
            candidates=list(dict.fromkeys(v for v in (va, vb) if v is not None)),
            reconciler_note=note,
            confidence=round(confidence, 3) if confidence is not None else None,
        )
