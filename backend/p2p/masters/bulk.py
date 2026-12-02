"""Plan and load a folder of master uploads, using the single-file import service."""

import csv
import stat
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import InvalidOperation
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, LargeZipFile, ZipFile, ZipInfo
from zlib import error as ZlibError

from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select, table, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from p2p.erp import ownership
from p2p.erp.base import FILES as ERP_FILES
from p2p.formulas import column_match
from p2p.invoices import bank_statement, vendor_statement
from p2p.masters import bom_import, importer, upsert
from p2p.masters.report import ImportReport, Problem
from p2p.masters.schema import TABLES, Table
from p2p.platform import company_state, files
from p2p.platform.sod import Actor
from p2p.receiving.stock import HELD, LOTS, MOVEMENT
from p2p.requests.demand_files import ERP_RECEIPT, TEMPLATES

MAX_FILES = 300
MAX_TOTAL = 75 * 1024 * 1024
MAX_ROWS = 50_000
MAX_CELLS = 2_000_000
_SHEETS = {".csv", ".xlsx"}
_ORDER = {kind: index for index, kind in enumerate(importer.UPLOAD_TABLES)}
_HEAD_TABLES = {"location", "department"}
_MASTER_ALIASES = {
    "item": ("item master", "material master", "materials"),
    "location": ("places", "plants", "sites"),
    "org_user": ("people", "employees"),
    "org_user_role": ("roles", "user roles"),
    "item_category": ("item categories", "material groups"),
    "supplier": ("supplier master", "vendor master", "vendors"),
    "contract": ("rate contracts",),
    "price_record": ("prices", "price list", "contract prices"),
    "stock_opening": ("opening stock", "opening balances"),
    "bom": ("bill of materials", "bills of material", "bom lines"),
}
_MASTER_NAMES = {
    column_match.normalise(name): spec
    for spec in importer.UPLOAD_TABLES.values()
    for name in (spec.name, spec.csv, *_MASTER_ALIASES.get(spec.name, ()))
}


class BulkError(Exception):
    def __init__(self, message: str, *, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Source:
    name: str
    path: Path


@dataclass(frozen=True)
class Destination:
    screen: str
    href: str = ""
    file_type: str = "Not a master file"

    @property
    def reason(self) -> str:
        return f"{self.file_type} — load it at {self.screen}."


_BANK = Destination("Reconciliation → Bank Lines", "#/reconciliation/bank")
_STATEMENTS = Destination("Reconciliation → Supplier Statements", "#/reconciliation/supplier-statements")
_HISTORY = Destination("Stock history import (CLI: import stock)")
_INVOICES = Destination("Invoices", "#/invoices")
_GST = Destination("GSTR-2B Reconciliation", "#/reconciliation/gstr2b")
_DEMAND = Destination("Demand Imports", "#/material-requests/demand")
_RECEIPTS = Destination("Demand Imports → Goods receipts", _DEMAND.href + "?kind=goods_receipt")
_ERP_SYNC = Destination("Integrations → ERP (Sync)", "#/integrations/erp?tab=sync", "ERP feed file")
_OTHER_NAMES = {
    **{PurePosixPath(ERP_FILES[entity]).stem: _ERP_SYNC for entity in ("item_supplier_sources", "store_locations")},
    **{kind: _DEMAND for kind in TEMPLATES},
    **{spec.csv: _HISTORY for spec in (MOVEMENT, HELD, LOTS)},
    "goods_receipt": _RECEIPTS,
    "erp_receipts": _RECEIPTS,
    "stock_history": _HISTORY,
    "stock_lot": _HISTORY,
    "bank_statement": _BANK,
    "supplier_statement": _STATEMENTS,
    "vendor_statement": _STATEMENTS,
    "invoice": _INVOICES,
    "gstr2b": _GST,
}
_OTHER_BY_NAME = {column_match.normalise(name): target for name, target in _OTHER_NAMES.items()}


def _save(folder: Path, index: int, name: str, body: bytes, *, skip: bool = False) -> Source:
    suffix = PurePosixPath(name).suffix.lower()
    path = folder / f"{index}{suffix if suffix in _SHEETS and not skip else '.unsupported'}"
    path.write_bytes(body)
    label = "".join(c for c in name if c.isprintable())
    return Source(label if len(label) <= 240 else f"…{label[-239:]}", path)


def _member_name(member: ZipInfo) -> str:
    name = member.orig_filename.replace("\\", "/")
    parts = PurePosixPath(name).parts
    if (
        not parts
        or name.startswith("/")
        or ".." in parts
        or ":" in name
        or "\x00" in name
        or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFDIR, stat.S_IFREG)
    ):
        raise BulkError("The ZIP contains a path outside the archive or an unsupported link.")
    return name


