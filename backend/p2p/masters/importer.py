"""Import the master data of a company from a dataset folder (the generated demo data, or a client's own files in the same layout).

Every row is read, converted to its column type and checked: keys present and unique, references to other tables
resolve, GSTIN and PAN are well formed, dates run forward, amounts make sense. A row that fails is left out and reported
with the file, the line and the reason; a row that loads but deserves a look (an HSN code the directory does not know) is
reported as a warning. Nothing is written when a dry run is asked for.

The first import of a company (no import before, no supplier and no item yet: the company being set up) replaces its
masters in one transaction. Every later import matches rows by key and changes only what `import_rules` allows
(`upsert`): it never deletes, and what a second person decides stays as it is (task 0.6, DF-16, D-22).
"""

import csv
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import column_match, quantities
from p2p.formulas.calendar import business_today
from p2p.formulas.gstin import is_valid_gstin, is_valid_pan, state_of_gstin
from p2p.formulas.suppliers import LABELS as DOCUMENT_LABELS
from p2p.masters import bom_import, upsert
from p2p.masters.report import ImportReport, Problem, RowChange
from p2p.masters.schema import TABLES, Table, label, upload_title
from p2p.platform import audit, company_state, input_policy, reference, settings
from p2p.platform.sod import Actor

__all__ = ["ImportReport", "Problem", "RowChange", "import_masters", "read_table"]


def _cast(value: str, sql_type: str, field: str = "Value") -> Any:
    value = value.strip()
    if value == "":
        return None
    base = sql_type.split("(")[0]
    if base == "text":
        return value
    if base == "boolean":  # client files often say Yes/No, Y/N or 1/0
        word = value.lower()
        if word not in ("true", "false", "yes", "no", "y", "n", "1", "0"):
            raise ValueError(f"{field} must be yes or no.")
        return word in ("true", "yes", "y", "1")
    if base in ("integer", "bigint"):
        maximum = 2**31 - 1 if base == "integer" else 2**63 - 1
        return quantities.integer(value, field, minimum=-maximum, maximum=maximum)
    if base == "numeric":
        precision, places = (
            map(int, sql_type.removeprefix("numeric(").removesuffix(")").split(",")) if "(" in sql_type else (18, 4)
        )
        return quantities.number(
            value, field, places=places, maximum=Decimal(10) ** (precision - places) - Decimal(1).scaleb(-places)
        )
    if base == "date":
        return quantities.day(value, field)
    if base == "timestamptz":
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{field} must be a date and time in ISO format.") from None
    raise ValueError(f"unknown column type {sql_type}")


# ---- business checks, per table: return a reason to reject the row, or None -----------------


def _check_gstin(row: dict[str, Any]) -> str | None:
    value, expected = row.get("gstin"), row.get("state_code")
    state = state_of_gstin(value or "")
    if len(state) == 2 and state.isdecimal() and expected and expected != state:
        return f"State code {expected} does not match the GSTIN state {state}."
    if value and not is_valid_gstin(value):
        return f"'{value}' is not a valid GSTIN. Check the number on the GST certificate."
    return None


def _check_supplier(r: dict[str, Any]) -> str | None:
    if reason := _check_gstin(r):
        return reason
    if r.get("pan") and not is_valid_pan(r["pan"]):
        return f"'{r['pan']}' is not a valid PAN. Check the number on the PAN card."
    if r.get("status") and r["status"] not in SUPPLIER_STATUSES:
        return f"status '{r['status']}' must be one of {', '.join(SUPPLIER_STATUSES)}"
    return None


def _check_dates(r: dict[str, Any], start: str, end: str) -> str | None:
    if r.get(start) and r.get(end) and r[end] < r[start]:
        return f"{label(end)} {r[end]} is before {label(start).lower()} {r[start]}"
    return None


def _check_contract(row: dict[str, Any]) -> str | None:
    from p2p.masters.documents_and_contracts import TYPES

    if row.get("type") not in TYPES:
        return f"contract type must be one of {', '.join(TYPES)}"
    if not row.get("supplier_code") or not row.get("valid_from"):
        return "A contract needs a supplier code and a start date."
    if row.get("max_value") is not None and row["max_value"] <= 0:
        return "contract ceiling must be above zero"
    return _check_dates(row, "valid_from", "valid_to")


def _check_price_record(r: dict[str, Any]) -> str | None:
    if r.get("price") is not None and r["price"] <= 0:
        return f"price {r['price']} must be above zero"
    r["version"] = r.get("version") or 1  # a file without versions: every price is version 1, in force
    r["status"] = r.get("status") or "active"
    if r["status"] not in ("active", "draft"):
        return f"status '{r['status']}' must be active or draft (a draft waits for a second person to activate it)"
    if r["version"] < 1:
        return "version must be 1 or more"
    return _check_dates(r, "valid_from", "valid_to")


def _check_item_location(r: dict[str, Any]) -> str | None:
    if r.get("min_qty") is not None and r.get("max_qty") is not None and r["max_qty"] < r["min_qty"]:
        return f"max_qty {r['max_qty']} is below min_qty {r['min_qty']}"
    for col in ("reorder_point", "safety_stock", "order_qty"):
        if r.get(col) is not None and r[col] < 0:
            return f"{col} must not be negative"
    return None


