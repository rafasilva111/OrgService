"""Exception hierarchy: catch :class:`FileReaderError` for "any reading problem"."""

from __future__ import annotations


class FileReaderError(Exception):
    """Base class of every error raised by file_reader_service."""


class FileNotReadable(FileReaderError):
    """The path does not exist, is not a regular file or cannot be opened."""


class UnsupportedFormat(FileReaderError):
    """No registered reader handles this file's format."""


class DetectionMismatch(FileReaderError):
    """Strict mode: the extension says one format, the file content another."""

    def __init__(self, message: str, *, by_extension: str, by_content: str):
        super().__init__(message)
        self.by_extension = by_extension
        self.by_content = by_content


class FileTooLarge(FileReaderError):
    """The file (or an archive member / decompressed total) exceeds a limit."""


class CorruptedFile(FileReaderError):
    """The file claims a format but cannot be parsed as it."""


class EncryptedFile(FileReaderError):
    """The file is password protected."""


class SecurityError(FileReaderError):
    """The file looks hostile: path traversal, decompression bomb, …"""


class MissingDependency(FileReaderError):
    """An optional Python library or an external program is not installed."""

    def __init__(self, message: str, *, dependency: str, hint: str = ""):
        super().__init__(f"{message} ({hint})" if hint else message)
        self.dependency = dependency
        self.hint = hint
