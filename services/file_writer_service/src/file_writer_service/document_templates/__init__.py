"""The document templates (``<code>.docx``): Word documents whose text holds
Jinja tags. Edit one in Word keeping each tag whole (``{{ a.b }}``), then check
it with ``python -m file_writer_service <code>``.

- ``minuta_compra_venda``: contrato de compra e venda + termo de autenticação.
"""

from __future__ import annotations

import re
from pathlib import Path

FOLDER = Path(__file__).parent


def template_codes() -> list[str]:
    """Every template shipped with the service."""
    return sorted(p.stem for p in FOLDER.glob("*.docx"))


def template_path(code: str) -> Path:
    """The ``.docx`` of a template code (``minuta_compra_venda``).

    Raises:
        FileNotFoundError: No such template.
    """
    path = FOLDER / f"{code}.docx"
    if not re.fullmatch(r"[a-z0-9_]+", code) or not path.is_file():
        raise FileNotFoundError(f"No document template «{code}».")
    return path