def _check_item(r: dict[str, Any]) -> str | None:
    """The ERP's own item fields (0214). A file that does not carry them says nothing: the item is bought and the rest
    stays empty, so the datasets written before they existed still load."""
    r["make_or_buy"] = r.get("make_or_buy") or "buy"
    if r["make_or_buy"] not in ("make", "buy", "subcontract"):
        return f"Make or buy must be Make, Buy or Subcontract. The file has '{r['make_or_buy']}'."
    if r["make_or_buy"] == "subcontract" and not r.get("subcontractor_code"):
        return "A subcontract item needs its subcontractor: fill in Subcontractor code with the supplier who makes it."
    if r["make_or_buy"] != "subcontract" and (
        r.get("subcontractor_code") or r.get("subcontract_lead_days") is not None
    ):
        return "Subcontractor code and subcontract lead days are only for a subcontract item."
    if r.get("subcontract_lead_days") is not None and r["subcontract_lead_days"] < 0:
        return "Subcontract lead days must be zero or more."
    if r.get("kind") and r["kind"] not in {"goods", "service"}:
        return f"Item kind '{r['kind']}' must be Goods or Service."
    for col in ("low_level_code", "lot_size_min", "moq", "standard_price"):
        if r.get(col) is not None and r[col] < 0:
            return f"{label(col)} must be zero or more."
    if r.get("shelf_life_days") is not None and r["shelf_life_days"] < 0:
        return "Shelf life days must be zero or more."
    return None


def _check_document(row: dict[str, Any]) -> str | None:
    if row.get("doc_type") not in DOCUMENT_LABELS:
        return f"Document type '{row['doc_type']}' is not accepted. Use {', '.join(DOCUMENT_LABELS.values())}."
    return _check_dates(row, "issued_on", "expires_on")


def _check_standard_price(row: dict[str, Any]) -> str | None:
    row["status"] = row.get("status") or "active"
    if row["status"] != "active":
        return "Upload an active opening standard price. Use Standard prices for later versions."
    if row["price"] is not None and row["price"] < 0:
        return "Standard price must be zero or more."
    return _check_dates(row, "effective_from", "effective_to")


def _check_pincode(r: dict[str, Any]) -> str | None:
    if r.get("pincode") and not (len(r["pincode"]) == 6 and r["pincode"].isdigit()):
        return f"pincode '{r['pincode']}' is not 6 digits"
    return None


def _check_tolerance(r: dict[str, Any]) -> str | None:
    r["version"] = r.get("version") or 1  # a file without versions: the company's tolerances are version 1
    return None


def _check_scope(r: dict[str, Any]) -> str | None:
    if (r.get("location_code") is None) == (r.get("region_code") is None):
        return "a scope row names one location or one region, not both and not neither"
    return None


def _check_benchmark(r: dict[str, Any]) -> str | None:
    if r.get("price") is not None and r["price"] <= 0:
        return f"price {r['price']} must be above zero"
    r["status"] = r.get("status") or "unverified"
    r["basis"] = r.get("basis") or "delivered"
    if r["status"] not in ("unverified", "verified", "rejected"):
        return f"status '{r['status']}' must be unverified, verified or rejected"
    if r["status"] == "verified" and not r.get("verified_by"):
        return "a verified benchmark names who verified it"
    if r.get("verified_by") and r["verified_by"] == r.get("entered_by"):
        return "a benchmark is verified by someone other than who entered it"
    return None


# files a dataset may leave out: the table then keeps what it has (tolerance version 1 and the price threshold rule
# from setting up the company; no regions, scopes, flags or benchmarks)
OPTIONAL_FILES = frozenset(
    {
        "tolerance_version",
        "region",
        "supplier_category_scope",
        "supplier_flag",
        "price_threshold_rule",
        "market_benchmark",
        "budget_period_lock",
        "forward_buy_rule",
    }
)
SUPPLIER_STATUSES = ("draft", "active", "blocked", "prospect")

CHECKS: dict[str, Callable[[dict[str, Any]], str | None]] = {
    "item": _check_item,
    "supplier": _check_supplier,
    "supplier_document": _check_document,
    "item_standard_price": _check_standard_price,
    "location": lambda r: _check_gstin(r) or _check_pincode(r),
    "supplier_address": lambda r: _check_gstin(r) or _check_pincode(r),
    "gst_registration": _check_gstin,
    "price_record": _check_price_record,
    "contract": _check_contract,
    "tolerance": _check_tolerance,
    "supplier_category_scope": _check_scope,
    "market_benchmark": _check_benchmark,
    "price_threshold_rule": lambda r: _check_dates(r, "effective_from", "effective_to"),
    "item_location": _check_item_location,
    "budget": lambda r: (
        "amount must not be negative"
        if r.get("amount") is not None and r["amount"] < 0
        else "a budget belongs to a cost centre or to a location, not both and not neither"
        if (r.get("cost_centre_code") is None) == (r.get("location_code") is None)
        else None
    ),
}


_MIDNIGHT = datetime.min.time()
_FILE_CELLS = 750_000


