"""Turn a detected format into a reader instance."""

from __future__ import annotations

from file_reader_service.core.base import BaseReader
from file_reader_service.core.exceptions import UnsupportedFormat
from file_reader_service.core.registry import ReaderRegistry
from file_reader_service.core.registry import registry as default_registry


class ReaderFactory:
    def __init__(self, registry: ReaderRegistry | None = None):
        self.registry = registry or default_registry

    def create(self, fmt: str) -> BaseReader:
        reader_cls = self.registry.get(fmt)
        if reader_cls is None:
            raise UnsupportedFormat(
                f"No reader for format {fmt!r}. Supported: {', '.join(self.registry.formats())}."
            )
        return reader_cls()
