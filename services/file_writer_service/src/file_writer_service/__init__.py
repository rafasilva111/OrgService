"""file_writer_service: write documents from templates and a context.

    from file_writer_service import Value, template_path, write_docx

    written = write_docx(template_path("minuta_compra_venda"),
                         {"escritura": {"valor": Value("185000", "escritura.valor")}})
    written.content, written.filled, written.missing

The templates live in ``file_writer_service/document_templates/``.

A library (no Django, no HTTP): NotService builds the context from a request and
calls it in-process. :func:`template_source` reads a template back as its Jinja
text, to review it.
"""

__version__ = "0.1.0"

from file_writer_service.document_templates import template_codes, template_path  # noqa: E402
from file_writer_service.filters import FILTERS, por_extenso  # noqa: E402
from file_writer_service.preview import docx_to_html  # noqa: E402
from file_writer_service.source import (  # noqa: E402
    Line,
    template_lines,
    template_source,
    template_variables,
)
from file_writer_service.values import PLACEHOLDER, Missing, Value  # noqa: E402
from file_writer_service.word import Written, write_docx  # noqa: E402

__all__ = [
    "FILTERS",
    "PLACEHOLDER",
    "Line",
    "Missing",
    "Value",
    "Written",
    "__version__",
    "docx_to_html",
    "por_extenso",
    "template_codes",
    "template_lines",
    "template_path",
    "template_source",
    "template_variables",
    "write_docx",
]
