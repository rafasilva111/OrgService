"""Which reader handles which format. New readers register without touching others."""

from __future__ import annotations

import importlib
import threading

from file_reader_service.core.base import BaseReader

BUILTIN_MODULES = (
    "file_reader_service.readers.text",
    "file_reader_service.readers.structured",
    "file_reader_service.readers.pdf",
    "file_reader_service.readers.word",
    "file_reader_service.readers.excel",
    "file_reader_service.readers.powerpoint",
    "file_reader_service.readers.image",
    "file_reader_service.readers.html",
    "file_reader_service.readers.email",
    "file_reader_service.readers.archive",
)


class ReaderRegistry:
    def __init__(self, *, builtins: bool = True):
        self._readers: dict[str, type[BaseReader]] = {}
        self._builtins = builtins
        self._loaded = not builtins
        self._lock = threading.Lock()

    def register(self, reader_cls: type[BaseReader], *, replace: bool = True):
        if not (isinstance(reader_cls, type) and issubclass(reader_cls, BaseReader)):
            raise TypeError("Readers must subclass BaseReader.")
        if not reader_cls.formats:
            raise ValueError(f"{reader_cls.__name__} declares no formats.")
        for fmt in reader_cls.formats:
            if not replace and fmt in self._readers:
                raise ValueError(f"Format {fmt!r} already has {self._readers[fmt].__name__}.")
            self._readers[fmt] = reader_cls
        return reader_cls

    def unregister(self, fmt: str) -> None:
        self._ensure_loaded()
        self._readers.pop(fmt, None)

    def get(self, fmt: str) -> type[BaseReader] | None:
        self._ensure_loaded()
        return self._readers.get(fmt)

    def formats(self) -> list[str]:
        self._ensure_loaded()
        return sorted(self._readers)

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            # Built-ins first, so user registrations made earlier still win.
            user = dict(self._readers)
            for module in BUILTIN_MODULES:
                importlib.import_module(module)
            self._readers.update(user)
            self._loaded = True


#: The process-wide registry used by ``FileReader``.
registry = ReaderRegistry()


def register_reader(reader_cls: type[BaseReader]) -> type[BaseReader]:
    """Class decorator: ``@register_reader class MyReader(BaseReader): …``.

    ``register`` never triggers loading the built-ins, so built-in modules can
    use this decorator while they are being imported."""
    registry.register(reader_cls)
    return reader_cls
