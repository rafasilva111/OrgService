"""Word documents written from a request («Preencher documento»).

The templates (``<code>.docx`` in ``document_templates/``) are ordinary Word
documents whose text holds Jinja tags; ``file_writer_service`` fills them. This
module builds their context from a request:

- each request-form answer by its key, hyphens as underscores
  (``nome-do-falecido`` → ``{{ nome_do_falecido }}``);
- each attachment question with a document type: the values read from the file
  (or validated by a person), ``{{ certidao_de_obito.nome_falecido }}``;
- each answer of a step's form («Preencher formulário»), by step code and
  question key (``{{ assign_grave.sepultura }}``);
- ``pedido``: ``numero``, ``titulo``, ``data``, ``requerente``, ``servico``,
  ``oferta``; ``entidade``: the service's organization; ``hoje``: today.

A variable with no value is written «…» highlighted in yellow and listed as
missing, for a person to complete on the step's «Completar» page (anything not
in the request, such as ``{{ registo.sepultura }}``, is completed there too).
Filters (``data``, ``data_extenso``, ``ou``, ``montante``…) come from
``file_writer_service.filters``: ``a|ou(b)`` takes ``b`` when ``a`` is missing.
"""

from __future__ import annotations

from pathlib import Path

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

FOLDER = Path(__file__).parent / "document_templates"

#: The templates OrgService fills: ``{code: title}``.
TEMPLATES = {
    "auto_inumacao": _("Auto de inumação"),
    "auto_transladacao": _("Auto de transladação"),
}


def template_path(code: str) -> Path:
    """The ``.docx`` of a template code.

    Raises:
        FileNotFoundError: Unknown code, or the file is not there.
    """
    path = FOLDER / f"{code}.docx"
    if code not in TEMPLATES or not path.is_file():
        raise FileNotFoundError(f"No document template «{code}».")
    return path


def template_choices() -> list[tuple[str, str]]:
    """``(code, title)`` of the templates that are actually shipped."""
    return [(code, str(title)) for code, title in TEMPLATES.items()
            if (FOLDER / f"{code}.docx").is_file()]


def ident(key: str) -> str:
    """A form key as a Jinja name: ``data-do-obito`` → ``data_do_obito``."""
    return key.replace("-", "_")


def _answer_text(spec, value) -> str:
    from apps.offerings.models import FormFieldType

    if value in (None, "", [], {}):
        return ""
    if spec.field_type == FormFieldType.BOOLEAN:
        return "Sim" if value else "Não"
    if spec.field_type == FormFieldType.ADDRESS and isinstance(value, dict):
        locality = " ".join(p for p in (value.get("postal_code"), value.get("locality")) if p)
        return ", ".join(p for p in (value.get("street"), locality) if p)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def form_variables(offering) -> dict[str, str]:
    """What each variable of an offering's request form means, for people:
    ``{"certidao_de_obito.nome_falecido": "Certidão de óbito › Nome do falecido",
    "nome_do_falecido": "Nome completo do falecido", …}``."""
    from apps.offerings.models import FormFieldType

    out: dict[str, str] = {
        "pedido.numero": str(_("Request number")),
        "pedido.requerente": str(_("Requester")),
        "entidade": str(_("Organization")),
    }
    for spec in offering.form_fields.select_related("document_type").order_by("order"):
        path = ident(spec.key)
        if spec.field_type == FormFieldType.FILE:
            if spec.document_type is not None:
                for f in spec.document_type.fields.all():
                    out[f"{path}.{f.code}"] = f"{spec.label} › {f.label}"
            continue
        out[path] = spec.label
    from apps.offerings.functions.fill_form import specs_of

    for step in offering.steps.filter(function="fill_form"):
        for spec in specs_of(step):
            out[f"{ident(step.code)}.{ident(spec.key)}"] = f"{step.name} › {spec.label}"
    return out


def request_context(request) -> dict:
    """The context a template is filled with (see the module docstring).

    Every field of each document type is present (``Missing`` when not read),
    so a template can name a field the extraction did not find.
    """
    from apps.offerings.models import FormFieldType, OfferingFormField
    from file_writer_service import Missing, Value

    def value(text, path):
        return Value(str(text), path) if text not in (None, "") else Missing(path)

    requester = request.requester
    organization = request.service.organization if request.service_id else None
    context: dict = {
        "pedido": {
            "numero": value(request.pk, "pedido.numero"),
            "titulo": value(request.title, "pedido.titulo"),
            "data": value(timezone.localdate(request.created_at).isoformat(), "pedido.data"),
            "requerente": value(getattr(requester, "full_name", ""), "pedido.requerente"),
            "servico": value(request.service.name if request.service_id else "",
                             "pedido.servico"),
            "oferta": value(request.offering.name if request.offering_id else "",
                            "pedido.oferta"),
        },
        "entidade": value(organization.name if organization else "", "entidade"),
        "hoje": Value(timezone.localdate().isoformat(), "hoje"),
    }
    attachments = {a.field_key: a for a in request.attachments.order_by("pk")}
    fields = (
        OfferingFormField.objects.filter(offering_id=request.offering_id)
        .select_related("document_type")
        .order_by("order")
    )
    for spec in fields:
        path = ident(spec.key)
        if spec.field_type == FormFieldType.FILE:
            if spec.document_type is not None:
                context[path] = _document(spec.document_type, attachments.get(spec.key), path)
            continue
        answer = (request.form_data or {}).get(spec.key)
        context[path] = value(_answer_text(spec, answer), path)
    # Context variables filled in on the steps («Preencher formulário»):
    # {{ <step code>.<question key> }}.
    from apps.offerings.functions.fill_form import context_values

    for step_code, answers in context_values(request).items():
        scope = context.setdefault(ident(step_code), {})
        if isinstance(scope, dict):
            for key, text in answers.items():
                scope[ident(key)] = value(text, f"{ident(step_code)}.{ident(key)}")
    return context


def _document(doc_type, attachment, path: str) -> dict:
    from apps.requests.reading import validated_values
    from file_writer_service import Missing, Value

    values = {f.code: Missing(f"{path}.{f.code}") for f in doc_type.fields.all()}
    version = attachment.current_version if attachment is not None else None
    if version is None:
        return values
    # The newest reading that read fields; a value a person validated wins.
    reading = version.readings.exclude(fields=[]).order_by("-created_at", "-pk").first()
    for code, text in validated_values(reading).items():
        values[code] = Value(text, f"{path}.{code}")
    return values


def with_values(context: dict, values: dict) -> dict:
    """The context with the values a person completed (``{path: value}``) on
    top: each becomes a ``Value`` at its path (missing parents are created)."""
    from file_writer_service import Value

    for path, text in (values or {}).items():
        text = str(text).strip()
        if not text or "|" in path:
            continue
        *parents, leaf = path.split(".")
        node = context
        for key in parents:
            child = node.get(key)
            if not isinstance(child, dict):
                child = node[key] = {}
            node = child
        node[leaf] = Value(text, path)
    return context


def fill(code: str, context: dict):
    """Write a template with a context (``file_writer_service.write_docx``)."""
    from file_writer_service import write_docx

    return write_docx(template_path(code), context)
