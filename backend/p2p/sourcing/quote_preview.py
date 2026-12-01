"""Bounded, inert previews of supplier documents."""

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from importlib import import_module
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import Any
from zipfile import ZipFile

import openpyxl
from openpyxl.utils import get_column_letter

from p2p.ai_steps.evidence import date_spans, number_spans
from p2p.sourcing.legacy_workbook import workbook_rows

ROW_LIMIT = 50
COLUMN_LIMIT = 32
SHEET_LIMIT = 12
TEXT_LIMIT = 200_000
OFFICE_LIMIT = 25 * 1024 * 1024
TEXT_TYPES = {".txt", ".csv", ".tsv", ".md", ".json", ".xml", ".log", ".ini", ".cfg", ".yaml", ".yml"}
_pdf_text_lock = Lock()


@dataclass
class ReadingMarks:
    numbers: set[Decimal] = field(default_factory=set)
    dates: set[date] = field(default_factory=set)

    @classmethod
    def from_reading(cls, reading: dict[str, Any]) -> "ReadingMarks":
        numbers = [reading.get("freight"), reading.get("packing_forwarding")]
        numbers.extend(
            row.get(key)
            for row in reading.get("lines", [])
            for key in ("unit_price", "discount_pct", "gst_rate", "delivery_days")
        )
        valid = reading.get("valid_until")
        return cls(
            {Decimal(str(value)) for value in numbers if value is not None},
            {date.fromisoformat(valid)} if valid else set(),
        )

    def html(self, value: str) -> str:
        if not self.numbers and not self.dates:
            return escape(value)
        spans = [(a, b) for a, b, number in number_spans(value) if number in self.numbers]
        spans.extend((a, b) for a, b, day in date_spans(value) if day in self.dates)
        parts: list[str] = []
        end = 0
        for start, stop in sorted(spans, key=lambda span: (span[0], -span[1])):
            if start < end:
                continue
            parts.extend((escape(value[end:start]), "<mark>", escape(value[start:stop]), "</mark>"))
            end = stop
        return "".join(parts) + escape(value[end:])


class _WordHtml(HTMLParser):
    # Mammoth emits HTML from untrusted documents. Keep only document structure and inline raster images.
    TAGS = {
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "em",
        "b",
        "i",
        "u",
        "s",
        "sub",
        "sup",
        "blockquote",
        "ul",
        "ol",
        "li",
        "table",
        "thead",
        "tbody",
        "tr",
        "td",
        "th",
        "br",
        "hr",
    }

    def __init__(self, marks: ReadingMarks) -> None:
        super().__init__()
        self.marks = marks
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in self.TAGS:
            spans = "".join(
                f' {name}="{value}"'
                for name in ("colspan", "rowspan")
                if tag in ("td", "th") and (value := values.get(name)) and re.fullmatch(r"[0-9]{1,3}", value)
            )
            self.parts.append(f"<{tag}{spans}>")
        elif tag == "img":
            src = values.get("src") or ""
            if re.fullmatch(r"data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+", src):
                self.parts.append(f'<img src="{src}" alt="{escape(values.get("alt") or "")}">')

    def handle_endtag(self, tag: str) -> None:
        if tag in self.TAGS and tag not in {"br", "hr"}:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(self.marks.html(data))


def _check_office(data: bytes) -> None:
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > OFFICE_LIMIT:
            raise ValueError("Office document exceeds the preview limit")


def _docx(data: bytes, marks: ReadingMarks) -> str:
    _check_office(data)
    mammoth = import_module("mammoth")
    parser = _WordHtml(marks)
    parser.feed(mammoth.convert_to_html(io.BytesIO(data), include_embedded_style_map=False).value)
    parser.close()
    return "".join(parser.parts)