def _cell_text(value: Any) -> str:
    """An Excel cell as the text a CSV file would hold, so one reading code serves both and money never passes through a float
    more than Excel itself stored it (its own shortest text, e.g. 129.99)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == _MIDNIGHT else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return str(value).strip()


def _read_xlsx(
    path: Path, *, lines: list[int] | None = None, max_rows: int | None = None
) -> tuple[list[str], list[dict[str, str]]]:
    """The first sheet of an Excel file: the first row names the columns, the rows after it are the data."""
    import openpyxl

    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book.worksheets[0]
        if max_rows is not None and ((sheet.max_row or 0) > max_rows + 1 or (sheet.max_column or 0) > 256):
            raise MappingError(f"A spreadsheet can have at most {max_rows:,} data rows and 256 columns.")
        rows = sheet.iter_rows(values_only=True)
        names = [_cell_text(cell) for cell in next(rows, ())]
        body: list[dict[str, str]] = []
        for line, row in enumerate(rows, start=2):
            if max_rows is not None and (line > max_rows + 1 or len(row) > 256):
                raise MappingError(f"A spreadsheet can have at most {max_rows:,} data rows and 256 columns.")
            if any(cell is not None for cell in row):
                if max_rows is not None and (len(body) + 1) * len(names) > _FILE_CELLS:
                    raise MappingError("The spreadsheet has too many cells. Split it into smaller files.")
                body.append(dict(zip(names, (_cell_text(cell) for cell in row), strict=False)))
                if lines is not None:
                    lines.append(line)
    finally:
        book.close()
    return names, body


def _read_csv(
    path: Path, *, lines: list[int] | None = None, max_rows: int | None = None
) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        names = list(reader.fieldnames or [])
        if max_rows is not None and len(names) > 256:
            raise MappingError("A spreadsheet can have at most 256 columns.")
        body: list[dict[str, str]] = []
        for row in reader:
            if not any((row.get(name) or "").strip() for name in names):
                continue
            if max_rows is not None and len(body) >= max_rows:
                raise MappingError(f"A spreadsheet can have at most {max_rows:,} data rows.")
            if max_rows is not None:
                if (len(body) + 1) * len(names) > _FILE_CELLS:
                    raise MappingError("The spreadsheet has too many cells. Split it into smaller files.")
                row.pop(None, None)  # extra values have no header to map
            body.append(row)
            if lines is not None:
                lines.append(reader.line_num)
        return names, body


class MappingError(Exception):
    """The file or the selected column mapping cannot be read safely."""


@dataclass
class FileData:
    """The headers, rows and samples read once, before a schema is chosen."""

    headers: list[str]
    raw_rows: list[dict[str, str]]
    samples: dict[str, list[str]]
    lines: list[int]
    file_name: str

    @property
    def empty_reason(self) -> str:
        if self.raw_rows:
            return ""
        return f"{self.file_name} has no data rows." if self.headers else f"{self.file_name} is empty."


@dataclass
class FileColumns(FileData):
    """A resolution tied to the actual file that was read."""

    matches: list[column_match.Match]
    status: str  # exact, saved, automatic, confirmation_required, confirmed
    version: int
    file_issue: str = ""

    @property
    def mapping(self) -> dict[str, str]:
        return {match.column.name: match.header for match in self.matches if match.header is not None}

    @property
    def blocked(self) -> bool:
        return self.status in {"confirmation_required", "invalid_file"}

    @property
    def reason(self) -> str:
        if self.file_issue:
            return self.file_issue
        missing = self.missing
        if missing:
            return f"{self.file_name}: missing {'column' if len(missing) == 1 else 'columns'} {', '.join(map(label, missing))}."
        return "Review the suggested column matches before loading."

    @property
    def missing(self) -> list[str]:
        return [m.column.name for m in self.matches if m.column.required and m.header is None]

    def rows(self) -> list[dict[str, str]]:
        mapping = self.mapping
        return [{ours: row.get(header, "") for ours, header in mapping.items()} for row in self.raw_rows]

    def view(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "headers": self.headers,
            "samples": {header: next(iter(values), "") for header, values in self.samples.items()},
            "reason": self.reason if self.blocked else "",
            "columns": [
                {
                    "name": m.column.name,
                    "label": m.column.label,
                    "required": m.column.required,
                    "header": m.header,
                    "confidence": m.confidence,
                    "method": m.method,
                    "score": m.score,
                }
                for m in self.matches
            ],
        }


def current_mapping(db: Session, kind: str) -> tuple[int, dict[str, str]]:
    """The latest version for this kind in the session's tenant."""
    row = db.execute(
        text("select version, columns from erp_column_map where kind = :k order by version desc limit 1"), {"k": kind}
    ).first()
    return (int(row[0]), dict(row[1])) if row else (0, {})


def save_column_mapping(
    db: Session,
    actor: Actor,
    kind: str,
    columns: dict[str, str],
    *,
    reason: str | None = None,
) -> int:
    """Stage a mapping version and its audit together with the caller's import."""
    db.execute(text("select pg_advisory_xact_lock(hashtext(:key))"), {"key": f"erp_column_map:{kind}"})
    version, previous = current_mapping(db, kind)
    if reason is not None and version and previous == columns:
        return version  # a concurrent upload already saved the same mapping
    version += 1
    db.execute(
        text("insert into erp_column_map (kind, version, columns, created_by) values (:k, :v, cast(:c as jsonb), :by)"),
        {"k": kind, "v": version, "c": json.dumps(columns), "by": actor.identity},
    )
    action = (
        "masters.mapping" if kind.startswith("masters:")
        else "statement.mapping" if kind.startswith(("bank_statement:", "vendor_statement:"))
        else "demand.mapping"
    )  # fmt: skip
    audit.record(
        db,
        actor,
        action,
        "erp_column_map",
        f"{kind} v{version}",
        before=previous or None,
        after=columns,
        reason=reason,
    )
    return version


def _selected_matches(
    columns: list[column_match.Column], mapping: dict[str, str], method: str
) -> list[column_match.Match]:
    return [
        column_match.Match(c, header, "High" if header else "Missing", method if header else "missing")
        for c in columns
        for header in [mapping.get(c.name) or None]
    ]


def _resolve_matches(
    columns: list[column_match.Column],
    headers: list[str],
    samples: dict[str, list[str]],
    kind: str,
    previous: dict[str, str],
    confirmed: dict[str, str] | None,
) -> tuple[str, list[column_match.Match]]:
    names = {c.name for c in columns}
    required = {c.name for c in columns if c.required}
    if confirmed is not None:
        if set(confirmed) - names or set(confirmed.values()) - set(headers):
            raise MappingError("Choose columns from this file for this table.")
        if len(set(confirmed.values())) != len(confirmed):
            raise MappingError("Two of our columns cannot use the same file column.")
        if missing := sorted(required - confirmed.keys()):
            raise MappingError(f"Select a file column for {', '.join(map(label, missing))}.")
        return "confirmed", _selected_matches(columns, confirmed, "confirmed")
    exact = {c.name: c.name for c in columns if c.name in headers}
    if required <= exact.keys() and set(headers) <= names:
        return "exact", _selected_matches(columns, exact, "exact")
    saved = {c: h for c, h in previous.items() if c in names and h in headers}
    if saved and len(set(saved.values())) == len(saved):
        chosen = saved | {c: h for c, h in exact.items() if c not in previous and h not in saved.values()}
        if required <= chosen.keys():
            return "saved", _selected_matches(columns, chosen, "saved")
    proposed = column_match.propose(columns, headers, samples, column_match.aliases(kind))
    if any(m.confidence == "Check" or (m.column.required and m.header is None) for m in proposed):
        return "confirmation_required", proposed
    status = "automatic" if any(m.header and m.header != m.column.name for m in proposed) else "exact"
    return status, proposed


