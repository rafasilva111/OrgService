import pytest

from file_reader_service import CorruptedFile, FileReader, FileTooLarge, Limits


def write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def test_text_utf8_and_metadata(tmp_path):
    result = FileReader.read(write(tmp_path, "a.txt", "olá\nmundo\n"))
    assert result.content == "olá\nmundo\n"
    assert result.metadata["encoding"] == "utf-8" and result.metadata["lines"] == 3


def test_text_encodings(tmp_path):
    assert FileReader.read(write(tmp_path, "bom.txt", b"\xef\xbb\xbfhi")).content == "hi"
    utf16 = FileReader.read(write(tmp_path, "u16.txt", "ação".encode("utf-16")))
    assert utf16.content == "ação" and utf16.metadata["encoding"] == "utf-16"
    latin = FileReader.read(write(tmp_path, "l.txt", "Câmara Municipal de Évora".encode("cp1252")))
    assert "Évora" in latin.content and latin.metadata["encoding"] != "utf-8"


def test_text_truncation_keeps_multibyte_characters(tmp_path):
    result = FileReader.read(write(tmp_path, "t.txt", "ã" * 50), limits=Limits(max_text_chars=10))
    assert result.content == "ã" * 10 and result.metadata["truncated"] and result.warnings


def test_markdown_headings(tmp_path):
    result = FileReader.read(write(tmp_path, "r.md", "# One\ntext\n## Two ##\n"))
    assert result.format == "markdown"
    assert result.metadata["headings"] == [{"level": 1, "text": "One"}, {"level": 2, "text": "Two"}]


def test_json(tmp_path):
    result = FileReader.read(write(tmp_path, "d.json", '[{"a": 1, "b": 2}, {"a": 3, "c": 4}]'))
    assert result.data[1]["c"] == 4 and result.metadata["type"] == "array"
    table = result.tables[0]
    assert table.header == ["a", "b", "c"] and table.rows[1] == [3, None, 4]
    with pytest.raises(CorruptedFile):
        FileReader.read(write(tmp_path, "bad.json", '{"a": '))


def test_structured_files_are_never_parsed_partially(tmp_path):
    with pytest.raises(FileTooLarge):
        FileReader.read(write(tmp_path, "d.json", '{"a": "' + "x" * 50 + '"}'),
                        limits=Limits(max_text_chars=10))


def test_yaml_is_safe_and_multi_document(tmp_path):
    result = FileReader.read(write(tmp_path, "c.yaml", "a: 1\n---\nb: [1, 2]\n"))
    assert result.data == [{"a": 1}, {"b": [1, 2]}] and result.metadata["documents"] == 2
    with pytest.raises(CorruptedFile):  # safe_load refuses Python objects
        FileReader.read(write(tmp_path, "evil.yaml", "!!python/object/apply:os.system ['id']"))


def test_xml_text_and_root(tmp_path):
    result = FileReader.read(write(tmp_path, "x.xml",
                                   '<?xml version="1.0"?><r xmlns="urn:x"><a>one</a><b>two</b></r>'))
    assert result.content == "one two"
    assert result.metadata["root"] == "r" and result.metadata["namespaces"] == {"": "urn:x"}


def test_xml_external_entities_are_not_expanded(tmp_path):
    secret = write(tmp_path, "secret.txt", "TOP-SECRET")
    xxe = (f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file://{secret}">]>'
           "<r>&x;</r>")
    result = FileReader.read(write(tmp_path, "xxe.xml", xxe))
    assert "TOP-SECRET" not in result.content


def test_xml_billion_laughs_is_harmless(tmp_path):
    lol = ('<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa">'
           '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
           ']><l>&c;</l>')
    result = FileReader.read(write(tmp_path, "lol.xml", lol))
    assert len(result.content) < 1000


def test_xml_corrupted(tmp_path):
    with pytest.raises(CorruptedFile):
        FileReader.read(write(tmp_path, "b.xml", "<r><a></r>"))


def test_csv_dialect_header_and_rows(tmp_path):
    result = FileReader.read(write(tmp_path, "p.csv", "nome;valor\nAna;10\nRui;20\n"))
    table = result.tables[0]
    assert result.metadata["delimiter"] == ";" and table.header == ["nome", "valor"]
    assert table.rows == [["Ana", "10"], ["Rui", "20"]]


def test_csv_row_limit(tmp_path):
    body = "a,b\n" + "".join(f"{i},{i * 2}\n" for i in range(50))
    result = FileReader.read(write(tmp_path, "n.csv", body), limits=Limits(max_rows=5))
    assert len(result.tables[0].rows) == 5 and result.tables[0].truncated and result.warnings
