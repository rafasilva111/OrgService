"""Validation and the acceptance decision.

| Condition                                      | Decision            |
|------------------------------------------------|---------------------|
| Both agree + deterministic check passes        | automatic accept    |
| Both agree + no deterministic verification     | human review        |
| Printed text and MRZ disagree                  | human review        |
| Only one reading finds a value                 | human review        |
| Both return null                               | missing-field review|
| Checksum / format fails                        | human review        |
| Evidence illegible (ambiguous)                 | human review        |

Confidence scores are recorded but never used here: no threshold has been
measured against labelled data.
"""

from __future__ import annotations

from ocr_service.contracts import Decision, FieldStatus, MRZResult, ReconciledField
from ocr_service.schemas import DocumentSchema, Group, Validator
from ocr_service.validators import cc_number_valid, compact, nif_valid, parse_date

_STATUS_REASON = {
    FieldStatus.CONFLICT: "the two readings give different values",
    FieldStatus.PARTIAL: "only one reading found a value",
    FieldStatus.MISSING: "neither reading found the field",
    FieldStatus.AMBIGUOUS: "the value is doubtful or illegible",
}


def validate(field: ReconciledField, validator: Validator, mrz: MRZResult | None) -> None:
    """Fill ``validation_errors`` / ``verified_by`` for a field with a value."""
    value = field.value
    if value is None:
        return
    if validator is Validator.NIF:
        if nif_valid(value):
            field.verified_by = "NIF checksum"
        else:
            field.validation_errors.append("invalid NIF (9 digits with a check digit)")
    elif validator is Validator.PT_CC_NUMBER:
        if cc_number_valid(value):
            field.verified_by = "Cartão de Cidadão number check digits"
        elif (
            mrz
            and mrz.document_number_valid
            and mrz.document_number
            and (compact(value).startswith(compact(mrz.document_number)))
        ):
            field.verified_by = f"MRZ ({mrz.kind}) document number check digit"
        else:
            field.validation_errors.append("document number check digits do not match")
    elif validator is Validator.MRZ_DATE:
        parsed = parse_date(value)
        if parsed is None:
            field.validation_errors.append("not a valid date")
            return
        iso = parsed.isoformat()
        if mrz and mrz.birth_date == iso and mrz.birth_date_valid:
            field.verified_by = f"MRZ ({mrz.kind}) birth date check digit"
        elif mrz and mrz.expiry_date == iso and mrz.expiry_date_valid:
            field.verified_by = f"MRZ ({mrz.kind}) expiry date check digit"
        elif mrz is None:
            field.reasons.append("no machine-readable zone to prove the date")
        else:
            field.validation_errors.append("the date does not match the MRZ")


class DecisionEngine:
    def decide(
        self, schema: DocumentSchema, fields: list[ReconciledField], mrz: MRZResult | None
    ) -> Decision:
        for field in fields:
            spec = schema.field(field.name)
            validate(field, spec.validator, mrz)
            reasons = field.reasons
            if field.status is not FieldStatus.AGREEMENT:
                reasons.append(_STATUS_REASON.get(field.status, field.status.value))
            reasons.extend(field.validation_errors)
            if field.group is Group.C:
                reasons.append("must be confirmed by a person (cannot be proven)")
            elif not field.verified_by and not field.validation_errors and field.value:
                reasons.append("no deterministic check proved the value")
            proven = bool(field.verified_by) and not field.validation_errors
            if field.confidence is not None:  # recorded only: never part of the decision
                if field.validation_errors:
                    field.confidence = round(field.confidence * 0.5, 3)
                elif proven:
                    field.confidence = round(1 - (1 - field.confidence) * 0.1, 3)
            accepted = (
                field.status is FieldStatus.AGREEMENT and proven and field.group is not Group.C
            )
            field.decision = Decision.AUTO_ACCEPTED if accepted else Decision.REVIEW_REQUIRED
            field.requires_human_confirmation = not accepted
            field.reasons = list(dict.fromkeys(reasons)) if not accepted else []
        if fields and all(f.decision is Decision.AUTO_ACCEPTED for f in fields):
            return Decision.AUTO_ACCEPTED
        return Decision.REVIEW_REQUIRED