def match_file(
    db: Session,
    path: Path,
    spec: Table,
    kind: str,
    required: Iterable[str],
    *,
    confirmed: dict[str, str] | None = None,
    file_name: str | None = None,
    alternatives: Iterable[tuple[Table, str]] = (),
) -> FileColumns:
    return match_data(
        db,
        read_file_data(path, file_name=file_name),
        spec,
        kind,
        required,
        confirmed=confirmed,
        alternatives=alternatives,
    )


def read_file_data(path: Path, *, file_name: str | None = None, max_rows: int | None = None) -> FileData:
    if not path.is_file() and path.suffix != ".xlsx":
        path = path.with_suffix(".xlsx")
    lines: list[int] = []
    read = _read_xlsx if path.suffix.lower() == ".xlsx" else _read_csv
    file_name = file_name or path.name
    try:
        headers, raw_rows = read(path, lines=lines, max_rows=max_rows)
    except MappingError as exc:
        raise MappingError(f"{file_name}: {exc}") from None
    except (BadZipFile, InvalidFileException, ParseError, ValueError, KeyError, IndexError, csv.Error):
        raise MappingError(
            f"{file_name} could not be read. Export it as UTF-8 CSV or a valid Excel workbook."
        ) from None
    headers = [h for h in headers if h.strip()]
    if max_rows is not None and (len(headers) > 256 or any(len(h) > 240 for h in headers)):
        raise MappingError(f"{file_name}: use up to 256 file columns with names up to 240 characters each.")
    if len(headers) != len(set(headers)):
        raise MappingError(f"{file_name}: rename the duplicate column headers and upload it again.")
    samples: dict[str, list[str]] = {h: [] for h in headers}
    for row in raw_rows[:20]:
        for h in headers:
            if (value := (row.get(h) or "").strip()) and len(samples[h]) < 5:
                samples[h].append(value[:120])
    return FileData(headers, raw_rows, samples, lines, file_name)


def matching_columns(spec: Table, required: Iterable[str]) -> list[column_match.Column]:
    names = set(required)
    return [column_match.Column(c, label(c), t, c in names) for c, t in spec.columns]


def wrong_table(data: FileData, spec: Table, alternatives: Iterable[tuple[Table, str]]) -> str:
    """Recognise a canonical file by the headers that distinguish its table from the one selected."""
    headers = {column_match.normalise(name) for name in data.headers}
    wanted = {column_match.normalise(name) for name, _ in spec.columns}
    candidates = []
    for other, title in alternatives:
        names = {column_match.normalise(name) for name, _ in other.columns}
        if other != spec and len(headers & (names - wanted)) >= 2 and len(headers & names) > len(headers & wanted):
            if headers <= names:
                candidates.append(title)
    if len(candidates) == 1:
        return f"{data.file_name} looks like a {candidates[0]} file. Choose that table and check it again."
    return ""


def match_data(
    db: Session,
    data: FileData,
    spec: Table,
    kind: str,
    required: Iterable[str],
    *,
    confirmed: dict[str, str] | None = None,
    alternatives: Iterable[tuple[Table, str]] = (),
) -> FileColumns:
    issue = data.empty_reason or (wrong_table(data, spec, alternatives) if confirmed is None else "")
    if issue:
        return FileColumns(
            data.headers, data.raw_rows, data.samples, data.lines, data.file_name, [], "invalid_file", 0, issue
        )
    columns = matching_columns(spec, required)
    version, previous = current_mapping(db, kind)
    status, matches = _resolve_matches(columns, data.headers, data.samples, kind, previous, confirmed)
    return FileColumns(
        data.headers,
        data.raw_rows,
        data.samples,
        data.lines,
        data.file_name,
        matches,
        status,
        version if status == "saved" else 0,
    )


def record_file_mapping(db: Session, actor: Actor, kind: str, columns: FileColumns, *, dry_run: bool) -> None:
    if columns.status not in ("automatic", "confirmed") or dry_run:
        return
    mapping = columns.mapping
    if columns.status == "confirmed":
        mapping.update({m.column.name: "" for m in columns.matches if m.header is None})
    reason = (
        f"Columns matched automatically using column aliases version {column_match.ALIAS_VERSION}"
        if columns.status == "automatic"
        else "Column matching confirmed"
    )
    columns.version = save_column_mapping(db, actor, kind, mapping, reason=reason)


def read_table(
    path: Path,
    spec: Table,
    report: ImportReport,
    *,
    rename: dict[str, str] | None = None,
    optional: frozenset[str] = frozenset(),
    absent: set[str] | None = None,
) -> list[tuple[int, dict[str, Any]]]:
    """Read one table into typed rows: the csv file, or an Excel file of the same name. Unreadable rows go to the report.
    `rename` maps a client's own column names to ours (a saved column mapping); `optional` columns may be left out, and
    those the file leaves out are added to `absent`."""
    excel = path.with_suffix(".xlsx")
    if not path.is_file() and excel.is_file():
        path = excel
    if not path.is_file():
        report.rejected.append(Problem(spec.name, 0, f"file {path.name} is missing"))
        return []
    fieldnames, raw_rows = _read_xlsx(path) if path.suffix == ".xlsx" else _read_csv(path)
    if rename:
        fieldnames = [rename.get(c, c) for c in fieldnames]
        raw_rows = [{rename.get(k, k): v for k, v in r.items()} for r in raw_rows]
    missing = [c for c, _ in spec.columns if c not in fieldnames and c not in optional]
    if missing:
        report.rejected.append(
            Problem(
                spec.name,
                1,
                f"{path.name}: missing {'column' if len(missing) == 1 else 'columns'} {', '.join(map(label, missing))}.",
            )
        )
        return []
    if absent is not None:
        absent.update(c for c in optional if c not in fieldnames)
    return parse_rows(raw_rows, spec, report, first_line=2)


