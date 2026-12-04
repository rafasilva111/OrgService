"""Spreadsheets: XLSX with openpyxl (streaming), legacy XLS with xlrd."""

from __future__ import annotations

import datetime as dt
import zipfile
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, EncryptedFile
from file_reader_service.core.models import FileResult, Table
from file_reader_service.core.registry import register_reader


def _cell(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    return value


def _trim(rows: list[list]) -> list[list]:
    """Drop trailing empty rows/columns (sheets often report a too-large range)."""
    while rows and all(v in (None, "") for v in rows[-1]):
        rows.pop()
    width = max((i + 1 for r in rows for i, v in enumerate(r) if v not in (None, "")), default=0)
    return [r[:width] for r in rows]


def _sheets_to_result(result: FileResult, sheets, context: ReadContext) -> None:
    """``sheets``: iterable of ``(name, row iterator)``."""
    texts, counts = [], {}
    for index, (name, rows_iter) in enumerate(sheets):
        if index >= context.limits.max_sheets:
            result.warnings.append(f"Only the first {index} sheets were read.")
            break
        rows, truncated = [], False
        for row in rows_iter:
            if len(rows) >= context.limits.max_rows:
                truncated = True
                break
            rows.append([_cell(v) for v in row])
        rows = _trim(rows)
        result.tables.append(Table(rows=rows, name=name, truncated=truncated))
        counts[name] = len(rows)
        if truncated:
            result.warnings.append(f"Sheet {name!r}: only the first {len(rows)} rows were read.")
        texts.append(
            f"# {name}\n"
            + "\n".join("\t".join("" if v is None else str(v) for v in r) for r in rows)
        )
    result.content = "\n\n".join(texts)[: context.limits.max_text_chars]
    result.metadata.update({"sheets": list(counts), "rows_per_sheet": counts})


@register_reader
class XlsxReader(BaseReader):
    formats = ("xlsx",)
    extensions = ("xlsx", "xlsm")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        openpyxl = self.require("openpyxl", package="openpyxl", extra="office")
        result = self.new_result(path, context)
        try:
            # read_only streams rows; data_only gives cached formula results.
            workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        except zipfile.BadZipFile as exc:
            raise CorruptedFile(f"Cannot open the workbook: {exc}") from exc
        except Exception as exc:
            raise CorruptedFile(f"Cannot open the workbook: {exc}") from exc
        try:
            _sheets_to_result(
                result,
                ((ws.title, ws.iter_rows(values_only=True)) for ws in workbook.worksheets),
                context,
            )
            props = workbook.properties
            meta = {
                "title": props.title,
                "creator": props.creator,
                "created": props.created.isoformat() if props.created else None,
                "modified": props.modified.isoformat() if props.modified else None,
            }
            result.metadata.update({k: v for k, v in meta.items() if v})
        finally:
            workbook.close()
        return result


@register_reader
class XlsReader(BaseReader):
    formats = ("xls",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        xlrd = self.require("xlrd", package="xlrd", extra="office")
        result = self.new_result(path, context)
        try:
            book = xlrd.open_workbook(str(path), on_demand=True)
        except xlrd.biffh.XLRDError as exc:
            if "encrypt" in str(exc).lower():
                raise EncryptedFile(f"{path.name} is password protected.") from exc
            raise CorruptedFile(f"Cannot open the workbook: {exc}") from exc
        except Exception as exc:
            raise CorruptedFile(f"Cannot open the workbook: {exc}") from exc

        def rows(sheet):
            for r in range(sheet.nrows):
                out = []
                for cell in sheet.row(r):
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        out.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        out.append(None)
                    else:
                        out.append(cell.value)
                yield out

        try:
            _sheets_to_result(
                result,
                ((s.name, rows(s)) for s in (book.sheet_by_index(i) for i in range(book.nsheets))),
                context,
            )
        finally:
            book.release_resources()
        return result