def _archive(folder: Path, body: bytes) -> list[Source]:
    try:
        with ZipFile(BytesIO(body)) as archive:
            if len(archive.infolist()) > MAX_FILES * 4:
                raise BulkError("The ZIP contains too many entries.", status=413)
            members: list[tuple[ZipInfo, str]] = []
            others: list[tuple[ZipInfo, str]] = []
            for member in archive.infolist():
                name = _member_name(member)
                if name.endswith("/"):
                    continue
                # a readme, PDF or picture beside the data is listed as not loaded, never read
                (members if PurePosixPath(name).suffix.lower() in _SHEETS else others).append((member, name))
            # the same file as CSV and Excel in one folder: the CSV loads, the Excel copy is listed, not loaded twice
            csv_stems = {
                str(PurePosixPath(n).with_suffix("")).lower() for _, n in members if n.lower().endswith(".csv")
            }
            twins = [
                (m, n)
                for m, n in members
                if n.lower().endswith(".xlsx") and str(PurePosixPath(n).with_suffix("")).lower() in csv_stems
            ]
            members = [pair for pair in members if pair not in twins]
            others += twins
            if not members:
                raise BulkError("The ZIP contains no CSV or Excel files.")
            if len(members) > MAX_FILES or sum(m.file_size for m, _ in members) > MAX_TOTAL:
                raise BulkError("The ZIP contains too many files or is too large when unpacked.", status=413)
            if any(m.file_size > files.MAX_BYTES for m, _ in members):
                raise BulkError("A file inside the ZIP is larger than 25 MB.", status=413)
            sheets = [_save(folder, i, name, archive.read(member)) for i, (member, name) in enumerate(members)]
            skipped = [
                _save(folder, len(sheets) + i, name, b"", skip=True) for i, (_, name) in enumerate(others[:MAX_FILES])
            ]
            return sheets + skipped
    except (BadZipFile, LargeZipFile, NotImplementedError, RuntimeError, ZlibError):
        raise BulkError("The ZIP could not be opened. Choose a valid, unencrypted ZIP.") from None


def stage(folder: Path, uploads: Sequence[tuple[str, BinaryIO]]) -> list[Source]:
    """Bound upload size and unpack into generated paths, never into paths supplied by the archive."""
    if not 1 <= len(uploads) <= MAX_FILES:
        raise BulkError(f"Choose between 1 and {MAX_FILES} files, or one ZIP.")
    sources = []
    total = 0
    for index, (name, handle) in enumerate(uploads):
        name = name.replace("\\", "/")
        body = handle.read(min(files.MAX_BYTES, MAX_TOTAL - total) + 1)
        total += len(body)
        if len(body) > files.MAX_BYTES or total > MAX_TOTAL:
            raise BulkError("Choose files up to 25 MB each and 75 MB in total.", status=413)
        if PurePosixPath(name).suffix.lower() == ".zip":
            if len(uploads) != 1:
                raise BulkError("Choose one ZIP on its own, or choose the files it contains.")
            return _archive(folder, body)
        sources.append(_save(folder, index, name or "Unnamed file", body))
    return sources


def _read(source: Source) -> importer.FileData:
    suffix = source.path.suffix
    if suffix == ".xlsx":
        with ZipFile(source.path) as workbook:
            entries = workbook.infolist()
            if len(entries) > 1000 or sum(m.file_size for m in entries) > MAX_TOTAL:
                raise importer.MappingError("The Excel workbook is too large when unpacked.")
    return importer.read_file_data(source.path, file_name=source.name, max_rows=MAX_ROWS)