def parse_rows(
    raw_rows: Iterable[dict[str, Any]],
    spec: Table,
    report: ImportReport,
    *,
    first_line: int = 1,
    source_lines: Iterable[int] | None = None,
) -> list[tuple[int, dict[str, Any]]]:
    """Cast canonical rows from a file or a connector using the same column types."""
    out: list[tuple[int, dict[str, Any]]] = []
    numbered = (
        enumerate(raw_rows, start=first_line) if source_lines is None else zip(source_lines, raw_rows, strict=True)
    )
    for line, raw in numbered:
        row: dict[str, Any] = {}
        try:
            for col, sql_type in spec.columns:
                value = raw.get(col)
                row[col] = _cast("" if value is None else str(value), sql_type, label(col))
        except (ValueError, InvalidOperation) as exc:
            report.rejected.append(Problem(spec.name, line, str(exc)))
            continue
        out.append((line, row))
    return out


def import_masters(db: Session, dataset: Path, *, actor: Actor = audit.SYSTEM, dry_run: bool = False) -> ImportReport:
    """Load the company's masters from the files in `dataset`/master: the first import replaces them, a later one updates
    by key. Returns what loaded, what did not and why."""
    company_state.require_state(db, "masters")
    state = company_state.state_here(db)
    started = time.monotonic()
    # the first import (every table replaced) only while the company is set up; after that, by key (D-02)
    report = ImportReport(dry_run=dry_run, mode="first" if state == "setup" and _first_import(db) else "update")
    master_dir = dataset / "master"

    # the tables that others point at must be known before their children are checked, including self-references
    parsed: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    absent: dict[str, set[str]] = {}
    matched: dict[str, FileColumns] = {}
    kept_as_is = {s.name for s in TABLES if s.name in OPTIONAL_FILES and not _present(master_dir, s.csv)}
    for spec in TABLES:
        if spec.name in kept_as_is:  # a table the dataset leaves out keeps its rows; its keys come from the database
            parsed[spec.name] = [(0, dict(r)) for r in db.execute(text(f"select * from {spec.name}")).mappings()]  # noqa: S608
            continue
        path = master_dir / f"{spec.csv}.csv"
        if not _present(master_dir, spec.csv):
            report.rejected.append(Problem(spec.name, 0, f"file {path.name} is missing"))
            parsed[spec.name] = []
            continue
        data = read_file_data(path)
        if data.headers and not data.raw_rows:
            parsed[spec.name] = []  # an optional empty table in a complete dataset
            continue
        columns = match_data(db, data, spec, f"masters:{spec.name}", _required_columns(spec))
        matched[spec.name] = columns
        if columns.blocked:
            report.rejected.append(Problem(spec.name, 1, columns.reason))
            report.loaded[spec.name] = 0
            continue
        parsed[spec.name] = parse_rows(columns.rows(), spec, report, source_lines=columns.lines)
        absent[spec.name] = {c for c, _ in spec.columns} - columns.mapping.keys()
    if any(columns.blocked for columns in matched.values()):
        return report
    for name, columns in matched.items():
        record_file_mapping(db, actor, f"masters:{name}", columns, dry_run=dry_run)
    company = upsert.load(db, kept_as_is) if report.mode == "update" else None
    accepted = _validate_masters(db, parsed, kept_as_is, company, report)

    if company is not None:
        locked = upsert.LIVE_LOCKS if state == "live" else {}
        upsert.apply(
            db,
            accepted,
            parsed,
            company,
            absent,
            report,
            actor=actor,
            dry_run=dry_run,
            dataset=dataset.name,
            locked=locked,
        )
    else:
        report.added = dict(report.loaded)
        if not dry_run:
            _replace(db, accepted)
            audit.record(
                db,
                actor,
                "masters.import",
                "dataset",
                dataset.name,
                after={
                    "mode": "first",
                    "rows_loaded": report.rows_loaded,
                    "rejected": len(report.rejected),
                    "warnings": len(report.warnings),
                },
            )
            db.commit()
    report.seconds = round(time.monotonic() - started, 2)
    report.rejected.sort(key=lambda p: (p.table, p.line))
    return report


BOM_SPEC = Table(
    "bom",
    "bom",
    (
        ("parent_item_code", "text"),
        ("version", "integer"),
        ("effective_from", "date"),
        ("status", "text"),
        ("line_no", "integer"),
        ("component_item_code", "text"),
        ("qty_per", "numeric"),
        ("uom", "text"),
        ("scrap_pct", "numeric"),
        ("bom_type", "text"),
        ("batch_qty", "numeric"),
        ("yield_pct", "numeric"),
        ("effective_to", "date"),
    ),
    None,
    (),
)
_BOM_REQUIRED = ("parent_item_code", "version", "effective_from", "line_no", "component_item_code", "qty_per")
UPLOAD_TABLES = {s.name: s for s in (*TABLES, BOM_SPEC)}


def _required_columns(spec: Table) -> tuple[str, ...]:
    if spec == BOM_SPEC:
        return _BOM_REQUIRED
    extra = {
        "item": ("name", "base_uom"),
        "location": ("name",),
        "region": ("name",),
        "supplier": ("legal_name",),
        "supplier_bank_account": ("supplier_code", "account_no", "ifsc"),
        "supplier_status_history": ("supplier_code", "at", "to_status"),
        "supplier_document": ("supplier_code", "doc_type"),
        "contract": ("supplier_code", "type", "valid_from"),
        "price_record": ("supplier_code", "item_code", "price", "valid_from"),
        "stock_opening": ("qty", "as_of"),
        "item_standard_price": ("price", "effective_from"),
    }
    return (*(spec.pk or ()), *extra.get(spec.name, ()))


