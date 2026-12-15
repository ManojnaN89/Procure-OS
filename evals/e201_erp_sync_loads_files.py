"""E201: an ERP sync loads exactly the dataset's files, and a second sync changes nothing.

Independence: the oracle is the six CSVs in `data/datasets/apex-v1/erp/`, read with `csv.DictReader`, and the company's
own tables read with SQL. Every expected count is a file's row count (18 items, 22 bill-of-materials lines, 13 stock rows,
2 open orders, 2 plan orders); every expected value is a cell of a file. No platform service works out an expected number.

Given a demo company with its masters and stock history (no bill of materials, no order and no plan of the simulated
ERP's), when the administrator syncs, then each file's rows are in the company's tables exactly once, the sync says it
took every row with no rejection, and the stock rows are counts, not inserts. When it syncs again, every row is reported
as already here and no table grows.
"""

from decimal import Decimal
from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

from p2p.formulas.calendar import business_now

ID = "E201"
TITLE = "An ERP sync loads exactly the dataset's files, and a second sync adds nothing"
REQUIREMENT = (
    "Stream B (erp/sync): the five files the simulated ERP sends land in item, bom/bom_line, stock_level (as a count), "
    "po/po_line (acknowledged) and production_order, one row each; the counts equal the CSVs; a second sync only "
    "reports the rows again and no table grows"
)
PREFIX = "e201"
GST = Decimal("0.18")


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    why = flow_mrp.missing_erp()
    if why:
        return flow_mrp.skip(out, why)
    company = flow_mrp.make(PREFIX, with_mrp=False)
    try:
        _run(out, company)
    finally:
        company.close()
    return out


def _count(db: Any, table: str) -> int:
    return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - a fixed table name


