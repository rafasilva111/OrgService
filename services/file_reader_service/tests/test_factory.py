"""Registry, factory and the facade's public behaviour."""

import pytest

from file_reader_service import (
    BaseReader,
    FileNotReadable,
    FileReader,
    FileResult,
    FileTooLarge,
    Limits,
    ReaderFactory,
    ReaderRegistry,
    UnsupportedFormat,
    register_reader,
    registry,
)
from file_reader_service.readers.text import TextReader


def test_factory_creates_registered_reader():
    assert isinstance(ReaderFactory().create("text"), TextReader)
    with pytest.raises(UnsupportedFormat):
        ReaderFactory().create("nope")


def test_isolated_registry_without_builtins():
    local = ReaderRegistry(builtins=False)
    assert local.formats() == []
    local.register(TextReader)
    assert local.get("markdown") is TextReader
    with pytest.raises(ValueError):
        local.register(TextReader, replace=False)
    with pytest.raises(TypeError):
        local.register(object)


def test_custom_reader_can_be_registered_and_replaces_builtin(tmp_path):
    original = registry.get("log")

    @register_reader
    class ShoutingLogReader(BaseReader):
        formats = ("log",)

        def read(self, path, context):
            result = self.new_result(path, context)
            result.content = path.read_text().upper()
            return result

    try:
        path = tmp_path / "app.log"
        path.write_text("quiet")
        assert FileReader.read(path).content == "QUIET"
    finally:
        registry.register(original)
    assert FileReader.read(path).content == "quiet"


def test_supports_by_extension():
    assert TextReader().supports(".MD") and not TextReader().supports("pdf")


def test_missing_and_directory_paths(tmp_path):
    with pytest.raises(FileNotReadable):
        FileReader.read(tmp_path / "missing.txt")
    with pytest.raises(FileNotReadable):
        FileReader.read(tmp_path)


def test_size_limit(tmp_path):
    path = tmp_path / "big.txt"
    path.write_bytes(b"x" * 2000)
    with pytest.raises(FileTooLarge):
        FileReader.read(path, limits=Limits(max_file_bytes=1000))


def test_read_bytes_uses_only_the_name(tmp_path):
    result = FileReader.read_bytes(b"hello", "../../etc/evil.txt")
    assert isinstance(result, FileResult)
    assert result.filename == "evil.txt" and result.content == "hello"


def test_to_dict_hides_bytes():
    from file_reader_service import Attachment

    result = FileResult("a.zip", "zip", "application/zip",
                        attachments=[Attachment("x", 3, data=b"abc")])
    assert result.to_dict()["attachments"][0]["data"] == "<3 bytes>"
    assert result.to_dict(include_bytes=True)["attachments"][0]["data"] == b"abc"
