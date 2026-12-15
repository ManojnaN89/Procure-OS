"""Document parsing: PDF, scans, Word, Excel and CSV into text and tables with page positions.

PDF, Word and images go through Docling (with RapidOCR for scans). Excel and CSV are read directly so the cell
values stay exact; an HTML page (a mailed invoice) is reduced to its visible text locally. The original file is stored separately by the file store; this only reads it.
"""

import csv
import io
import re
import threading
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import openpyxl

INFLATED_LIMIT = 25 * 1024 * 1024  # an Excel file whose parts unzip to more than this is refused (a zip bomb)
ROW_LIMIT = 100_000  # rows read from one workbook, over all its sheets

_converter: Any = None
_lock = threading.Lock()


@dataclass
class ParsedTable:
    rows: list[list[str]]
    page: int | None = None
    sheet: str | None = None


@dataclass
class ParsedDocument:
    text: str
    tables: list[ParsedTable] = field(default_factory=list)
    pages: dict[int, str] = field(default_factory=dict)  # page number to the text found on that page
    engine: str = ""


class UnsupportedDocument(Exception):
    pass


class TooLarge(UnsupportedDocument):
    """The file unzips past the limit or has more rows than are read."""


def inflated_size(data: bytes) -> int:
    """What an Office file (a zip) would unzip to, from its own directory, before anything is unzipped."""
    with ZipFile(io.BytesIO(data)) as archive:
        return sum(entry.file_size for entry in archive.infolist())


def _docling() -> Any:
    global _converter
    with _lock:
        if _converter is None:
            from docling.document_converter import DocumentConverter  # noqa: PLC0415 - heavy import, only when needed

            _converter = DocumentConverter()
        return _converter


def _parse_docling(data: bytes, filename: str) -> ParsedDocument:
    from docling.datamodel.base_models import DocumentStream  # noqa: PLC0415

    result = _docling().convert(DocumentStream(name=filename, stream=io.BytesIO(data)))
    doc = result.document
    pages: dict[int, list[str]] = {}
    for item, _level in doc.iterate_items():
        text = getattr(item, "text", None)
        prov = getattr(item, "prov", None)
        if text and prov:
            pages.setdefault(prov[0].page_no, []).append(text)
    tables = []
    for table in doc.tables:
        frame = table.export_to_dataframe(doc)
        rows = [[str(c) for c in frame.columns], *[[str(c) for c in row] for row in frame.values.tolist()]]
        page = table.prov[0].page_no if table.prov else None
        tables.append(ParsedTable(rows=rows, page=page))
        if page is not None:
            pages.setdefault(page, []).extend(" | ".join(row) for row in rows)
    return ParsedDocument(
        text=doc.export_to_markdown(),
        tables=tables,
        pages={p: "\n".join(lines) for p, lines in sorted(pages.items())},
        engine="docling",
    )


def _parse_xlsx(data: bytes) -> ParsedDocument:
    if inflated_size(data) > INFLATED_LIMIT:
        raise TooLarge("the Excel file is too large to read")
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    tables, parts = [], []
    read = 0
    try:
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                read += 1
                if read > ROW_LIMIT:
                    raise TooLarge(f"the Excel file has more than {ROW_LIMIT:,} rows")
                rows.append(["" if c is None else str(c) for c in row])
            rows = [r for r in rows if any(c.strip() for c in r)]
            if rows:
                tables.append(ParsedTable(rows=rows, sheet=ws.title))
                parts.append(f"## {ws.title}\n" + "\n".join(" | ".join(r) for r in rows))
    finally:
        wb.close()
    return ParsedDocument(text="\n\n".join(parts), tables=tables, engine="openpyxl")


def _parse_csv(data: bytes) -> ParsedDocument:
    text = data.decode("utf-8-sig", errors="replace")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    return ParsedDocument(text="\n".join(" | ".join(r) for r in rows), tables=[ParsedTable(rows=rows)], engine="csv")


def read_text(data: bytes) -> str:
    """A plain text file as written: UTF-8 (or the Windows code page an Indian mail client saves), lines kept."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


class _HtmlText(HTMLParser):
    """The visible text of an HTML page: a block ends a line, a table cell is divided from the next by ' | '."""

    BLOCKS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "hr"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.hidden += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.hidden = max(self.hidden - 1, 0)
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def _parse_html(data: bytes) -> ParsedDocument:
    """The text of an HTML page (a mailed invoice), read locally with the standard library; nothing is fetched or run."""
    reader = _HtmlText()
    reader.feed(read_text(data))
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip(" |") for line in "".join(reader.parts).split("\n")]
    return ParsedDocument(text="\n".join(line for line in lines if line.strip()), engine="html")


def parse_document(data: bytes, filename: str) -> ParsedDocument:
    suffix = Path(filename).suffix.lower()
    if suffix in (".html", ".htm"):
        return _parse_html(data)
    if suffix in (".xlsx", ".xlsm"):
        return _parse_xlsx(data)
    if suffix in (".csv", ".txt"):
        return _parse_csv(data)
    if suffix in (".pdf", ".docx", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
        return _parse_docling(data, filename)
    raise UnsupportedDocument(f"cannot read '{suffix or filename}' files")
