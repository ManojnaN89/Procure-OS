"""E200: the MRP run against the generator's worked answer key.

The company is the demo's own (`demo reset apex --mrp`: the simulated ERP's items with their make/buy flag, lead time,
smallest lot and level; its bills of materials; the stock on hand and the brief's held lots and safety stock; the
acknowledged open orders; the production plan). Then MRP runs, and every item's gross requirement, net requirement,
planned quantity and order-by date are compared with `erp/mrp_expected.csv`, which the generator worked out by hand and
which shares no code with `formulas/mrp.py`.

The stream that writes those files is still writing them: when the folder is not there the eval says so and skips.
"""

from decimal import ROUND_CEILING
from typing import Any

import flow_mrp
import lib
from lib import D, Outcome, rows
from sqlalchemy import text

ID = "E200"
TITLE = "MRP explodes the plan and nets it exactly as the worked answer key says"
REQUIREMENT = "ERP to MRP to store check; plan -> BOM explosion -> netting -> lead-time offset, against erp/mrp_expected.csv"
ERP = lib.DATASET / "erp"
FILES = ("items", "bom", "stock_on_hand", "open_pos", "production_plan", "mrp_expected")
FIGURES = ("gross", "net", "planned_qty", "order_by")


def skip(out: Outcome, why: str) -> Outcome:
    out.notes.append(why)
    out.metrics["skipped"] = why
    out.skipped = True  # type: ignore[attr-defined]
    return out


def _first_shortage_explains(line: dict[str, Any], want: dict[str, str]) -> bool:
    """The answer key dates the order from the first requirement. The plan dates it from the first requirement the
    stock does not cover (time-phased netting, 30 Nov): stock that covers the early claims leaves the later ones short.
    The eval finds that date itself from the claims by their dates, the key's stock, incoming and safety, and accepts
    the plan's date only when it is that day's order date: after the key's, before the shortage."""
    claims = sorted(line.get("claims") or [], key=lambda c: str(c["need_on"]))
    supply = D(want["on_hand"]) + D(want["incoming"])
    wanted = D(want["safety"])
    shortage = None
    for need_on in sorted({str(c["need_on"])[:10] for c in claims}):
        wanted += sum((D(c["qty"]) for c in claims if str(c["need_on"])[:10] == need_on), D("0"))
        if wanted > supply:
            shortage = need_on
            break
    mine = str(line["order_by"])[:10]
    return (
        shortage is not None
        and str(line["need_on"])[:10] == shortage
        and str(line.get("first_need_on"))[:10] == want["need_date"][:10]
        and want["order_by"][:10] < mine < shortage
    )


def _items(db: Any, found: list[dict[str, str]]) -> None:
    """The ERP's item master, its new columns included (an item already in the company is brought up to date)."""
    categories = {str(r[0]) for r in db.execute(text("select code from item_category"))}
    existing = {str(r[0]) for r in db.execute(text("select code from item"))}
    for row in found:
        values = {
            "code": row["code"],
            "name": row["name"],
            "category_code": row["category_code"]
            if row["category_code"] in categories
            else None,
            "kind": row["kind"] or None,
            "base_uom": row["base_uom"] or "NOS",
            "purchase_uom": row["purchase_uom"] or None,
            "moq": int(D(row["moq"])) if row["moq"] else None,
            "standard_price": D(row["standard_price"], "0")
            if row["standard_price"]
            else None,
            "default_lead_days": int(D(row["default_lead_days"]))
            if row["default_lead_days"]
            else 0,
            "make_or_buy": row["make_or_buy"] or "buy",
            "lot_size_min": D(row["lot_size_min"], "0") if row["lot_size_min"] else 0,
            "low_level_code": int(D(row["low_level_code"]))
            if row["low_level_code"]
            else 0,
        }
        if row["code"] in existing:
            db.execute(
                text(
                    "update item set name = :name, base_uom = :base_uom, purchase_uom = :purchase_uom, moq = :moq, "
                    "standard_price = :standard_price, default_lead_days = :default_lead_days, "
                    "make_or_buy = :make_or_buy, lot_size_min = :lot_size_min, "
                    "low_level_code = :low_level_code where code = :code"
                ),
                values,
            )
        else:
            db.execute(
                text(
                    "insert into item (code, name, category_code, kind, base_uom, purchase_uom, moq, standard_price, "
                    "default_lead_days, make_or_buy, lot_size_min, low_level_code, active) values (:code, :name, "
                    ":category_code, :kind, :base_uom, :purchase_uom, :moq, :standard_price, :default_lead_days, "
                    ":make_or_buy, :lot_size_min, :low_level_code, true)"
                ),
                values,
            )


def _boms(db: Any, found: list[dict[str, str]]) -> None:
    """One `bom` row per parent, version and start date, with its lines in line order."""
    heads: dict[tuple[str, str, str, str], int] = {}
    for row in found:
        key = (
            row["parent_item_code"],
            row["version"],
            row["effective_from"],
            row["status"],
        )
        if key not in heads:
            heads[key] = int(
                db.execute(
                    text(
                        "insert into bom (parent_item_code, version, effective_from, status) "
                        "values (:p, :v, :f, :s) returning id"
                    ),
                    {"p": key[0], "v": int(key[1]), "f": key[2], "s": key[3]},
                ).scalar_one()
            )
        db.execute(
            text(
                "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
                "values (:b, :n, :c, :q, :u, :s)"
            ),
            {
                "b": heads[key],
                "n": int(row["line_no"]),
                "c": row["component_item_code"],
                "q": D(row["qty_per"]),
                "u": row["uom"] or None,
                "s": D(row["scrap_pct"], "0"),
            },
        )