def import_master_file(
    db: Session,
    path: Path,
    spec: Table,
    *,
    actor: Actor,
    dry_run: bool,
    source_name: str,
    confirmed: dict[str, str] | None = None,
) -> tuple[ImportReport, FileColumns]:
    """Upload one master table by key using the normal master checks and write policies."""
    company_state.require_state(db, "masters")
    kind = f"masters:{spec.name}"
    columns = match_file(
        db,
        path,
        spec,
        kind,
        _required_columns(spec),
        confirmed=confirmed,
        file_name=source_name,
        alternatives=((s, upload_title(s.name)) for s in UPLOAD_TABLES.values()),
    )
    report = apply_master_file(db, spec, columns, actor=actor, dry_run=dry_run, source_name=source_name)
    return report, columns


def apply_master_file(
    db: Session, spec: Table, columns: FileColumns, *, actor: Actor, dry_run: bool, source_name: str
) -> ImportReport:
    """Apply the same checks and audited writes to a file whose columns have been resolved."""
    company_state.require_state(db, "masters")
    report = ImportReport(dry_run=dry_run, mode="update")
    if columns.blocked:
        report.rejected.append(Problem(spec.name, 1, columns.reason))
        report.loaded[spec.name] = 0
        return report
    record_file_mapping(db, actor, f"masters:{spec.name}", columns, dry_run=dry_run)
    rows = columns.rows()
    if spec == BOM_SPEC:
        _import_bom_file(db, actor, rows, columns.lines, report)
        return report

    parsed: dict[str, Lines] = {s.name: [] for s in TABLES}
    parsed[spec.name] = parse_rows(rows, spec, report, source_lines=columns.lines)
    absent = {spec.name: {c for c, _ in spec.columns} - columns.mapping.keys()}
    company = upsert.load(db, set())
    accepted = _validate_masters(db, parsed, set(), company, report)
    upsert.apply(
        db,
        accepted,
        parsed,
        company,
        absent,
        report,
        actor=actor,
        dry_run=dry_run,
        dataset=source_name,
        locked=upsert.LIVE_LOCKS if company_state.state_here(db) == "live" else {},
    )
    report.rejected.sort(key=lambda p: p.line)
    return report


def _import_bom_file(
    db: Session,
    actor: Actor,
    rows: list[dict[str, str]],
    lines: list[int],
    report: ImportReport,
    *,
    items: dict[str, str | None] | None = None,
) -> None:
    result = bom_import.import_bom(db, actor, list(rows), source_lines=lines, dry_run=report.dry_run, items=items)
    report.added["bom"], report.changed["bom"] = result.loaded, result.updated
    report.unchanged["bom"] = sum(outcome == "unchanged" for _, outcome, _ in result.rows)
    report.loaded["bom"] = result.loaded + result.updated + report.unchanged["bom"]
    report.rejected.extend(
        sorted(
            (
                Problem("bom", line, reason or "")
                for line, (_, outcome, reason) in zip(result.lines, result.rows, strict=True)
                if outcome == "rejected"
            ),
            key=lambda problem: problem.line,
        )
    )


def _first_import(db: Session) -> bool:
    """The company is being set up: never imported, and no supplier or item made on the screens either. The audit log
    is insert only to the app (D-25), so an earlier import cannot be made to disappear."""
    done = db.execute(text("select 1 from audit_event where action = 'masters.import' limit 1")).first()
    used = db.execute(text("select exists (select 1 from supplier) or exists (select 1 from item)")).scalar()
    return done is None and not used


Lines = list[tuple[int, dict[str, Any]]]


def _validate_masters(
    db: Session, parsed: dict[str, Lines], kept_as_is: set[str], company: upsert.Company | None, report: ImportReport
) -> dict[str, Lines]:
    accepted = _accept(db, parsed, kept_as_is, company, report)
    _check_scope_approvals(accepted, report, company)
    items = [r for _, r in accepted.get("item", [])]
    _warn_unknown_hsn(db, items, report)
    _warn_gst_rate_differs(db, items, report)
    report.loaded = {name: len(rows) for name, rows in accepted.items()}
    return accepted