def _run(out: Outcome, company: flow_mrp.Company) -> None:
    from p2p.erp import sync as erp_sync
    from p2p.platform.sod import user

    db = company.db
    files = {name: flow_mrp.erp_rows(name) for name in flow_mrp.ERP_FILES}
    items, boms = files["items"], files["bom"]
    stock_rows, pos, plan = files["stock_on_hand"], files["open_pos"], files["production_plan"]

    # ---- given: the masters and the history are loaded; the ERP's own data is not ------------------------------
    # (the demo reset already loads the plant's bills of materials from the same file for its production orders, so
    # `bom` is not empty; what the ERP's own tables hold is nothing yet)
    for table in ("erp_connection", "erp_sync_run", "erp_sync_record", "mrp_run", "mrp_line"):
        flow_mrp.check(
            out, _count(db, table) == 0, f"before the sync {table} should be empty, it has {_count(db, table)}"
        )
    flow_mrp.check(out, _count(db, "po") == 0, "before the sync the plain demo company should have no purchase order")

    # ---- when: the administrator syncs the simulated ERP ------------------------------------------------------
    admin = company.login("admin")
    connection = erp_sync.ensure_connection(db, user(admin), dataset=lib.DATASET, exported_at=business_now())
    result = erp_sync.sync(db, user(admin), connection_id=connection)
    counts = result["counts"]

    # then every file's row count is what was taken in, and nothing was left out
    wanted = {
        "item_master": len(items),
        "bom": len(boms),
        "stock": len(stock_rows),
        "open_po": len(pos),
        "production_plan": len(plan),
    }
    for entity, rows in wanted.items():
        got = counts[entity]
        flow_mrp.check(
            out,
            got["rejected"] == 0 and got["loaded"] + got["updated"] == rows,
            f"{entity}: the file has {rows} rows, the sync reports {got}",
        )
    flow_mrp.check(
        out,
        len(erp_sync.run_detail(db, int(result["run_id"]))["records"]) == sum(wanted.values()),
        "every row the ERP sent should leave one erp_sync_record",
    )

    # ---- the item master, field by field -----------------------------------------------------------------------
    for row in items:
        found = (
            db.execute(
                text(
                    "select name, make_or_buy, default_lead_days, lot_size_min, low_level_code, standard_price, base_uom "
                    "from item where code = :c"
                ),
                {"c": row["code"]},
            )
            .mappings()
            .first()
        )
        if found is None:
            out.find("high", f"the ERP's item {row['code']} is not in the company")
            continue
        same = (
            str(found["name"]) == row["name"]
            and str(found["make_or_buy"]) == row["make_or_buy"]
            and int(found["default_lead_days"] or 0) == int(Decimal(row["default_lead_days"] or 0))
            and Decimal(found["lot_size_min"] or 0) == Decimal(row["lot_size_min"] or 0)
            and int(found["low_level_code"] or 0) == int(Decimal(row["low_level_code"] or 0))
            and Decimal(found["standard_price"] or 0) == Decimal(row["standard_price"] or 0)
            and str(found["base_uom"]) == row["base_uom"]
        )
        flow_mrp.check(out, same, f"item {row['code']}: the company's row is not the ERP's {row}")

    # ---- the bills of materials, line for line -----------------------------------------------------------------
    want_bom = {
        (r["parent_item_code"], int(r["line_no"]), r["component_item_code"], lib.D(r["qty_per"]),
         lib.D(r["scrap_pct"]), r["uom"], int(r["version"]), r["effective_from"], r["status"])
        for r in boms
    }  # fmt: skip
    got_bom = {
        (
            str(r[0]),
            int(r[1]),
            str(r[2]),
            Decimal(r[3]),
            Decimal(r[4]),
            str(r[5]),
            int(r[6]),
            r[7].isoformat(),
            str(r[8]),
        )
        for r in db.execute(
            text(
                "select b.parent_item_code, l.line_no, l.component_item_code, l.qty_per, l.scrap_pct, l.uom, "
                "b.version, b.effective_from, b.status from bom b join bom_line l on l.bom_id = b.id"
            )
        )
    }
    flow_mrp.check(
        out, _count(db, "bom_line") == len(boms), f"bom_line has {_count(db, 'bom_line')} rows, the file {len(boms)}"
    )
    flow_mrp.check(
        out, got_bom == want_bom, f"the bill of materials differs from bom.csv: {sorted(got_bom ^ want_bom)}"
    )

    # ---- the stock on hand, as a usable count ------------------------------------------------------------------
    for row in stock_rows:
        on_hand = db.execute(
            text("select on_hand from stock_level where item_code = :i and location_code = :l"),
            {"i": row["item_code"], "l": row["location_code"]},
        ).scalar()
        flow_mrp.check(
            out,
            on_hand is not None and Decimal(on_hand) == lib.D(row["qty"]),
            f"stock {row['item_code']}@{row['location_code']}: company {on_hand}, ERP {row['qty']}",
        )

    # ---- the open orders, acknowledged with their promised date and total ---------------------------------------
    item_gst = {r["code"]: Decimal(r.get("gst_rate_before") or 18) / 100 for r in lib.rows("master", "item")}
    for row in pos:
        head = (
            db.execute(
                text(
                    "select supplier_code, ship_to_location, status, total, acknowledged_at is not null as acked "
                    "from po where no = :n"
                ),
                {"n": row["po_no"]},
            )
            .mappings()
            .first()
        )
        if head is None:
            out.find("high", f"the ERP's open order {row['po_no']} is not in the company")
            continue
        taxable = (lib.D(row["qty"]) * lib.D(row["price"])).quantize(Decimal("0.01"))
        want_total = (taxable * (1 + item_gst.get(row["item_code"], GST))).quantize(Decimal("0.01"))
        flow_mrp.check(
            out,
            str(head["supplier_code"]) == row["supplier_code"]
            and str(head["ship_to_location"]) == row["location_code"]
            and str(head["status"]) == "acknowledged"
            and bool(head["acked"])
            and Decimal(head["total"]) == want_total,
            f"open order {row['po_no']}: company {dict(head)}, oracle supplier {row['supplier_code']} total {want_total}",
        )
        line = (
            db.execute(
                text(
                    "select item_code, qty, uom, base_qty, unit_price, promised_date, status "
                    "from po_line where po_no = :n order by line_no"
                ),
                {"n": row["po_no"]},
            )
            .mappings()
            .all()
        )
        flow_mrp.check(out, len(line) == 1, f"open order {row['po_no']} has {len(line)} lines, the ERP sent one")
        if line:
            one = line[0]
            flow_mrp.check(
                out,
                str(one["item_code"]) == row["item_code"]
                and Decimal(one["qty"]) == lib.D(row["qty"])
                and Decimal(one["base_qty"]) == lib.D(row["qty"])
                and Decimal(one["unit_price"]) == lib.D(row["price"])
                and one["promised_date"].isoformat() == row["promised_date"]
                and str(one["status"]) == "open",
                f"open order {row['po_no']} line is not the ERP's {row}",
            )

    # ---- the production plan, one order by its number ----------------------------------------------------------
    for row in plan:
        got = (
            db.execute(
                text(
                    "select product_code, qty, need_by, location_code, status from production_order where order_no = :n"
                ),
                {"n": row["order_no"]},
            )
            .mappings()
            .all()
        )
        flow_mrp.check(out, len(got) == 1, f"plan order {row['order_no']} is in the company {len(got)} times")
        if got:
            one = got[0]
            flow_mrp.check(
                out,
                str(one["product_code"]) == row["product_code"]
                and Decimal(one["qty"]) == lib.D(row["qty"])
                and one["need_by"].isoformat() == row["need_by"]
                and str(one["location_code"]) == row["location_code"]
                and str(one["status"]) == "open",
                f"plan order {row['order_no']} is not the ERP's {row}",
            )

    # ---- when: the same files are synced again -----------------------------------------------------------------
    tables = ("item", "bom", "bom_line", "po", "po_line", "production_order", "stock_movement", "stock_level")
    before = {table: _count(db, table) for table in tables}
    again = erp_sync.sync(db, user(admin), connection_id=connection)
    after = {table: _count(db, table) for table in tables}
    flow_mrp.check(
        out,
        after == before,
        f"a second sync changed the row counts: { {t: (before[t], after[t]) for t in tables if before[t] != after[t]} }",
    )
    flow_mrp.check(
        out,
        again["counts"]["item_master"]["updated"] == len(items)
        and again["counts"]["bom"]["updated"] == len(boms)
        and again["counts"]["stock"]["updated"] == len(stock_rows)  # "the shelf already agrees" is an update (d086abf)
        and again["counts"]["open_po"]["updated"] == len(pos)
        and again["counts"]["production_plan"]["updated"] == len(plan)
        and all(c["rejected"] == 0 for c in again["counts_by_entity"].values()),
        f"the second sync's counts are not every row reported again: {again['counts']}",
    )
    flow_mrp.check(
        out, _count(db, "stock_movement") == before["stock_movement"], "a second sync posted a stock movement"
    )

    out.metrics = {
        "items": len(items),
        "bom lines": len(boms),
        "stock rows": len(stock_rows),
        "open orders": len(pos),
        "plan orders": len(plan),
        "sync records": sum(wanted.values()),
        "first sync": {e: f"{c['loaded']}+{c['updated']}" for e, c in result["counts_by_entity"].items()},
        "second sync": {e: f"{c['loaded']}+{c['updated']}" for e, c in again["counts_by_entity"].items()},
    }
    out.notes.append(
        "The plain demo reset already imports the dataset's inputs/ demand, so PRO-CKN-2627-00001 and PRO-CKN-2627-00002 are in production_order "
        "before the sync; the eval only requires the ERP's own two orders to be there once each."
    )
    out.notes.append(
        "An item already in the master data is reported as updated, which is why the first sync's item count is 18 "
        "updated, not 18 loaded."
    )
