"""What a template's variables hold: a value that knows where it came from, or
the absence of one.

The caller builds the context out of these, so the writer can say which
variables got a value and which are left for a person to complete.
"""

from __future__ import annotations

#: What a missing value prints as (highlighted in the document).
PLACEHOLDER = "…"


class Value(str):
    """A value with the variable it came from (``imovel.caderneta_predial.nip``)."""

    path: str

    def __new__(cls, value: str, path: str):
        obj = super().__new__(cls, value)
        obj.path = path
        return obj


class Missing:
    """A variable with no value: falsy, printed as «…», and any attribute of it
    is missing too (``Missing("a").b`` is ``Missing("a.b")``)."""

    def __init__(self, path: str):
        self.path = path

    def __bool__(self):
        return False

    def __str__(self):
        return PLACEHOLDER

    def __repr__(self):
        return f"Missing({self.path!r})"

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Missing(f"{self.path}.{name}")


class Scope(dict):
    """A dict of the context that knows its own path: a key it doesn't hold is
    ``Missing("<path>.<key>")``, not an anonymous undefined."""

    def __init__(self, data: dict, path: str = ""):
        super().__init__({k: scoped(v, f"{path}.{k}" if path else str(k)) for k, v in data.items()})
        self.path = path

    def __missing__(self, key):
        return Missing(f"{self.path}.{key}" if self.path else str(key))


def scoped(value, path: str = ""):
    """Every dict of a context as a :class:`Scope`."""
    return Scope(value, path) if isinstance(value, dict) and not isinstance(value, Scope) else value


def path_of(value) -> str:
    """The variable a value or a missing value stands for (``?`` when unknown)."""
    return (getattr(value, "path", None) or getattr(value, "_undefined_name", None) or "?")


def is_missing(value) -> bool:
    """No value: :class:`Missing`, ``None``, empty, or Jinja's undefined."""
    if isinstance(value, Missing) or value is None or value == "":
        return True
    return type(value).__name__.endswith("Undefined") and hasattr(value, "_undefined_name")