def _propose(data: importer.FileData, spec: Table, required: Sequence[str], kind: str) -> list[column_match.Match]:
    return column_match.propose(
        importer.matching_columns(spec, required), data.headers, data.samples, column_match.aliases(kind)
    )


def _required_columns(spec: Table) -> tuple[str, ...]:
    return tuple(
        column
        for column in importer._required_columns(spec)
        if not (spec.name in _HEAD_TABLES and column == "head_user")
    )


def _master_by_headers(data: importer.FileData) -> Table | None:
    candidates = []
    for spec in importer.UPLOAD_TABLES.values():
        required = _required_columns(spec)
        if len(required) > len(data.headers):
            continue
        matches = _propose(data, spec, required, f"masters:{spec.name}")
        needed = [m for m in matches if m.column.required]
        strong = sum(m.header is not None and m.confidence == "High" for m in needed)
        if any(m.header is None for m in needed) or strong * 4 < len(needed) * 3:
            continue
        weights = {"exact": 4, "normalised": 4, "synonym": 3, "fuzzy": 1}
        score = sum(weights.get(m.method, 0) if m.confidence == "High" else bool(m.header) for m in matches)
        candidates.append((score, spec))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
        return candidates[0][1]
    return None


def _other_by_headers(data: importer.FileData) -> Destination | None:
    names = {h.strip().lower() for h in data.headers}
    for spec in (MOVEMENT, HELD, LOTS):
        if {column for column, _ in spec.columns} <= names:
            return _HISTORY
    if {"supplier_gstin", "invoice_no", "invoice_date", "taxable_value"} <= names:
        return _GST
    if all(names.intersection(vendor_statement.COLUMNS[c]) for c in ("date", "document_no", "amount")):
        return _STATEMENTS
    bank_names = {name.replace("_", " ") for name in names}
    if (
        bank_names.intersection(bank_statement.DATE_COLUMNS)
        and bank_names.intersection(bank_statement.UTR_COLUMNS)
        and bank_names.intersection(
            bank_statement.AMOUNT_COLUMNS + bank_statement.DEBIT_COLUMNS + bank_statement.CREDIT_COLUMNS
        )
    ):
        return _BANK
    for template in TEMPLATES.values():
        required = ERP_RECEIPT.receipt_columns if template is ERP_RECEIPT else template.required
        matches = _propose(data, template.spec(), required, template.kind)
        if all(m.confidence == "High" for m in matches if m.column.required):
            return _RECEIPTS if template is ERP_RECEIPT else _DEMAND
    return None


@dataclass
class PlanFile:
    index: int
    name: str
    rows: int = 0
    spec: Table | None = None
    columns: importer.FileColumns | None = None
    references: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    load_after: list[str] = field(default_factory=list)
    status: str = "choose_table"
    reason: str = ""
    destination: Destination | None = None
    report: importer.ImportReport | None = None

    def view(self, existing: set[str]) -> dict[str, Any]:
        columns, report = self.columns, self.report
        kind = self.spec.name if self.spec else ""
        return {
            "index": self.index,
            "name": self.name,
            "kind": kind,
            "rows": self.rows,
            "depends_on": list(self.references),
            "existing_dependencies": [kind for kind in self.references if kind in existing],
            "load_after": self.load_after,
            "status": self.status,
            "reason": self.reason,
            "destination": self.destination.href if self.destination else "",
            "column_matching": columns.view() if columns else None,
            "missing_columns": columns.missing if columns else [],
            "mapping_version": columns.version if columns else 0,
            "counted": report is not None,
            "loaded": report.loaded.get(kind, 0) if report else 0,
            "added": report.added.get(kind, 0) if report else 0,
            "changed": report.changed.get(kind, 0) if report else 0,
            "already_loaded": report.unchanged.get(kind, 0) if report else 0,
            "left_out": len(report.rejected)
            if report
            else self.rows
            if self.status in {"failed", "skipped", "paused", "choose_table", "other"}
            else 0,
            "rejected": [{"line": problem.line, "reason": problem.reason} for problem in report.rejected]
            if report
            else [],
            "warnings": [{"line": problem.line, "reason": problem.reason} for problem in report.warnings]
            if report
            else [],
        }


