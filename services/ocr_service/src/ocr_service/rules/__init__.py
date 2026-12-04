"""Per-document reading rules, one module per document type.

The document type comes from NotService (the form field the file was uploaded
to), as the schema's ``code``; the uploaded file's name plays no part. A type
with no module here has every field read generically, by its schema label
(:mod:`ocr_service.rules.generic`), or by the reading template sent with
the schema (``FieldSpec.layout``). The Cartão de Cidadão
(:mod:`ocr_service.rules.cartao_cidadao`) has a reader of its own: value below
the label, checked against the MRZ.
"""

from __future__ import annotations

from ocr_service.rules import caderneta_predial, certidao_predial
from ocr_service.rules.base import DocumentRules, Rule
from ocr_service.rules.cartao_cidadao import CODE as CC_CODE

REGISTRY: dict[str, DocumentRules] = {
    rules.code: rules for rules in (caderneta_predial.RULES, certidao_predial.RULES)
}
CC_DOCUMENT_TYPES = frozenset({CC_CODE})


def rules_for(code: str) -> DocumentRules | None:
    """The rules of a document type (``None``: read every field generically)."""
    return REGISTRY.get(code)


__all__ = ["CC_DOCUMENT_TYPES", "REGISTRY", "DocumentRules", "Rule", "rules_for"]
