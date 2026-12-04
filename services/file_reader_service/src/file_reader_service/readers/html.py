"""HTML with BeautifulSoup: visible text, title, links, tables."""

from __future__ import annotations

from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.models import FileResult, Table
from file_reader_service.core.registry import register_reader
from file_reader_service.readers.text import read_text_file

_INVISIBLE = ("script", "style", "noscript", "template", "head", "svg", "iframe")
_BLOCKS = (
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "header",
    "footer",
    "blockquote",
    "pre",
    "table",
    "ul",
    "ol",
)


def html_to_text(html: str) -> str:
    """Visible text of an HTML fragment (used for email bodies too)."""
    bs4 = BaseReader.require("bs4", package="beautifulsoup4", extra="html")
    soup = bs4.BeautifulSoup(html, _parser())
    return _visible_text(soup)


def _parser() -> str:
    try:
        import lxml  # noqa: F401

        return "lxml"
    except ImportError:
        return "html.parser"


def _visible_text(soup) -> str:
    for tag in soup(_INVISIBLE):
        tag.decompose()
    for tag in soup.find_all(_BLOCKS):
        tag.insert_before("\n")
    lines = (" ".join(line.split()) for line in soup.get_text().splitlines())
    return "\n".join(line for line in lines if line)


@register_reader
class HtmlReader(BaseReader):
    formats = ("html",)
    extensions = ("html", "htm", "xhtml")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        bs4 = self.require("bs4", package="beautifulsoup4", extra="html")
        result = self.new_result(path, context)
        html, encoding, truncated = read_text_file(path, context)
        soup = bs4.BeautifulSoup(html, _parser())
        title = soup.title.get_text(strip=True) if soup.title else ""
        description = ""
        tag = soup.find("meta", attrs={"name": "description"})
        if tag is not None:
            description = tag.get("content", "")
        links = [a.get("href") for a in soup.find_all("a", href=True)]
        for index, table in enumerate(soup.find_all("table"), start=1):
            rows = [
                [cell.get_text(" ", strip=True) for cell in tr.find_all(["td", "th"])]
                for tr in table.find_all("tr")
            ]
            header = None
            first = table.find("tr")
            if first is not None and first.find("th") and not first.find("td"):
                header, rows = rows[0], rows[1:]
            result.tables.append(
                Table(rows=rows[: context.limits.max_rows], header=header, name=f"Table {index}")
            )
        lang = soup.html.get("lang", "") if soup.html else ""
        result.content = _visible_text(soup)
        result.metadata.update(
            {
                "encoding": encoding,
                "title": title,
                "description": description,
                "language": lang,
                "links": links[:1000],
                "link_count": len(links),
                "truncated": truncated,
            }
        )
        if truncated:
            result.warnings.append("HTML truncated at max_text_chars before parsing.")
        return result
