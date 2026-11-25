"""E219: the same ERP requisition twice loads nothing new, and a requisition the ERP changed or cancelled is applied.

Independent oracle: the requisition file is the eval's own, and the expected effects are the ones the design says a
re-sent row has (rule Q21): the same values are skipped; a smaller quantity cuts what the store was asked for; a row
cancelled in the ERP cancels that line's demand. Every figure checked is written here, before the platform runs.
"""

import csv
import tempfile
from pathlib import Path
from typing import Any

import lib
from lib import Outcome
from sqlalchemy import text

ID = "E219"
TITLE = "An ERP requisition sent twice, changed and cancelled: skipped, cut, cancelled"
REQUIREMENT = (
    "WP4: the same requisition file loads nothing the second time; a smaller quantity cuts the material request line "
    "and the requirement; a cancelled line cancels both; every change is recorded with what it did"
)
PREFIX = "e219"


def write_pr(folder: Path, records: list[list[str]]) -> Path:
    path = folder / "erp_pr.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["pr_no", "line_no", "item_code", "qty", "unit", "need_by", "location_code", "basis", "status"])
        writer.writerows(records)
    return path


def state(db: Any, doc_no: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The requirement and its material request line, as they now stand."""
    requirement = dict(
        db.execute(
            text("select qty, status from material_requirement where source_doc_no = :d and line_key = '10'"),
            {"d": doc_no},
        )
        .mappings()
        .one()
    )
    line = dict(
        db.execute(
            text(
                "select l.need_qty, l.status from material_request_line l "
                "join material_requirement r on r.id = l.requirement_id "
                "where r.source_doc_no = :d and r.line_key = '10'"
            ),
            {"d": doc_no},
        )
        .mappings()
        .one()
    )
    return requirement, line


def run(ctx: Any) -> Outcome:
    from p2p.requests import demand

    out = Outcome(True)
    items = {r["code"]: r for r in lib.rows("master", "item") if r.get("stocked") == "true"}
    main = sorted(r["code"] for r in lib.rows("master", "location") if r.get("is_stock_location") == "true")[0]
    item = sorted(items)[0]
    unit = items[item]["base_uom"]
    world = lib.build_world(PREFIX, with_stock=False)
    folder = Path(tempfile.mkdtemp(prefix="e219"))
    try:
        db = world.db
        first = write_pr(folder, [["PR-9B", "10", item, "60", unit, "2026-12-20", main, "", ""]])
        demand.import_demand(db, first)
        requirement, line = state(db, "PR-9B")
        check(out, lib.D(requirement["qty"]) == lib.D(60) and lib.D(line["need_qty"]) == lib.D(60),
              f"the first load made {requirement['qty']} / {line['need_qty']}, the file says 60")  # fmt: skip

        # ---- the same file again: nothing new ---------------------------------------------------------------
        again = demand.import_demand(
            db, write_pr(folder, [["PR-9B", "10", item, "60", unit, "2026-12-20", main, "", ""]])
        )
        check(out, again.rows_loaded == 0, f"the same file loaded {again.rows_loaded} rows again")
        check(out, db.execute(text("select count(*) from material_requirement where source_doc_no = 'PR-9B'")).scalar_one() == 1,
              "the same requisition made a second requirement")  # fmt: skip
        check(out, db.execute(text("select count(*) from demand_change")).scalar_one() == 0,
              "an unchanged file was recorded as a change")  # fmt: skip

        # ---- the ERP cuts it to 25: both the requirement and what the store was asked for come down -------------
        demand.import_demand(db, write_pr(folder, [["PR-9B", "10", item, "25", unit, "2026-12-20", main, "", ""]]))
        requirement, line = state(db, "PR-9B")
        check(
            out, lib.D(requirement["qty"]) == lib.D(25), f"the requirement still says {requirement['qty']}, the ERP 25"
        )
        check(out, lib.D(line["need_qty"]) == lib.D(25), f"the material request still asks {line['need_qty']}, not 25")
        change = db.execute(text("select what from demand_change where doc_no = 'PR-9B'")).scalar_one()
        check(out, list(change) == ["qty_down"], f"the change was recorded as {change}, not a quantity cut")

        # ---- the ERP cancels the line: it and what the store was asked for are cancelled -----------------------
        demand.import_demand(
            db, write_pr(folder, [["PR-9B", "10", item, "25", unit, "2026-12-20", main, "", "cancelled"]])
        )
        requirement, line = state(db, "PR-9B")
        check(out, (requirement["status"], line["status"]) == ("cancelled", "cancelled"),
              f"the cancelled line stands at {requirement['status']}/{line['status']}")  # fmt: skip
        head = db.execute(text("select status from material_request where order_no = 'PR-9B'")).scalar_one()
        check(out, head == "cancelled", f"the material request is {head} with nothing left open")
        out.metrics["changes applied"] = db.execute(text("select count(*) from demand_change")).scalar_one()
        out.metrics["requests raised"] = db.execute(text("select count(*) from request")).scalar_one()
        out.notes.append(
            "60 -> 25 (cut, recorded as qty_down) -> cancelled, on one requisition line, with nothing bought."
        )
    finally:
        world.db.close()
        from p2p.platform import routing, tenants

        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)
    return out


def check(out: Outcome, ok: bool, message: str) -> bool:
    if not ok:
        out.find("high", message)
    return bool(ok)