def _accept(
    db: Session, parsed: dict[str, Lines], kept_as_is: set[str], company: upsert.Company | None, report: ImportReport
) -> dict[str, Lines]:
    """Check every row; return the rows that pass, with their lines. In update mode a reference may also point at a row
    the company has and the file leaves out."""
    keys: dict[str, dict[str, set[Any]]] = {}  # table -> column -> values present (for reference checks)
    outside = {
        s.name: company.outside(s, parsed[s.name]) if company and s.name not in kept_as_is else [] for s in TABLES
    }
    for spec in TABLES:
        for col in {c for _, t, c in (fk for s in TABLES for fk in s.foreign_keys) if t == spec.name}:
            values = [r for _, r in parsed[spec.name]] + outside[spec.name]
            keys.setdefault(spec.name, {})[col] = {r[col] for r in values if r.get(col) is not None}

    accepted: dict[str, Lines] = {}
    today = business_today()
    policy = input_policy.load(db)
    item_rules = _item_rules(db, policy, today) if parsed["item"] else None
    items: dict[str, dict[str, Any]] = {}
    locked = {str(r[0]) for r in db.execute(text("select period from budget_period_lock"))}  # before this import
    for spec in TABLES:
        if spec.name in kept_as_is:
            continue
        seen: dict[tuple[Any, ...], int] = {}
        rows: Lines = []
        for line, row in parsed[spec.name]:
            natural = spec.pk or tuple(c for c, _ in spec.columns)
            key = tuple(row[c] for c in natural)
            if missing := [label(c) for c in _required_columns(spec) if row.get(c) is None]:
                report.rejected.append(
                    Problem(
                        spec.name,
                        line,
                        f"Fill in {', '.join(missing)}.",
                    )
                )
                continue
            if key in seen:
                report.rejected.append(
                    Problem(
                        spec.name,
                        line,
                        f"Duplicate of line {seen[key]} (same {', '.join(map(label, natural)) if spec.pk else 'values'}).",
                    )
                )
                continue
            check = CHECKS.get(spec.name)
            if check and (reason := check(row)):
                report.rejected.append(Problem(spec.name, line, reason))
                continue
            try:
                if spec.name == "item" and item_rules is not None:
                    _item_fields(row, *item_rules)
                elif spec.name == "stock_opening":
                    item = items.get(row["item_code"], {})
                    policy.quantity(row["qty"], item.get("base_uom"), attributes=item.get("attributes"), zero=True)
                    if row["as_of"] > today:
                        raise ValueError(f"As-of date cannot be after {today:%d %b %Y}.")
                    if row.get("unit_cost") is not None and row["unit_cost"] < 0:
                        raise ValueError("Unit cost must be zero or more.")
            except ValueError as exc:
                report.rejected.append(Problem(spec.name, line, str(exc)))
                continue
            bad_ref = next(
                (
                    f"{label(col)} '{row[col]}' is not in {label(ref_table).lower()}."
                    for col, ref_table, ref_col in spec.foreign_keys
                    if row[col] is not None and row[col] not in keys.get(ref_table, {}).get(ref_col, set())
                ),
                None,
            )
            if bad_ref:
                report.rejected.append(Problem(spec.name, line, bad_ref))
                continue
            if spec.name == "item" and (reason := _check_subcontractor(db, row, parsed, first=company is None)):
                report.rejected.append(Problem(spec.name, line, reason))
                continue
            if company and (reason := upsert.refusal(db, spec, row, company, parsed)):
                report.rejected.append(Problem(spec.name, line, reason))
                continue
            if spec.name == "budget" and row.get("period") in locked and not _known(company, spec, row):
                report.rejected.append(Problem(spec.name, line, f"period {row['period']} is locked"))
                continue
            seen[key] = line
            rows.append((line, row))
        accepted[spec.name] = rows
        if spec.name == "item":
            items = {r["code"]: r for r in [*outside[spec.name], *(r for _, r in rows)]}
        # a parent row that was rejected must not stay known to its children
        for col in keys.get(spec.name, {}):
            values = [r for _, r in rows] + outside[spec.name]
            keys[spec.name][col] = {r[col] for r in values if r.get(col) is not None}
    return accepted


def _check_subcontractor(db: Session, row: dict[str, Any], parsed: dict[str, Lines], *, first: bool) -> str | None:
    """A subcontract item's maker is an active supplier: the company's, or on a first import one active in this file."""
    code = row.get("subcontractor_code")
    if not code:
        return None
    status = db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar()
    if status is None and first:
        status = next(
            (r.get("status") or "active" for _, r in parsed.get("supplier", []) if r.get("code") == code), None
        )
    if status is None:
        return f"Subcontractor code '{code}' is not a supplier of the company."
    if status != "active":
        return f"Subcontractor {code} is {status}: a subcontract item needs an active supplier."
    return None


def _item_rules(db: Session, policy: quantities.Policy, today: date) -> tuple[set[str], list[Decimal], int]:
    return (
        reference.uom_codes(db) | set(policy.counted_units),
        input_policy.gst_rates(db, today),
        int(settings.number(db, "max_import_item_code_length", "64")),
    )


def _item_fields(row: dict[str, Any], units: set[str], rates: list[Decimal], code_limit: int) -> None:
    code = row.get("code")
    if not code:
        raise ValueError("Item code is required.")
    if len(code) > code_limit:
        raise ValueError(f"Item code can have at most {code_limit} characters.")
    for col in ("base_uom", "purchase_uom"):
        if row.get(col) and row[col] not in units:
            raise ValueError(f"{label(col)} '{row[col]}' is not in the unit master.")
    for col in ("gst_rate_before", "gst_rate_after", "gst_rate_alt_before", "gst_rate_alt_after"):
        if row.get(col) is not None:
            quantities.gst_rate(row[col], rates, label(col))


def _known(company: upsert.Company | None, spec: Table, row: dict[str, Any]) -> bool:
    """The company already has this very row (same key, same values): nothing would be added or changed."""
    if company is None:
        return False
    found = company.index.get(spec.name, {}).get(upsert.key_of(spec, row)) or []
    columns = [c for c, _ in spec.columns]
    return any(all(old.get(c) == row.get(c) for c in columns) for old in found)


def _replace(db: Session, accepted: dict[str, Lines]) -> None:
    """The first import: every table the files carry is emptied and loaded again."""
    for spec in reversed(TABLES):
        if spec.name in accepted:
            db.execute(text(f"delete from {spec.name}"))  # noqa: S608 - table names come from the schema file
    makers: list[dict[str, Any]] = []  # a subcontract item names a supplier, loaded after the items
    for spec in TABLES:
        rows = [r for _, r in accepted.get(spec.name, [])]
        if spec.name == "item":
            makers = [{"c": r["code"], "s": r["subcontractor_code"]} for r in rows if r.get("subcontractor_code")]
            rows = [{**r, "subcontractor_code": None} for r in rows]
        if rows:
            cols = [c for c, _ in spec.columns]
            db.execute(
                text(f"insert into {spec.name} ({', '.join(cols)}) values ({', '.join(':' + c for c in cols)})"),  # noqa: S608
                rows,
            )
    if makers:
        db.execute(text("update item set subcontractor_code = :s where code = :c"), makers)
    _close_tolerance_versions(db)


def _present(master_dir: Path, name: str) -> bool:
    return (master_dir / f"{name}.csv").is_file() or (master_dir / f"{name}.xlsx").is_file()


