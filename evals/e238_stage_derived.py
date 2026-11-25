"""E238: the stage of a request line is derived from the facts that decide it, never stored beside them.

Independence: the eval writes down the truth table itself (no decision is open; a sourcing decision was made; an order
line is not cancelled; a person cancelled the line) and compares the platform's column with it after every fact it
changes with plain SQL. It reads only `request_line`, `request`, `sourcing_decision` and `po_line`.

The plan's Challenge (§1.9 row 2) asks that the sourcing stage not be a second source of truth: whatever a writer
puts in the column, the stage has to be what the rows say. `request.status = 'closed'` follows the same rule: every
line ordered or cancelled, and open again when one is freed.
"""

from __future__ import annotations

import csv

import lib
import org_flow
from lib import World
from sqlalchemy import text

ID = "E238"
TITLE = "A request line's stage is derived from its facts, and a request closes and reopens with its lines"
REQUIREMENT = "Plan §1.9 row 2 / G9: `request_line.status` was written by several services, so it drifted from the facts"
PREFIX = "e238"


def _csv(name: str) -> list[dict[str, str]]:
    with (lib.DATASET / "master" / f"{name}.csv").open(
        encoding="utf-8", newline=""
    ) as fh:
        return list(csv.DictReader(fh))


def _stage(db: object, no: str) -> tuple[str, str]:
    row = db.execute(  # type: ignore[attr-defined]
        text(
            "select l.status, r.status from request_line l join request r on r.no = l.request_no "
            "where l.request_no = :n and l.line_no = 1"
        ),
        {"n": no},
    ).one()
    return str(row[0]), str(row[1])


def run(ctx: object) -> lib.Outcome:
    out = lib.Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)

    world: World = lib.build_world(PREFIX, with_stock=False)
    try:
        db = world.db
        location = next(
            r for r in _csv("location") if r["is_stock_location"].lower() == "true"
        )["code"]
        item = next(r for r in _csv("item") if r["stocked"].lower() == "true")["code"]
        supplier = next(r for r in _csv("supplier") if r["status"].lower() == "active")[
            "code"
        ]
        department = next(
            r for r in _csv("cost_centre") if r["active"].lower() == "true"
        )["department_code"]
        for no in ("E238-1", "E238-2"):
            db.execute(
                text(
                    "insert into request (no, requester, department_code, ship_to_location, type, channel, status, "
                    "total_value) values (:n, null, :d, :l, 'goods', 'form', 'approved', 1000.00)"
                ),
                {"n": no, "d": department, "l": location},
            )
            db.execute(
                text(
                    "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, need_by) "
                    "values (:n, 1, :i, 10, 'NOS', 100, '2026-12-01')"
                ),
                {"n": no, "i": item},
            )
        db.commit()

        # ---- nothing has happened: open, and the request is not closed ---------------------------------------
        org_flow.check(
            out,
            _stage(db, "E238-1") == ("open", "approved"),
            "a line with no facts yet is not open",
        )

        # ---- a sourcing decision: with the buyer ------------------------------------------------------------
        db.execute(
            text(
                "insert into sourcing_decision (request_no, line_no, method, reason) values ('E238-1', 1, 'rfq', 'eval')"
            )
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-1") == ("sourcing", "approved"),
            "a decided line is not sourcing",
        )

        # ---- an order line: ordered, and the request closes -------------------------------------------------
        db.execute(
            text(
                "insert into po (no, po_type, supplier_code, ship_to_location, status) "
                "values ('E238-PO', 'standard', :s, :l, 'approved')"
            ),
            {"s": supplier, "l": location},
        )
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, unit_price, "
                "gst_rate, taxable, status, source) values "
                "('E238-PO', 1, 'E238-1', 1, :i, 10, 'NOS', 100, 18, 0, 'open', 'award')"
            ),
            {"i": item},
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-1") == ("ordered", "closed"),
            "an ordered line did not close its request",
        )

        # ---- the order cancelled: back with the buyer, and the request open again ----------------------------
        db.execute(
            text("update po_line set status = 'cancelled' where po_no = 'E238-PO'")
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-1") == ("sourcing", "approved"),
            "a cancelled order left the line ordered",
        )

        # ---- a person cancels the line -----------------------------------------------------------------------
        db.execute(
            text(
                "update request_line set status = 'cancelled' where request_no = 'E238-1'"
            )
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-1") == ("cancelled", "closed"),
            "a cancelled line did not close the request",
        )

        # ---- a stage a writer asks for is the fact it is, not a second truth ----------------------------------
        # a migrated line arrives as 'ordered' (cutover_import): the word is kept while nothing contradicts it ...
        db.execute(
            text(
                "update request_line set status = 'ordered' where request_no = 'E238-2'"
            )
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-2")[0] == "ordered",
            "a line that arrived already ordered from another system lost it",
        )
        # ... and asking for it again reads the facts: with no order row behind it, the line is open
        db.execute(
            text("update request_line set status = 'open' where request_no = 'E238-2'")
        )
        db.commit()
        org_flow.check(
            out,
            _stage(db, "E238-2") == ("open", "approved"),
            "the column kept a stage the facts do not support",
        )

        # ---- what the plan's readers see: one source, so no disagreement over time ---------------------------
        # every line whose stage is not declared by another system: the column must be exactly what its rows imply
        disagreements = [
            (r[0], r[1])
            for r in db.execute(
                text(
                    "select l.status, d.derived from request_line l join (select l2.request_no, l2.line_no, "
                    "case when exists (select 1 from po_line p where p.request_no = l2.request_no "
                    "and p.request_line_no = l2.line_no and p.status <> 'cancelled') then 'ordered' "
                    "when exists (select 1 from sourcing_decision s where s.request_no = l2.request_no "
                    "and s.line_no = l2.line_no) then 'sourcing' else 'open' end as derived "
                    "from request_line l2) d on d.request_no = l.request_no and d.line_no = l.line_no "
                    "where l.cancelled_at is null and l.state_declared is null and l.status <> d.derived"
                )
            )
        ]
        org_flow.check(
            out,
            not disagreements,
            f"the stored stage disagrees with the facts on {disagreements[:3]}",
        )

        out.metrics["lines checked"] = 2
        out.notes.append(
            "The truth table is the eval's own: open, sourcing once a decision exists, ordered once an order line is "
            "not cancelled, cancelled when a person cancels; the request closes when no line is left open."
        )
        return out
    finally:
        org_flow.close(world)