def _references(spec: Table, columns: importer.FileColumns) -> dict[str, dict[str, set[str]]]:
    keys = (
        spec.foreign_keys
        if spec != importer.BOM_SPEC
        else (
            ("parent_item_code", "item", "code"),
            ("component_item_code", "item", "code"),
        )
    )
    mapping = columns.mapping
    references: dict[str, dict[str, set[str]]] = {}
    for name, target, key in keys:
        if target == spec.name or not (header := mapping.get(name)):
            continue
        values = {(row.get(header) or "").strip() for row in columns.raw_rows} - {""}
        if values:
            references.setdefault(target, {}).setdefault(key, set()).update(values)
    return references


def _plan_file(db: Session, source: Source, index: int, kind: str | None, confirmed: dict[str, str] | None) -> PlanFile:
    plan = PlanFile(index, source.name)
    if source.path.suffix not in _SHEETS:
        plan.status = "not_loaded"
        plan.reason = (
            "Not loaded: the same data as the CSV file beside it."
            if source.name.lower().endswith(".xlsx")
            else "Not loaded: only CSV and Excel (.xlsx) files hold data to import."
        )
        return plan
    stem = column_match.normalise(PurePosixPath(source.name).stem)
    named = _MASTER_NAMES.get(stem)
    plan.spec = importer.UPLOAD_TABLES.get(kind) if kind else named
    plan.destination = _OTHER_BY_NAME.get(stem)
    try:
        data = _read(source)
    except importer.MappingError as exc:
        plan.status, plan.reason = "failed", str(exc)
        return plan
    except (
        BadZipFile,
        LargeZipFile,
        InvalidFileException,
        csv.Error,
        ParseError,
        ValueError,
        TypeError,
        LookupError,
        OverflowError,
        RuntimeError,
        ZlibError,
    ):
        plan.status, plan.reason = "failed", "Export the file as UTF-8 CSV or a valid Excel workbook."
        return plan

    plan.rows = len(data.raw_rows)
    if plan.destination is None and named is None:
        plan.destination = _other_by_headers(data)
    if plan.destination:
        plan.spec = None
        plan.status, plan.reason = "other", plan.destination.reason
        return plan
    if plan.spec is None:
        plan.spec = _master_by_headers(data)
    if plan.spec is None:
        plan.reason = "Choose the table."
        return plan
    spec = plan.spec
    try:
        plan.columns = importer.match_data(
            db, data, spec, f"masters:{spec.name}", _required_columns(spec), confirmed=confirmed
        )
    except importer.MappingError as exc:
        plan.status, plan.reason = "paused", str(exc)
        plan.columns = importer.match_data(db, data, spec, f"masters:{spec.name}", _required_columns(spec))
        plan.references = _references(spec, plan.columns)
        return plan
    plan.references = _references(spec, plan.columns)
    if plan.columns.blocked:
        plan.status, plan.reason = "paused", plan.columns.reason
    elif not plan.rows:
        plan.status, plan.reason = "empty", "The file has no data rows."
    else:
        plan.status = "ready"
        _defer_heads(db, spec, plan)
    return plan


def _defer_heads(db: Session, spec: Table, plan: PlanFile) -> None:
    """Places and departments can be created before the people who will head them."""
    if spec.name not in _HEAD_TABLES or plan.columns is None or company_state.state_here(db) != "setup":
        return
    head = plan.columns.mapping.get("head_user")
    references = plan.references.get("org_user", {}).get("code", set())
    if not head or not references:
        return
    known = set(db.scalars(text("select code from org_user where code = any(:codes)"), {"codes": list(references)}))
    if missing := references - known:
        plan.columns = replace(
            plan.columns,
            raw_rows=[
                {**row, head: ""} if (row.get(head) or "").strip() in missing else row for row in plan.columns.raw_rows
            ],
        )
        plan.references = _references(spec, plan.columns)
        plan.reason = "Heads who have yet to be added are left blank. Assign them from People and roles."


