"""Archives: ZIP (stdlib), 7Z (py7zr), RAR (rarfile + unrar).

Entries are always listed; their bytes are only read when ``recurse=True``, and
only after the whole archive passed the path, count, size and ratio checks.
"""

from __future__ import annotations

import mimetypes
import tempfile
import zipfile
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, EncryptedFile, FileTooLarge
from file_reader_service.core.models import FileResult
from file_reader_service.core.registry import register_reader
from file_reader_service.readers.email import attach
from file_reader_service.utils.validation import check_archive_totals, check_member_name

UNRAR_HINT = "install 'unrar' (or 'unar'/'bsdtar') to extract RAR members"


def _listing(result: FileResult, entries) -> None:
    """``entries``: ``[(name, size, compressed)]`` of files (no folders)."""
    result.metadata.update({
        "entries": [{"name": n, "size": s, "compressed_size": c} for n, s, c in entries],
        "file_count": len(entries),
        "total_size": sum(e[1] for e in entries),
    })
    result.content = "\n".join(n for n, _s, _c in entries)


def _read_members(result, entries, context, read_member) -> None:
    """Read each small-enough member through ``read_member(name) -> bytes``."""
    if not context.recurse:
        return
    for name, size, _compressed in entries:
        if size > context.limits.max_member_bytes:
            result.warnings.append(f"{name}: {size} bytes, larger than max_member_bytes; skipped.")
            continue
        data = read_member(name)
        if len(data) > context.limits.max_member_bytes:  # header lied about the size
            raise FileTooLarge(f"{name} expands beyond max_member_bytes.")
        attach(result, name, data, mimetypes.guess_type(name)[0] or "", context)


@register_reader
class ZipReader(BaseReader):
    formats = ("zip",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise CorruptedFile(f"Not a valid ZIP: {exc}") from exc
        with archive:
            infos = [i for i in archive.infolist() if not i.is_dir()]
            entries = [(check_member_name(i.filename), i.file_size, i.compress_size)
                       for i in infos]
            check_archive_totals(entries, context.limits)
            if any(i.flag_bits & 0x1 for i in infos):
                result.metadata["encrypted"] = True
                if context.recurse:
                    raise EncryptedFile(f"{path.name} has password-protected members.")
            _listing(result, entries)

            def read_member(name):
                with archive.open(name) as handle:  # stream with a hard cap
                    data = handle.read(context.limits.max_member_bytes + 1)
                return data

            try:
                _read_members(result, entries, context, read_member)
            except zipfile.BadZipFile as exc:
                raise CorruptedFile(f"Corrupted ZIP member: {exc}") from exc
        return result


@register_reader
class SevenZipReader(BaseReader):
    formats = ("7z",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        py7zr = self.require("py7zr", package="py7zr", extra="archives")
        result = self.new_result(path, context)
        try:
            archive = py7zr.SevenZipFile(path, mode="r")
        except py7zr.exceptions.PasswordRequired as exc:
            raise EncryptedFile(f"{path.name} is password protected.") from exc
        except Exception as exc:
            raise CorruptedFile(f"Not a valid 7z archive: {exc}") from exc
        with archive:
            infos = [i for i in archive.list() if not i.is_directory]
            entries = [(check_member_name(i.filename), i.uncompressed or 0, i.compressed)
                       for i in infos]
            check_archive_totals(entries, context.limits)
            if archive.needs_password():
                result.metadata["encrypted"] = True
                if context.recurse:
                    raise EncryptedFile(f"{path.name} is password protected.")
            _listing(result, entries)
            if context.recurse and entries:
                with tempfile.TemporaryDirectory(prefix="file_reader_service_7z_") as folder:
                    archive.extractall(path=folder)  # totals were checked above
                    root = Path(folder).resolve()

                    def read_member(name):
                        target = (root / name).resolve()
                        if root not in target.parents:
                            raise CorruptedFile(f"Member escaped the extraction folder: {name}")
                        return target.read_bytes()

                    _read_members(result, entries, context, read_member)
        return result


@register_reader
class RarReader(BaseReader):
    formats = ("rar",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        rarfile = self.require("rarfile", package="rarfile", extra="archives")
        result = self.new_result(path, context)
        try:
            # Listing is pure Python; "strict" turns broken headers into errors
            # instead of an empty listing.
            archive = rarfile.RarFile(str(path), errors="strict")
        except rarfile.PasswordRequired as exc:
            raise EncryptedFile(f"{path.name} is password protected.") from exc
        except rarfile.Error as exc:
            raise CorruptedFile(f"Not a valid RAR archive: {exc}") from exc
        with archive:
            infos = [i for i in archive.infolist() if not i.is_dir()]
            entries = [(check_member_name(i.filename), i.file_size, i.compress_size)
                       for i in infos]
            check_archive_totals(entries, context.limits)
            if archive.needs_password():
                result.metadata["encrypted"] = True
            _listing(result, entries)
            if context.recurse and entries:
                self.require_program("unrar", "unar", "bsdtar", hint=UNRAR_HINT)

                def read_member(name):
                    with archive.open(name) as handle:
                        return handle.read(context.limits.max_member_bytes + 1)

                try:
                    _read_members(result, entries, context, read_member)
                except rarfile.Error as exc:
                    raise CorruptedFile(f"Cannot extract from the RAR: {exc}") from exc
        return result
