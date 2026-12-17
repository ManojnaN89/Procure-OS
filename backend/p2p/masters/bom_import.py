"""Bills of materials as the ERP pushes them.

One row per component line, the way SAP's BOM tables read (`parent_item_code,version,effective_from,status,line_no,
component_item_code,qty_per,uom,scrap_pct`). The header is the (parent, version) pair; the lines under it are upserted by
line number, so sending the same BOM again changes nothing and a corrected quantity is an update.

A formula bill also carries `bom_type=formula`, `batch_qty` (what one batch holds) and `yield_pct` (the share of it the
process turns into good output) on every line of the parent; absent, a bill is an assembly bill and nothing else changes.

A line whose component is not an item of the company is refused with the reason, never half-written: a BOM that points
at something the store cannot hold would make MRP plan a purchase nobody can place.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import mrp, quantities
from p2p.platform import audit
from p2p.platform.sod import Actor

STATUSES = ("draft", "active", "obsolete")
BOM_TYPES = ("assembly", "formula")
SOURCE = "erp"
QTY = Decimal("0.0001")


@dataclass
class BomCounts:
    """What one import did: every row the ERP sent, in order, with loaded/updated/rejected and the reason."""

    rows: list[tuple[str, str, str | None]] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)

    def record(self, line: int, key: str, outcome: str, reason: str | None = None) -> None:
        self.lines.append(line)
        self.rows.append((key, outcome, reason))

    @property
    def loaded(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "loaded")

    @property
    def updated(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "updated")

    @property
    def rejected(self) -> list[tuple[str, str]]:
        return [(key, reason or "") for key, outcome, reason in self.rows if outcome == "rejected"]

    @property
    def counts(self) -> dict[str, int]:
        return {"loaded": self.loaded, "updated": self.updated, "rejected": len(self.rejected)}


def _text(row: dict[str, Any], name: str) -> str:
    return str(row.get(name) or "").strip()


def _number(value: str, *, name: str) -> Decimal:
    return quantities.number(value, name).quantize(QTY)


@dataclass
class _Line:
    key: str
    row: dict[str, Any]
    line_no: int
    component: str
    qty_per: Decimal
    scrap_pct: Decimal
    uom: str | None
    index: int


@dataclass
class _Header:
    parent: str
    version: int
    effective_from: date
    status: str
    bom_type: str = "assembly"
    batch_qty: Decimal | None = None
    yield_pct: Decimal = Decimal("100")
    effective_to: date | None = None
    keep_end: bool = False
    lines: list[_Line] = field(default_factory=list)


def _header(row: dict[str, Any]) -> tuple[str, int, date, str, str, Decimal | None, Decimal]:
    parent, version = _text(row, "parent_item_code"), _text(row, "version")
    if not parent:
        raise ValueError("Parent item code is required.")
    number = quantities.integer(version, "Version", minimum=1)
    starts = quantities.day(_text(row, "effective_from"), "Start date")
    status = _text(row, "status") or "active"
    if status not in STATUSES:
        raise ValueError(f"status '{status}' must be draft, active or obsolete")
    bom_type = _text(row, "bom_type") or "assembly"
    if bom_type not in BOM_TYPES:
        raise ValueError(f"BOM type '{bom_type}' must be assembly or formula.")
    batch = _text(row, "batch_qty")
    batch_qty = _number(batch, name="Batch quantity") if batch else None
    if batch_qty is not None and batch_qty <= 0:
        raise ValueError("Batch quantity must be above zero.")
    if bom_type == "formula" and batch_qty is None:
        raise ValueError("Enter the quantity one batch holds for a formula bill.")
    if bom_type == "assembly" and batch_qty is not None:
        raise ValueError("An assembly bill is per unit. Leave batch quantity blank.")
    yield_pct = _number(_text(row, "yield_pct") or "100", name="Yield percentage")
    if yield_pct <= 0 or yield_pct > 100:
        raise ValueError("Yield percentage must be above zero and at most 100.")
    return parent, number, starts, status, bom_type, batch_qty, yield_pct


def _line(row: dict[str, Any], index: int) -> _Line:
    component = _text(row, "component_item_code")
    key = f"{_text(row, 'parent_item_code')} v{_text(row, 'version')} line {_text(row, 'line_no') or index}"
    if not component:
        raise ValueError("Component item code is required.")
    line_no = quantities.integer(_text(row, "line_no"), "Line number", minimum=1)
    qty_per = _number(_text(row, "qty_per"), name="Quantity per")
    if qty_per <= 0:
        raise ValueError("Quantity per must be above zero.")
    scrap = _number(_text(row, "scrap_pct") or "0", name="Scrap percentage")
    if scrap < 0 or scrap >= 100:
        raise ValueError("Scrap percentage must be from 0 to below 100.")
    return _Line(key, row, line_no, component, qty_per, scrap, _text(row, "uom") or None, index)


def import_bom(
    db: Session,
    actor: Actor,
    rows: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    source_lines: list[int] | None = None,
    items: dict[str, str | None] | None = None,
) -> BomCounts:
    """Upsert these BOM rows by (parent, version) and line number. Commits; returns what it did.

    A bill that would come round to itself is refused with the loop in the reason: every bill the ERP sends comes
    through here, and a loop would make every MRP run that stands on it fail.
    """
    if not dry_run:
        db.execute(text("select pg_advisory_xact_lock(hashtext('mrp_run'))"))
    counts = BomCounts()
    headers: dict[tuple[str, int], _Header] = {}
    if items is None:
        items = dict(db.execute(text("select code, base_uom from item")).tuples().all())
    numbered = enumerate(rows, start=2) if source_lines is None else zip(source_lines, rows, strict=True)
    for index, row in numbered:
        key = _text(row, "parent_item_code") or f"row {index}"
        try:
            parent, version, starts, status, bom_type, batch_qty, yield_pct = _header(row)
            line = _line(row, index)
            key = line.key
            ends = quantities.day(value, "End date") if (value := _text(row, "effective_to")) else None
            if ends is not None and ends < starts:
                raise ValueError("End date must be on or after the start date.")
            if parent not in items:
                raise ValueError(f"parent {parent} is not an item")
            if line.component not in items:
                raise ValueError(f"component {line.component} is not an item")
            if parent == line.component:
                raise ValueError(f"The bill of materials loops: {parent} → {parent}.")
            if line.uom and line.uom != items[line.component]:
                raise ValueError(
                    f"{line.component} uses {items[line.component] or 'no base unit'}. Enter the quantity in its base unit."
                )
        except ValueError as exc:
            counts.record(index, key, "rejected", str(exc))
            continue
        header = headers.setdefault(
            (parent, version),
            _Header(parent, version, starts, status, bom_type, batch_qty, yield_pct, ends, "effective_to" not in row),
        )
        if (
            header.bom_type,
            header.batch_qty,
            header.yield_pct,
            header.effective_from,
            header.effective_to,
            header.status,
        ) != (bom_type, batch_qty, yield_pct, starts, ends, status):
            counts.record(
                index, line.key, "rejected", f"The lines of {parent} v{version} disagree on the bill's header."
            )
            continue
        if any(part.line_no == line.line_no for part in header.lines):
            counts.record(index, line.key, "rejected", "This line number is repeated in the bill.")
            continue
        header.lines.append(line)

    existing = _versions(db)
    while rejected := _cycles(existing, headers):
        for version_key, circle in rejected.items():
            for line in headers.pop(version_key).lines:
                counts.record(line.index, line.key, "rejected", f"The bill of materials loops: {' → '.join(circle)}.")

    for (parent, version), header in sorted(headers.items()):
        if header.keep_end and (parent, version) in existing:
            header.effective_to = existing[parent, version]["effective_to"]
        old = existing.get((parent, version), {})
        header_fields = ("effective_from", "effective_to", "status", "bom_type", "batch_qty", "yield_pct")
        same_header = old.get("source") == SOURCE and all(old.get(f) == getattr(header, f) for f in header_fields)
        changes = []
        for line in header.lines:
            old_line = old.get("details", {}).get(line.line_no)
            if same_header and old_line == (line.component, line.qty_per, line.uom, line.scrap_pct):
                counts.record(line.index, line.key, "unchanged")
                continue
            counts.record(line.index, line.key, "updated" if old_line is not None else "loaded")
            changes.append(line)
        if dry_run or not changes:
            continue
        bom_id = _upsert_header(db, header)
        for line in changes:
            _upsert_line(db, bom_id, line)
        audit.record(
            db,
            actor,
            "bom.import",
            "bom",
            f"{parent} v{version}",
            after={"status": header.status, "effective_from": header.effective_from.isoformat(),
                   "lines": len(header.lines), "source": SOURCE, "bom_type": header.bom_type,
                   "batch_qty": str(header.batch_qty) if header.batch_qty is not None else None,
                   "yield_pct": str(header.yield_pct)},
            reason="the ERP sent this bill of materials",
        )  # fmt: skip
    if not dry_run:
        db.commit()
    return counts


def _versions(db: Session) -> dict[tuple[str, int], dict[str, Any]]:
    versions: dict[tuple[str, int], dict[str, Any]] = {}
    for row in db.execute(
        text("""
        select b.parent_item_code as parent, b.version, b.status, b.effective_from, b.effective_to,
               b.bom_type, b.batch_qty, b.yield_pct, b.source,
               l.line_no, l.component_item_code as component, l.qty_per, l.uom, l.scrap_pct
        from bom b left join bom_line l on l.bom_id = b.id
        order by b.parent_item_code, b.version, l.line_no
        """)
    ).mappings():
        found = versions.setdefault(
            (row["parent"], row["version"]),
            {
                **{
                    key: row[key]
                    for key in (
                        "parent",
                        "version",
                        "status",
                        "effective_from",
                        "effective_to",
                        "bom_type",
                        "batch_qty",
                        "yield_pct",
                        "source",
                    )
                },
                "parts": {},
                "details": {},
            },
        )
        if row["line_no"] is not None:
            found["parts"][row["line_no"]] = row["component"]
            found["details"][row["line_no"]] = (row["component"], row["qty_per"], row["uom"], row["scrap_pct"])
    return versions


def _cycles(
    existing: dict[tuple[str, int], dict[str, Any]],
    headers: dict[tuple[str, int], _Header],
) -> dict[tuple[str, int], list[str]]:
    candidate = existing.copy()
    for key, header in headers.items():
        previous = existing.get(key, {})
        candidate[key] = {
            "parent": header.parent,
            "version": header.version,
            "status": header.status,
            "effective_from": header.effective_from,
            "effective_to": previous.get("effective_to") if header.keep_end else header.effective_to,
            "parts": {**previous.get("parts", {}), **{line.line_no: line.component for line in header.lines}},
        }
    boundaries = set()
    for row in [*existing.values(), *candidate.values()]:
        boundaries.add(row["effective_from"])
        if row["effective_to"] is not None and row["effective_to"] < date.max:
            boundaries.add(row["effective_to"] + timedelta(days=1))
    rejected = {}
    for day in sorted(boundaries):
        before = mrp.effective_boms(list(existing.values()), day)
        after = mrp.effective_boms(list(candidate.values()), day)
        graph = {parent: list(row["parts"].values()) for parent, row in after.items()}
        changed = {
            parent for parent in before.keys() | after.keys() if _edges(before.get(parent)) != _edges(after.get(parent))
        }
        changed.update(parent for parent, row in after.items() if (parent, row["version"]) in headers)
        for parent in sorted(changed):
            circle = _cycle_at(graph, parent)
            if circle is None:
                continue
            for code in changed.intersection(circle):
                for version in (before.get(code), after.get(code)):
                    if version and (key := (code, version["version"])) in headers:
                        rejected[key] = circle
        # Also check uploaded draft or superseded versions before they can be made effective.
        proposed = [
            row
            for key, row in candidate.items()
            if key in headers
            and row["effective_from"] <= day
            and (row["effective_to"] is None or day <= row["effective_to"])
        ]
        alternate = {**graph, **{row["parent"]: list(row["parts"].values()) for row in proposed}}
        for row in proposed:
            parent = row["parent"]
            if circle := _cycle_at({**alternate, parent: list(row["parts"].values())}, parent):
                rejected[parent, row["version"]] = circle
    return rejected


def _cycle_at(graph: dict[str, list[str]], parent: str) -> list[str] | None:
    """Find a cycle through this parent even if an old, unrelated cycle is reachable from it."""
    path_from = {parent: parent}
    pending = [parent]
    while pending:
        item = pending.pop()
        for component in graph.get(item, []):
            if component == parent:
                backward = [parent]
                while item != parent:
                    backward.append(item)
                    item = path_from[item]
                return [parent, *reversed(backward)]
            if component not in path_from:
                path_from[component] = item
                pending.append(component)
    return None


def _edges(version: dict[str, Any] | None) -> tuple[int, dict[int, str]] | None:
    return (version["version"], version["parts"]) if version else None


def _upsert_header(db: Session, header: _Header) -> int:
    """The BOM row for this parent and version, made or updated."""
    found = db.execute(
        text("select id from bom where parent_item_code = :p and version = :v"),
        {"p": header.parent, "v": header.version},
    ).scalar()
    if found is None:
        return int(
            db.execute(
                text(
                    "insert into bom (parent_item_code, version, effective_from, effective_to, status, source, bom_type, batch_qty, "
                    "yield_pct) values (:p, :v, :f, :end, :s, :src, :t, :b, :y) returning id"
                ),
                {
                    "p": header.parent,
                    "v": header.version,
                    "f": header.effective_from,
                    "end": header.effective_to,
                    "s": header.status,
                    "src": SOURCE,
                    "t": header.bom_type,
                    "b": header.batch_qty,
                    "y": header.yield_pct,
                },
            ).scalar_one()
        )
    db.execute(
        text(
            "update bom set effective_from = :f, effective_to = :end, status = :s, source = :src, bom_type = :t, batch_qty = :b, "
            "yield_pct = :y, updated_at = now() where id = :id"
        ),
        {
            "f": header.effective_from,
            "end": header.effective_to,
            "s": header.status,
            "src": SOURCE,
            "t": header.bom_type,
            "b": header.batch_qty,
            "y": header.yield_pct,
            "id": found,
        },
    )
    return int(found)


def _upsert_line(db: Session, bom_id: int, line: _Line) -> bool:
    """The line under this BOM; True when it was made now."""
    found = db.execute(
        text("select id from bom_line where bom_id = :b and line_no = :n"), {"b": bom_id, "n": line.line_no}
    ).scalar()
    values = {
        "b": bom_id,
        "n": line.line_no,
        "c": line.component,
        "q": line.qty_per,
        "u": line.uom,
        "s": line.scrap_pct,
    }
    if found is None:
        db.execute(
            text(
                "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
                "values (:b, :n, :c, :q, :u, :s)"
            ),
            values,
        )
        return True
    db.execute(
        text("update bom_line set component_item_code = :c, qty_per = :q, uom = :u, scrap_pct = :s where id = :id"),
        {**values, "id": found},
    )
    return False