def _stock(world: Any, found: list[dict[str, str]]) -> None:
    """The ERP's stock on hand, as the store's count (usable only: the held lots are the demo company's own business)."""
    from p2p.receiving.stock import post_count

    for row in found:
        qty = D(row["qty"])
        if qty == 0:
            continue
        post_count(
            world.db,
            world.logins["Store"],
            row["item_code"],
            row["location_code"],
            qty,
            "the ERP's stock on hand",
        )


def _plan(db: Any, found: list[dict[str, str]]) -> None:
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
            "values ('the simulated ERP plan', '{}', :n, 0, 0, 'eval') returning id"
        ),
        {"n": len(found)},
    ).scalar_one()
    for row in found:
        db.execute(
            text(
                "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id, "
                "reason) values (:no, :p, :q, :d, :loc, 'open', :i, :r)"
            ),
            {
                "no": row["order_no"],
                "p": row["product_code"],
                "q": D(row["qty"]),
                "d": row["need_by"],
                "loc": row["location_code"],
                "i": import_id,
                "r": row.get("reason") or None,
            },
        )


def _open_pos(db: Any, found: list[dict[str, str]], suppliers: list[str]) -> None:
    """The acknowledged orders the ERP still expects, as orders the supplier has promised line by line."""
    lines: dict[str, list[dict[str, str]]] = {}
    for row in found:
        lines.setdefault(row["po_no"], []).append(row)
    for no, heads in lines.items():
        supplier = heads[0]["supplier_code"] or (suppliers[0] if suppliers else None)
        if supplier is None:
            continue
        db.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
                "values (:no, :s, :loc, 'acknowledged', 0, 0)"
            ),
            {"no": no, "s": supplier, "loc": heads[0]["location_code"]},
        )
        for n, row in enumerate(heads, start=1):
            db.execute(
                text(
                    "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, "
                    "uom, base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
                    "values (:no, :n, :req, :n, :item, :item, :q, :u, :q, :price, 18, 0, :promised, :promised, "
                    "'contract', 'open')"
                ),
                {
                    "no": no,
                    "n": n,
                    "req": f"ERP-{no}",
                    "item": row["item_code"],
                    "q": D(row["qty"]),
                    "u": row["uom"] or "NOS",
                    "price": D(row["price"], "1") or 1,
                    "promised": row["promised_date"] or None,
                },
            )
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by) "
                "select po_no, line_no, request_no, request_line_no, qty, need_by from po_line where po_no = :no"
            ),
            {"no": no},
        )  # each order line carries its one source, as the ERP load makes it


def run(ctx: Any) -> Outcome:

    out = Outcome(True)
    if not ERP.is_dir():
        return skip(
            out,
            f"the dataset has no {ERP} folder yet (the ERP files are written by another stream)",
        )
    missing = [name for name in FILES if not (ERP / f"{name}.csv").is_file()]
    if missing:
        return skip(
            out, f"the dataset's erp/ folder has no {', '.join(missing)}.csv yet"
        )

    # The company is the demo's own: built by `demo reset --mrp`, so it carries the brief's stock, its held lots, its
    # safety stock and the plant's holiday calendar. The oracle is still the hand-worked mrp_expected.csv, never the
    # engine's own figures; the sync that fills the company is checked on its own by E201.
    world = flow_mrp.make("e200", with_mrp=True)
    try:
        return _compare(out, world)
    finally:
        world.close()  # its logins are the demo's own addresses: the next eval must be free to make its company


def _compare(out: Outcome, world: flow_mrp.Company) -> Outcome:
    result = flow_mrp.run_mrp(world)
    got = {ln["item_code"]: ln for ln in result["lines"]}
    expected = {row["item_code"]: row for row in rows("erp", "mrp_expected")}

    compared = agree = 0
    differences: list[str] = []
    for code, want in expected.items():
        line = got.get(code)
        if line is None:
            differences.append(f"{code}: the run planned no line for it")
            continue
        for figure in FIGURES:
            compared += 1
            mine = str(line[figure])
            theirs = str(want[figure])
            if figure == "planned_qty" and want["uom"].upper() in flow_mrp.WHOLE_UNITS:
                theirs = str(D(theirs).to_integral_value(rounding=ROUND_CEILING))  # whole pieces only (8 Dec)
            same = (
                D(mine) == D(theirs)
                if figure != "order_by"
                else (mine or "")[:10] == theirs[:10] or _first_shortage_explains(line, want)
            )
            if same:
                agree += 1
            else:
                differences.append(f"{code} {figure}: platform {mine}, oracle {theirs}")
    for code in sorted(set(got) - set(expected)):
        differences.append(f"{code}: the run planned it and the answer key does not")

    out.metrics = {
        "plan orders": len(rows("erp", "production_plan")),
        "items in the answer key": len(expected),
        "figures compared": compared,
        "agreement %": lib.pct(agree, compared),
        "differences": len(differences),
    }
    for text_ in differences[:20]:
        out.find("high", text_)
    if len(differences) > 20:
        out.find(
            "high",
            f"and {len(differences) - 20} more differences (see the counts above)",
        )
    if not expected:
        out.find(
            "medium",
            "the answer key is empty: there is nothing to compare the run with",
        )
    return out