def _sheet(name: str, rows: list[tuple[Any, ...]], marks: ReadingMarks, *, legacy: bool = False) -> dict[str, Any]:
    width = min(max((len(row) for row in rows), default=0), COLUMN_LIMIT)
    headers = "".join(f'<th scope="col">{get_column_letter(i + 1)}</th>' for i in range(width))
    body = []
    limited = len(rows) > ROW_LIMIT or any(len(row) > COLUMN_LIMIT for row in rows)
    for i, row in enumerate(rows[:ROW_LIMIT], 1):
        cells = []
        for col in range(width):
            value = row[col] if col < len(row) else None
            label = "" if value is None else str(value)
            limited |= len(label) > 500
            numeric = type(value) in (int, float, Decimal) or (legacy and bool(re.fullmatch(r"-?\d+(?:\.\d+)?", label)))
            css = ' class="num"' if numeric else ""
            cells.append(f"<td{css}>{marks.html(label[:500])}</td>")
        body.append(f'<tr><th scope="row">{i}</th>{"".join(cells)}</tr>')
    return {
        "name": name,
        "html": f'<table><thead><tr><th scope="col">Row</th>{headers}</tr></thead><tbody>{"".join(body)}</tbody></table>',
        "limited": limited,
    }


def _workbook(data: bytes, marks: ReadingMarks, *, legacy: bool) -> dict[str, Any]:
    if legacy:
        legacy_sheets = list(islice(workbook_rows(data), SHEET_LIMIT + 1))
        return {
            "sheets": [
                _sheet(name, list(map(tuple, rows[: ROW_LIMIT + 1])), marks, legacy=True)
                for name, rows in legacy_sheets[:SHEET_LIMIT]
            ],
            "limited": len(legacy_sheets) > SHEET_LIMIT,
        }
    _check_office(data)
    book = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True, keep_links=False)
    try:
        sheets = []
        for sheet in book.worksheets[:SHEET_LIMIT]:
            rows = list(
                sheet.iter_rows(
                    max_row=min(sheet.max_row or ROW_LIMIT + 1, ROW_LIMIT + 1),
                    max_col=min(sheet.max_column or COLUMN_LIMIT + 1, COLUMN_LIMIT + 1),
                    values_only=True,
                )
            )
            sheets.append(_sheet(sheet.title, rows, marks))
        return {"sheets": sheets, "limited": len(book.worksheets) > SHEET_LIMIT}
    finally:
        book.close()


def pdf_excerpt(data: bytes, marks: ReadingMarks) -> str:
    """Find text matches for older drafts created before excerpts were retained."""
    if not (marks.numbers or marks.dates):
        return ""
    try:
        pdfium = import_module("pypdfium2")
        with _pdf_text_lock:
            pdf = pdfium.PdfDocument(data)
            try:
                parts = []
                for index in range(min(len(pdf), 10)):
                    html = marks.html(pdf[index].get_textpage().get_text_range()[:20_000])
                    if "<mark>" in html:
                        parts.append(f"Page {index + 1}\n{html}")
                return "\n\n".join(parts)
            finally:
                pdf.close()
    except Exception:  # noqa: BLE001 - the original PDF can still be shown
        return ""


def file_preview(data: bytes, filename: str, marks: ReadingMarks) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf" and data.startswith(b"%PDF-"):
        return {"type": "pdf"}
    if suffix in TEXT_TYPES:
        return {
            "type": "text",
            "html": marks.html(data[:TEXT_LIMIT].decode("utf-8-sig", errors="replace")),
            "limited": len(data) > TEXT_LIMIT,
        }
    try:
        if suffix == ".docx":
            return {"type": "html", "html": _docx(data, marks)}
        if suffix in {".xlsx", ".xls"}:
            return {"type": "workbook", **_workbook(data, marks, legacy=suffix == ".xls")}
    except Exception:  # noqa: BLE001 - malformed files and unavailable converters fall back to the original
        return {"type": "unsupported", "message": "This file could not be previewed."}
    return {"type": "unsupported", "message": "Preview is unavailable for this file type."}