@dataclass(frozen=True)
class Selection:
    kind: str | None = None
    columns: dict[str, str] | None = None
    skip: bool = False


def run(
    db: Session, sources: Sequence[Source], selections: dict[int, Selection], *, actor: Actor, dry_run: bool
) -> list[dict[str, Any]]:
    company_state.require_state(db, "masters")
    if set(selections).difference(range(len(sources))):
        raise BulkError("Choose a table and columns for a file in this upload.")
    plan = []
    cells = 0
    for i, source in enumerate(sources):
        selection = selections.get(i, Selection())
        if selection.kind and selection.kind not in importer.UPLOAD_TABLES:
            raise BulkError("Choose a master table from the list.")
        entry = _plan_file(db, source, i, selection.kind, selection.columns)
        if entry.columns:
            cells += entry.rows * len(entry.columns.headers)
            if cells > MAX_CELLS:
                raise BulkError(
                    "This upload contains too many spreadsheet cells. Split it into smaller batches.", status=413
                )
        plan.append(entry)
    plan.sort(key=lambda entry: _ORDER[entry.spec.name] if entry.spec and entry.status != "empty" else len(_ORDER))
    for entry in plan:
        if entry.spec and selections.get(entry.index, Selection()).skip:
            entry.status, entry.reason = "omitted", ""
    existing = _existing_parents(db, plan)
    if dry_run:
        _order_preview(plan, existing)
        _check(db, plan, actor)
    else:
        _load(db, plan, existing.copy(), actor)
    return [entry.view(existing) for entry in plan]


def _existing_parents(db: Session, plan: list[PlanFile]) -> set[str]:
    kinds = sorted({kind for entry in plan if entry.status == "ready" for kind in entry.references})
    if not kinds:
        return set()
    # Each table name comes from the master schema's foreign keys. Row-level checks belong to the importer.
    found = db.execute(select(*(select(1).select_from(table(kind)).exists().label(kind) for kind in kinds)))
    return {kind for kind, present in found.mappings().one().items() if present}


def _could_supply(references: dict[str, set[str]], parent: PlanFile) -> bool:
    if parent.columns is None:
        return True
    by_key = {match.column.name: match for match in parent.columns.matches}
    for key, values in references.items():
        match = by_key[key]
        if not match.header or match.confidence != "High":
            return True
        if any((row.get(match.header) or "").strip() in values for row in parent.columns.raw_rows):
            return True
    return False


def _order_preview(plan: list[PlanFile], existing: set[str]) -> None:
    ready: dict[str, list[PlanFile]] = {}
    for entry in plan:
        if entry.status != "ready" or entry.spec is None:
            continue
        entry.load_after = [
            parent.name
            for kind, refs in entry.references.items()
            if kind not in existing
            for parent in ready.get(kind, ())
            if _could_supply(refs, parent)
        ]
        ready.setdefault(entry.spec.name, []).append(entry)


def _check(db: Session, plan: list[PlanFile], actor: Actor) -> None:
    """Compare in load order, projecting accepted parent rows in memory for the next file's reference checks."""
    ready = [(entry, entry.spec, entry.columns) for entry in plan if entry.status == "ready"]
    if not ready:
        return
    company = upsert.load(db, set())
    locks = upsert.LIVE_LOCKS if company_state.state_here(db) == "live" else {}
    erp_fields: dict[str, set[str]] = {}
    for owned in ownership.matrix(db):
        if owned.owner == "erp":
            erp_fields.setdefault(owned.entity, set()).add(owned.field)
    for entry, spec, columns in ready:
        assert spec is not None and columns is not None
        if spec == importer.BOM_SPEC:
            entry.report, _ = _check_bom(db, columns, {row["code"] for row in company.rows["item"]})
            continue
        report = ImportReport(dry_run=True, mode="update")
        parsed: dict[str, upsert.Lines] = {table.name: [] for table in TABLES}
        parsed[spec.name] = importer.parse_rows(columns.rows(), spec, report, source_lines=columns.lines)
        accepted = importer._validate_masters(db, parsed, set(), company, report)
        absent = set(importer.OPTIONAL.get(spec.name, ())) - columns.mapping.keys()
        compared = upsert._Comparison(
            spec, company, absent, report, actor, locks.get(spec.name), live=bool(locks), erp=erp_fields.get(spec.name)
        ).run(accepted[spec.name])
        report.added[spec.name] = compared.counts["added"]
        report.changed[spec.name] = compared.counts["changed"]
        report.unchanged[spec.name] = compared.counts["unchanged"]
        entry.report = report
        for old, changes in compared.updates:
            old.update(changes)
        for row in compared.inserts:
            company.rows[spec.name].append(row)
            company.index.setdefault(spec.name, {}).setdefault(upsert.key_of(spec, row), []).append(row)


