"""A bill of materials changed on the screen: a new version from a date, never an edit in place.

The Planner of a company whose bills are the platform's (no ERP keeps them, `erp/ownership.py`) changes a component's
quantity or scrap, adds a component or takes one off. The whole new list of components becomes the next version of the
parent, in force from the date given; the version before stays as it was, so a past MRP run still reads what it used.
The rows go through the same checks as a file the ERP sends (`bom_import.import_bom`, run as a check), loops included.

A plan made before the change no longer matches the bills (the MRP release compares the live inputs with its snapshot and
refuses a stale run), so the answer names the open production orders the change reaches and the runs to make again.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import ownership
from p2p.formulas import mrp
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.masters import bom_import
from p2p.platform import audit, erp_mode
from p2p.platform.sod import Actor

SOURCE = "platform"
QTY = bom_import.QTY
FIELDS = ("component_item_code", "qty_per", "scrap_pct")


class BomEditError(Exception):
    """A change that is refused, with the HTTP status that says why (403 not yours, 409 the ERP's, 422 wrong)."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def read_only_reason(db: Session) -> str | None:
    """Why the bills cannot be changed here, or None when the platform keeps them."""
    if erp_mode.has_erp(db):
        return "Bills of material are kept by the ERP: change them there, and the next import brings the change here."
    if held := sorted(ownership.erp_owned(db, "bom", FIELDS)):
        return f"{', '.join(held)} of a bill of materials {'is' if len(held) == 1 else 'are'} kept by the ERP."
    return None


def _current(db: Session, parent: str, on: date) -> dict[str, Any] | None:
    """The version in force on the date (else the newest active one) with its lines, as the import reads them."""
    versions = [row for (p, _), row in bom_import._versions(db).items() if p == parent]  # noqa: SLF001 - the one reader
    found = mrp.effective_boms(versions, on).get(parent)
    if found is None:
        active = [row for row in versions if row["status"] == "active"]
        found = max(active, key=lambda row: row["version"]) if active else None
    return found


def _lines_of(version: dict[str, Any] | None) -> list[dict[str, str]]:
    if version is None:
        return []
    return [
        {"line_no": str(n), "component_item_code": c, "qty_per": format_qty(q), "scrap_pct": format_qty(s)}
        for n, (c, q, _, s) in sorted(version["details"].items())
    ]


def _clean(lines: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The components as sent, each with a line number (new components after the highest one sent)."""
    if not lines:
        raise BomEditError("A bill of materials needs at least one component.")
    taken = [int(n) for ln in lines if str(n := ln.get("line_no") or "").isdigit()]
    following = max(taken, default=0)
    out, seen = [], set()
    for ln in lines:
        code = str(ln.get("component_item_code") or "").strip()
        if code in seen:
            raise BomEditError(f"{code} is listed twice. Enter it once with the whole quantity.")
        seen.add(code)
        number = str(ln.get("line_no") or "")
        if not number.isdigit():
            following += 1
            number = str(following)
        out.append(
            {
                "line_no": number,
                "component_item_code": code,
                "qty_per": str(ln.get("qty_per") or "").strip(),
                "scrap_pct": str(ln.get("scrap_pct") or "0").strip(),
            }
        )
    return out


def _same(old: list[dict[str, str]], new: list[dict[str, str]]) -> bool:
    def key(rows: list[dict[str, str]]) -> set[tuple[str, Decimal, Decimal]]:
        try:
            return {(r["component_item_code"], Decimal(r["qty_per"]), Decimal(r["scrap_pct"])) for r in rows}
        except ArithmeticError:
            return set()

    return bool(old) and key(old) == key(new)


def save_version(
    db: Session,
    actor: Actor,
    parent: str,
    lines: list[dict[str, Any]],
    *,
    effective_from: date | None = None,
    reason: str,
    today: date | None = None,
) -> dict[str, Any]:
    """Make the next version of `parent` with these components, in force from `effective_from` (today by default).
    Checked as the ERP's file is, loops refused; audited with the lines before and after and the reason. Commits."""
    why = (reason or "").strip()
    if not why:
        raise BomEditError("Say why the bill of materials changes.")
    if blocked := read_only_reason(db):
        raise BomEditError(blocked, 409)
    today = today or business_today()
    starts = effective_from or today
    if starts < today:
        raise BomEditError("A change takes effect today or later: a past plan keeps the bill it used.")
    db.execute(text("select pg_advisory_xact_lock(hashtext('mrp_run'))"))
    items: dict[str, str | None] = {str(r[0]): r[1] for r in db.execute(text("select code, base_uom from item"))}
    if parent not in items:
        raise BomEditError(f"There is no item {parent}.", 404)
    current = _current(db, parent, starts)
    before = _lines_of(current)
    after = _clean(lines)
    if _same(before, after):
        raise BomEditError("Nothing changed: change a quantity, a scrap percentage or a component first.")
    version = 1 + int(
        db.execute(
            text("select coalesce(max(version), 0) from bom where parent_item_code = :p"), {"p": parent}
        ).scalar_one()
    )
    head = {
        "bom_type": current["bom_type"] if current else "assembly",
        "batch_qty": current["batch_qty"] if current else None,
        "yield_pct": current["yield_pct"] if current else Decimal(100),
    }
    rows: list[dict[str, str]] = [
        {
            "parent_item_code": parent, "version": str(version), "effective_from": starts.isoformat(), "status": "active",
            "bom_type": str(head["bom_type"]), "batch_qty": "" if head["batch_qty"] is None else str(head["batch_qty"]),
            "yield_pct": str(head["yield_pct"]), "uom": items.get(ln["component_item_code"]) or "", **ln,
        }
        for ln in after
    ]  # fmt: skip
    checked = bom_import.import_bom(db, actor, rows, dry_run=True, items=items)
    if checked.rejected:
        raise BomEditError(" ".join(dict.fromkeys(reason for _, reason in checked.rejected)))
    bom_id = db.execute(
        text(
            "insert into bom (parent_item_code, version, effective_from, status, source, bom_type, batch_qty, yield_pct) "
            "values (:p, :v, :f, 'active', :src, :t, :b, :y) returning id"
        ),
        {"p": parent, "v": version, "f": starts, "src": SOURCE, "t": head["bom_type"], "b": head["batch_qty"],
         "y": head["yield_pct"]},
    ).scalar_one()  # fmt: skip
    for row in rows:
        db.execute(
            text(
                "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
                "values (:b, :n, :c, :q, :u, :s)"
            ),
            {"b": bom_id, "n": int(row["line_no"]), "c": row["component_item_code"], "q": Decimal(row["qty_per"]).quantize(QTY),
             "u": row["uom"] or None, "s": Decimal(row["scrap_pct"]).quantize(QTY)},
        )  # fmt: skip
    affected = affected_orders(db, parent, starts)
    audit.record(
        db, actor, "bom.edit", "bom", f"{parent} v{version}",
        before={"version": current["version"] if current else None, "lines": before},
        after={"version": version, "effective_from": starts.isoformat(), "lines": after, "source": SOURCE,
               "orders": [o["order_no"] for o in affected]},
        reason=why,
    )  # fmt: skip
    db.commit()
    return {
        "parent_item_code": parent,
        "version": version,
        "previous_version": current["version"] if current else None,
        "effective_from": starts.isoformat(),
        "orders": affected,
        "stale_runs": stale_runs(db, {o["location_code"] for o in affected}),
    }


def _users_of(db: Session, parent: str, on: date) -> set[str]:
    """The parent and every item made from it, up the bills in force on the date (where it is used)."""
    edges = {
        p: list(row["parts"].values())
        for p, row in mrp.effective_boms(list(bom_import._versions(db).values()), on).items()
    }  # noqa: SLF001
    found, pending = {parent}, [parent]
    while pending:
        item = pending.pop()
        for p, parts in edges.items():
            if item in parts and p not in found:
                found.add(p)
                pending.append(p)
    return found


def affected_orders(db: Session, parent: str, on: date) -> list[dict[str, Any]]:
    """The open production orders whose product is made with this bill, directly or through a sub-assembly."""
    rows = db.execute(
        text(
            "select order_no, product_code, qty, need_by, location_code from production_order "
            "where status = 'open' and product_code = any(:codes) order by need_by, order_no"
        ),
        {"codes": sorted(_users_of(db, parent, on))},
    ).mappings()
    return [{**r, "qty": format_qty(r["qty"]), "need_by": r["need_by"].isoformat()} for r in rows]


def stale_runs(db: Session, locations: set[str]) -> list[str]:
    """The MRP runs not yet released at these places: planned on the old bill, so their release is refused until MRP
    runs again (`mrp/service._revalidate`)."""
    if not locations:
        return []
    return list(
        db.execute(
            text("select no from mrp_run where status = 'done' and parameters->>'location' = any(:locs) order by no"),
            {"locs": sorted(locations)},
        ).scalars()
    )


def versions(db: Session, parent: str) -> list[dict[str, Any]]:
    """Every version of a parent's bill, newest first, with who changed it and why when it was changed here."""
    rows = db.execute(
        text(
            "select b.version, b.status, b.effective_from, b.effective_to, b.source, b.created_at, "
            "(select count(*) from bom_line l where l.bom_id = b.id) as lines, "
            "(select a.reason from audit_event a where a.action = 'bom.edit' and a.entity = 'bom' "
            " and a.entity_id = b.parent_item_code || ' v' || b.version order by a.id desc limit 1) as reason "
            "from bom b where b.parent_item_code = :p order by b.version desc"
        ),
        {"p": parent},
    ).mappings()
    return [
        {
            "version": r["version"],
            "status": r["status"],
            "effective_from": r["effective_from"].isoformat(),
            "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
            "source": r["source"],
            "lines": int(r["lines"]),
            "reason": r["reason"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]
