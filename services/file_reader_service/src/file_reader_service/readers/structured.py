"""JSON, XML, YAML and CSV."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, FileTooLarge
from file_reader_service.core.models import FileResult, Table
from file_reader_service.core.registry import register_reader
from file_reader_service.readers.text import read_text_file


def _full_text(path: Path, context: ReadContext) -> tuple[str, str]:
    """Structured formats can't be parsed when cut: refuse instead of truncating."""
    text, encoding, truncated = read_text_file(path, context)
    if truncated:
        raise FileTooLarge(
            f"{path.name} exceeds max_text_chars ({context.limits.max_text_chars}); "
            "structured files are not parsed partially."
        )
    return text, encoding


def _summary(value) -> dict:
    if isinstance(value, dict):
        return {"type": "object", "keys": list(value)[:100], "size": len(value)}
    if isinstance(value, list):
        return {"type": "array", "size": len(value)}
    return {"type": type(value).__name__}


@register_reader
class JsonReader(BaseReader):
    formats = ("json",)
    extensions = ("json", "geojson")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        text, encoding = _full_text(path, context)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CorruptedFile(f"Invalid JSON at line {exc.lineno}: {exc.msg}") from exc
        result.data = data
        result.content = text
        result.metadata.update({"encoding": encoding, **_summary(data)})
        if isinstance(data, list) and data and all(isinstance(r, dict) for r in data):
            header = list(dict.fromkeys(k for row in data for k in row))
            rows = data[: context.limits.max_rows]
            result.tables.append(
                Table(
                    rows=[[row.get(k) for k in header] for row in rows],
                    header=header,
                    truncated=len(data) > len(rows),
                )
            )
        return result


@register_reader
class YamlReader(BaseReader):
    formats = ("yaml",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        yaml = self.require("yaml", package="PyYAML", extra="data")
        result = self.new_result(path, context)
        text, encoding = _full_text(path, context)
        try:
            documents = list(yaml.safe_load_all(text))  # safe: no arbitrary objects
        except yaml.YAMLError as exc:
            raise CorruptedFile(f"Invalid YAML: {exc}") from exc
        result.data = documents[0] if len(documents) == 1 else documents
        result.content = text
        result.metadata.update(
            {"encoding": encoding, "documents": len(documents), **_summary(result.data)}
        )
        return result


@register_reader
class XmlReader(BaseReader):
    formats = ("xml",)
    extensions = ("xml", "xsd", "svg", "rss", "atom")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        etree = self.require("lxml.etree", package="lxml", extra="data")
        result = self.new_result(path, context)
        # No entity expansion, DTD loading or network: no XXE / billion laughs.
        parser = etree.XMLParser(
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
            huge_tree=False,
            remove_comments=True,
        )
        try:
            tree = etree.parse(str(path), parser)
        except etree.XMLSyntaxError as exc:
            raise CorruptedFile(f"Invalid XML: {exc}") from exc
        root = tree.getroot()
        text = " ".join(t.strip() for t in root.itertext() if t and t.strip())
        limit = context.limits.max_text_chars
        result.content = text[:limit]
        if len(text) > limit:
            result.warnings.append(f"Text truncated to {limit} characters.")
        result.data = root
        result.metadata.update(
            {
                "root": etree.QName(root).localname,
                "namespaces": {k or "": v for k, v in (root.nsmap or {}).items()},
                "elements": sum(1 for _ in root.iter()),
                "encoding": tree.docinfo.encoding,
            }
        )
        return result


@register_reader
class CsvReader(BaseReader):
    formats = ("csv",)
    extensions = ("csv", "tsv")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        text, encoding, truncated = read_text_file(path, context)
        sample = text[:20_000]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
        try:
            has_header = csv.Sniffer().has_header(sample) if sample.strip() else False
        except csv.Error:
            has_header = False

        rows, max_rows, cut = [], context.limits.max_rows, truncated
        try:
            for row in csv.reader(io.StringIO(text), dialect):
                if len(rows) >= max_rows + (1 if has_header else 0):
                    cut = True
                    break
                rows.append(row)
        except csv.Error as exc:
            raise CorruptedFile(f"Invalid CSV: {exc}") from exc
        header = rows[0] if has_header and rows else None
        body = rows[1:] if header is not None else rows
        result.tables.append(Table(rows=body, header=header, name=path.stem, truncated=cut))
        result.content = text
        result.metadata.update(
            {
                "encoding": encoding,
                "delimiter": dialect.delimiter,
                "rows": len(body),
                "columns": max((len(r) for r in rows), default=0),
                "has_header": header is not None,
            }
        )
        if cut:
            result.warnings.append(f"Only the first {len(body)} rows were read.")
        return result