def _load(db: Session, plan: list[PlanFile], satisfied: set[str], actor: Actor) -> None:
    failed: dict[str, list[PlanFile]] = {}
    for entry in plan:
        if entry.spec is None:
            continue
        if entry.status == "ready" and entry.columns is not None:
            blocked = next(
                (
                    parent
                    for kind, refs in entry.references.items()
                    if kind not in satisfied
                    for parent in failed.get(kind, ())
                    if _could_supply(refs, parent)
                ),
                None,
            )
            if blocked:
                entry.status, entry.reason = "skipped", f"Skipped because {blocked.name} failed to load."
            else:
                _load_file(db, entry, entry.spec, entry.columns, actor)
        if entry.status == "failed":
            failed.setdefault(entry.spec.name, []).append(entry)
        elif entry.status == "processed":
            satisfied.add(entry.spec.name)


def _saving_problem(exc: Exception) -> str:
    """The database's own words for why a row could not be saved (which value, which rule), without the SQL."""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    words = " ".join(
        part for part in (getattr(diag, "message_primary", None), getattr(diag, "message_detail", None)) if part
    )
    return (words or "a value does not fit the company's records") + ". Correct the file and load it again."


def _load_file(db: Session, entry: PlanFile, spec: Table, columns: importer.FileColumns, actor: Actor) -> None:
    try:
        report = _apply_file(db, spec, columns, actor=actor, dry_run=False, source_name=entry.name)
    except (DataError, IntegrityError, InvalidOperation) as exc:
        db.rollback()
        entry.status, entry.reason = "failed", f"The file could not be saved: {_saving_problem(exc)}"
        return
    entry.report = report
    if report.rejected and not report.loaded.get(spec.name, 0):
        entry.status, entry.reason = "failed", "Every row was left out."
    else:
        entry.status = "processed"


def upload_file(
    db: Session,
    path: Path,
    spec: Table,
    *,
    actor: Actor,
    dry_run: bool,
    source_name: str,
    confirmed: dict[str, str] | None,
) -> tuple[ImportReport, importer.FileColumns]:
    company_state.require_state(db, "masters")
    columns = importer.match_file(
        db, path, spec, f"masters:{spec.name}", importer._required_columns(spec), confirmed=confirmed
    )
    report = _apply_file(db, spec, columns, actor=actor, dry_run=dry_run, source_name=source_name)
    return report, columns


