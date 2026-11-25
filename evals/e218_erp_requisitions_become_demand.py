"""E218: the ERP's own purchase requisitions become demand the store is asked for, once, with its kind and its key.

Independent oracle: the eval writes the requisition file itself and reads the company's masters from the dataset's CSV
files (`master/item.csv` for the unit and `master/location.csv` for the main stock place). Every expected value - the
quantity, the unit, the need-by date, the place, which rows are netted and which row must be refused - is the eval's own,
written before the platform is asked anything. Nothing is reserved and no purchase request is raised by an import.
"""

import csv
import tempfile
from pathlib import Path
from typing import Any

import lib
from lib import Outcome
from sqlalchemy import text

ID = "E218"
TITLE = "ERP purchase requisitions become demand the store checks, with their kind and key"
REQUIREMENT = (
    "WP4: an ERP PR file (its own kind and column mapping) becomes material requirements of kind stock with an explicit "
    "demand_key, each netted row marked as netted by the ERP, one material request per requisition, and a bad row left "
    "out with its reason; nothing reserved or bought by the import"
)
PREFIX = "e218"


def rows(name: str) -> list[dict[str, str]]:
    return lib.rows("master", name)


def write_pr(folder: Path, records: list[list[str]]) -> Path:
    path = folder / "erp_pr.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["pr_no", "line_no", "item_code", "qty", "unit", "need_by", "location_code", "basis", "status"])
        writer.writerows(records)
    return path


def run(ctx: Any) -> Outcome:
    from p2p.requests import demand

    out = Outcome(True)
    items = {r["code"]: r for r in rows("item") if r.get("stocked") == "true" and r.get("kind", "goods") != "service"}
    main = sorted(r["code"] for r in rows("location") if r.get("is_stock_location") == "true")[0]
    first, second = sorted(items)[0], sorted(items)[1]
    world = lib.build_world(PREFIX, with_stock=False)
    folder = Path(tempfile.mkdtemp(prefix="e218"))
    try:
        db = world.db
        # ---- the oracle, before anything is loaded ------------------------------------------------------------
        want = {
            "10": (first, lib.D("120"), items[first]["base_uom"], "2026-12-18", main, False),
            "20": (second, lib.D("45"), items[second]["base_uom"], "2026-12-11", main, True),
        }
        path = write_pr(
            folder,
            [
                ["PR-9A", "10", first, "120", items[first]["base_uom"], "2026-12-18", main, "gross", ""],
                ["PR-9A", "20", second, "45", items[second]["base_uom"], "2026-12-11", "", "net", ""],
                ["PR-9A", "30", "NO-SUCH-ITEM", "5", "NOS", "2026-12-12", main, "", ""],
            ],
        )

        report = demand.import_demand(db, path)

        # ---- one badly named row is left out, the rest is demand ------------------------------------------------
        check(out, report.rejected and "NO-SUCH-ITEM" in report.rejected[0].reason,
              f"the unknown item was not refused: {[p.reason for p in report.rejected]}")  # fmt: skip
        check(
            out, report.loaded.get("erp_pr") == 2, f"the import loaded {report.loaded} rows, the file has 2 good ones"
        )
        found = {
            str(r["line_key"]): r
            for r in db.execute(text("select * from material_requirement where source_doc_no = 'PR-9A'")).mappings()
        }
        check(out, set(found) == {"10", "20"}, f"the requisition's lines are {sorted(found)}")
        for line, (item, qty, unit, need, place, netted) in want.items():
            row = found.get(line)
            if row is None:
                continue
            check(out, row["item_code"] == item and lib.D(row["qty"]) == qty and row["unit"] == unit,
                  f"line {line}: {row['item_code']} {row['qty']} {row['unit']} is not the file's {item} {qty} {unit}")  # fmt: skip
            check(out, str(row["need_by"]) == need, f"line {line}: needed by {row['need_by']}, the file says {need}")
            check(out, row["location_code"] == place, f"line {line}: at {row['location_code']}, not {place}")
            check(out, (row["source_kind"], row["requirement_kind"], row["status"]) == ("erp_pr", "stock", "open"),
                  f"line {line}: {row['source_kind']}/{row['requirement_kind']}/{row['status']}")  # fmt: skip
            check(out, bool(row["netted_by_erp"]) is netted and row["basis"] == ("net" if netted else "gross"),
                  f"line {line}: netted_by_erp {row['netted_by_erp']} basis {row['basis']}, the file says netted={netted}")  # fmt: skip
            check(out, row["demand_key"] == f"erp_pr:PR-9A:{line}",
                  f"line {line}: demand_key {row['demand_key']}")  # fmt: skip

        # ---- one material request for the requisition, and the store is asked ------------------------------------
        head = (
            db.execute(text("select no, order_no, source_kind from material_request where order_no = 'PR-9A'"))
            .mappings()
            .all()
        )
        check(out, len(head) == 1, f"the requisition made {len(head)} material requests, one is wanted")
        if head:
            lines = {
                str(r[0]): lib.D(r[1])
                for r in db.execute(
                    text("select item_code, need_qty from material_request_line where mr_no = :m"),
                    {"m": head[0]["no"]},
                )
            }
            check(out, lines == {first: want["10"][1], second: want["20"][1]},
                  f"the material request asks for {lines}, the file {first} {want['10'][1]} and {second} {want['20'][1]}")  # fmt: skip
        proposed = db.execute(text("select count(*) from stock_check where status = 'proposed'")).scalar_one()
        check(out, proposed == 1, f"{proposed} stock checks wait for the storekeeper, the import should propose one")
        reserved = db.execute(text("select coalesce(sum(reserved_qty), 0) from material_request_line")).scalar_one()
        check(out, lib.D(reserved) == 0, f"{reserved} was set aside by the import: an import only proposes (D-4)")
        requests = db.execute(text("select count(*) from request")).scalar_one()
        check(out, requests == 0, f"the import raised {requests} purchase requests by itself")
        out.metrics["rows loaded"] = report.loaded.get("erp_pr")
        out.metrics["requisition lines"] = len(found)
        out.metrics["netted lines"] = sum(1 for r in found.values() if r["netted_by_erp"])
        out.notes.append(f"{first} 120 {items[first]['base_uom']} gross and {second} 45 {items[second]['base_uom']} "
                         f"netted, at {main}; the unknown item refused; one material request, one check proposed.")  # fmt: skip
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