def _check_scope_approvals(accepted: dict[str, Lines], report: ImportReport, company: upsert.Company | None) -> None:
    """A scope limits an approval: it needs the supplier's approval for that category (in the file, or one the company
    has and the file leaves out)."""
    if "supplier_category_scope" not in accepted:
        return
    approvals = [r for _, r in accepted.get("supplier_category", [])]
    if company:
        approvals += company.outside(_spec("supplier_category"), accepted.get("supplier_category", []))
    approved = {(r["supplier_code"], r["category_code"]) for r in approvals}
    rows = []
    for line, r in accepted["supplier_category_scope"]:
        if (r["supplier_code"], r["category_code"]) in approved:
            rows.append((line, r))
            continue
        why = f"{r['supplier_code']} is not approved for {r['category_code']}: a scope limits an approval"
        report.rejected.append(Problem("supplier_category_scope", line, why))
    accepted["supplier_category_scope"] = rows


def _spec(name: str) -> Table:
    return next(s for s in TABLES if s.name == name)


def _close_tolerance_versions(db: Session) -> None:
    """Each tolerance version ends the day before the next one starts."""
    db.execute(
        text(
            "update tolerance_version v set effective_to = n.effective_from - 1 from tolerance_version n "
            "where n.version = (select min(x.version) from tolerance_version x where x.version > v.version)"
        )
    )


def _warn_unknown_hsn(db: Session, items: list[dict[str, Any]], report: ImportReport) -> None:
    known = {r[0] for r in db.execute(text("select code from ref_hsn_sac"))}
    if not known:
        return  # no HSN directory loaded in this company: nothing to compare with
    for i, item in enumerate(items, start=1):
        if item.get("hsn_sac") and item["hsn_sac"] not in known:
            report.warnings.append(
                Problem("item", i, f"{item['code']}: HSN/SAC {item['hsn_sac']} is not in the HSN directory")
            )


def _warn_gst_rate_differs(db: Session, items: list[dict[str, Any]], report: ImportReport) -> None:
    """An item whose GST rate today is not the rate the notified rate table gives for its HSN or SAC code is flagged, so
    a wrong rate in the item master is seen when it is loaded and not when an order is priced. A code the table is unsure
    about (needs review) is not compared. The item's rate stays as given: it is the buyer's master data."""
    from p2p.formulas.orders import current_gst_rate

    today = business_today()
    for i, item in enumerate(items, start=1):
        code = item.get("hsn_sac")
        if not code:
            continue
        mine = current_gst_rate(
            item.get("gst_rate_before"), item.get("gst_rate_after"), item.get("gst_rate_change_date"), today
        )
        description = " ".join(str(item.get(field) or "") for field in ("name", "description"))
        listed = reference.gst_rate_for(db, str(code), today, description=description)
        if mine is None or listed is None or listed.needs_review or mine == listed.igst:
            continue
        report.warnings.append(
            Problem(
                "item",
                i,
                f"{item['code']}: GST rate {mine.normalize():f}% differs from the rate table's {listed.igst.normalize():f}% for {code} today",
            )
        )


def apply_erp_master(db: Session, actor: Actor, spec: Table, supplied: dict[str, Any]) -> tuple[str, str | None]:
    """Apply one validated ownership projection through the shared master comparison."""
    company = upsert.load(db, {s.name for s in TABLES if s.name != spec.name})
    old = company.index.get(spec.name, {}).get(upsert.key_of(spec, supplied), [])
    if len(old) > 1:
        return "rejected", f"{upsert.key_text(spec, supplied)} identifies more than one record"
    row = {column: supplied.get(column, old[0][column] if old else None) for column, _ in spec.columns}
    if spec.name in {"supplier", "contract"} and not old:
        row["status"] = "draft"
    if spec.name == "price_record" and row.get("contract_code") and not old:
        row["status"] = "draft"
    if reason := upsert.refusal(db, spec, row, company, {spec.name: [(1, row)]}):
        return "rejected", reason
    if (check := CHECKS.get(spec.name)) and (reason := check(row)):
        return "rejected", reason
    if spec.name == "item":
        try:
            _item_fields(row, *_item_rules(db, input_policy.load(db), business_today()))
        except ValueError as exc:
            return "rejected", str(exc)
    for column, table, key in spec.foreign_keys:
        if (
            row[column] is not None
            and db.execute(
                text(f"select 1 from {table} where {key} = :value"),  # noqa: S608 - master schema
                {"value": row[column]},
            ).first()
            is None
        ):
            return "rejected", f"{column} '{row[column]}' not found in {table}"
    if old and spec.name in {"price_record", "budget"} and row != old[0]:
        return "rejected", f"{spec.name} is versioned; send a new version"
    if (
        spec.name == "budget"
        and not old
        and db.execute(text("select 1 from budget_period_lock where period = :p"), {"p": row["period"]}).first()
        is not None
    ):
        return "rejected", f"period {row['period']} is locked"
    report = ImportReport(dry_run=False)
    comparison = upsert._Comparison(spec, company, set(), report, actor)
    if spec.name == "contract":
        from p2p.masters import import_rules
        from p2p.orders import contracts

        if old and row["supplier_code"] != old[0]["supplier_code"]:
            return "rejected", "contract supplier identifies the agreement; use a new external key"
        if old and row["max_value"] != old[0]["max_value"] and row["max_value"] is not None:
            if row["max_value"] < contracts.usage(db, str(row["code"])).used:
                return "rejected", "contract ceiling is below the amount already committed"
        terms = row.get("payment_terms_code")
        if (
            terms
            and db.execute(text("select 1 from payment_terms where code = :code"), {"code": terms}).first() is None
        ):
            return "rejected", f"payment_terms_code '{terms}' not found"
        comparison.policy = import_rules.Policy("U", ("status", "supplier_code"))
    result = comparison.run([(1, row)])
    upsert._write(db, result)
    for change in report.changes:
        audit.record(db, actor, "erp.master", spec.name, change.key, before=change.before or None, after=change.after)
    outcome = "loaded" if result.inserts else "updated" if result.updates else "unchanged"
    return outcome, "; ".join(problem.reason for problem in report.warnings) or None