def _apply_file(
    db: Session, spec: Table, columns: importer.FileColumns, *, actor: Actor, dry_run: bool, source_name: str
) -> ImportReport:
    """Check for a replay before the import service writes data, mappings or audit events."""
    company_state.require_state(db, "masters")
    kind = spec.name
    if columns.blocked:
        return importer.apply_master_file(db, spec, columns, actor=actor, source_name=source_name, dry_run=dry_run)
    if not dry_run:
        db.execute(text("select pg_advisory_xact_lock(hashtext('masters_upload'))"))
    unchanged_lines: set[int] = set()
    if spec == importer.BOM_SPEC:
        if not dry_run:
            db.execute(text("select pg_advisory_xact_lock(hashtext('mrp_run'))"))
        items = set(db.scalars(text("select code from item")))
        checked, unchanged_lines = _check_bom(db, columns, items)
    else:
        checked = importer.apply_master_file(db, spec, columns, actor=actor, source_name=source_name, dry_run=True)
    if dry_run:
        return checked
    if checked.unchanged.get(kind, 0) and not (
        checked.added.get(kind) or checked.changed.get(kind) or checked.rejected
    ):
        if columns.status in {"automatic", "confirmed"}:
            version, saved = importer.current_mapping(db, f"masters:{kind}")
            mapping = columns.mapping
            if columns.status == "confirmed":
                mapping.update({match.column.name: "" for match in columns.matches if match.header is None})
            if saved == mapping:
                columns.version = version
        checked.dry_run = False
        db.commit()
        return checked
    report = importer.apply_master_file(db, spec, columns, actor=actor, source_name=source_name, dry_run=False)
    if unchanged_lines:
        accepted_unchanged = unchanged_lines - {problem.line for problem in report.rejected}
        unchanged = min(len(accepted_unchanged), report.changed[kind])
        report.changed[kind] -= unchanged
        report.unchanged[kind] = unchanged
    return report


def _check_bom(db: Session, columns: importer.FileColumns, items: set[str]) -> tuple[ImportReport, set[int]]:
    """Compare BOM headers and components by key. The BOM service checks effective cycles on load."""
    kind = importer.BOM_SPEC.name
    report = ImportReport(dry_run=True, mode="update", loaded={kind: 0}, added={kind: 0}, changed={kind: 0})
    unchanged: set[int] = set()
    source = columns.rows()
    parents = {row["parent_item_code"].strip() for row in source}
    existing = {
        (row["parent_item_code"], row["version"], row["line_no"]): dict(row)
        for row in db.execute(
            text("""
                select b.parent_item_code, b.version, b.effective_from, b.effective_to, b.status,
                       b.bom_type, b.batch_qty, b.yield_pct, b.source, l.line_no,
                       l.component_item_code, l.qty_per, l.uom, l.scrap_pct
                from bom b join bom_line l on l.bom_id = b.id where b.parent_item_code = any(:parents)
            """),
            {"parents": list(parents)},
        ).mappings()
    }
    headers: dict[tuple[str, int], tuple[Any, ...]] = {}
    for index, row in zip(columns.lines, source, strict=True):
        try:
            parent, version, start, status, bom_type, batch, yield_pct = bom_import._header(row)
            line = bom_import._line(row, index)
            end = date.fromisoformat(end_value) if (end_value := bom_import._text(row, "effective_to")) else None
            if end is not None and end < start:
                raise ValueError("effective_to must be on or after effective_from")
            if parent not in items or line.component not in items:
                raise ValueError(f"{parent if parent not in items else line.component} is not an item")
            header = (start, status, bom_type, batch, yield_pct, end)
            if headers.setdefault((parent, version), header) != header:
                raise ValueError(f"The lines of {parent} v{version} disagree on the bill's header.")
        except (ValueError, InvalidOperation) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "A quantity is too large."
            report.rejected.append(Problem(kind, index, reason))
            continue
        report.loaded[kind] += 1
        key = (parent, version, line.line_no)
        old = existing.get(key)
        supplied = {
            "effective_from": start,
            "status": status,
            "bom_type": bom_type,
            "batch_qty": batch,
            "yield_pct": yield_pct,
            "component_item_code": line.component,
            "qty_per": line.qty_per,
            "uom": line.uom,
            "scrap_pct": line.scrap_pct,
            "source": bom_import.SOURCE,
        }
        if "effective_to" in row:
            supplied["effective_to"] = end
        if old is None:
            report.added[kind] += 1
        elif any(old.get(field) != value for field, value in supplied.items()):
            report.changed[kind] += 1
        else:
            unchanged.add(index)
        existing[key] = {**(old or {}), **supplied}
    report.unchanged[kind] = len(unchanged)
    if report.added[kind] or report.changed[kind]:
        report.warnings.append(
            Problem(kind, 0, "The effective bills and any cycles are checked when the file is loaded.")
        )
    return report, unchanged
