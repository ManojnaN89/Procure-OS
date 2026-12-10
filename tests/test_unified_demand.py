"""Unified demand (WP4): every source of a requirement says what kind of need it is, carries one explicit key and says
whether the ERP had already netted stock off it.

An ERP purchase requisition is demand like an order's component (its own file, mapping and policy), a restock run records
what it raised, and a service or a non-stock need never asks the store. Worked on the main demo company, Apex Pumps.
"""

import csv
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_material_requests import Apex, _check, _set_stock, apex, company  # noqa: F401 - fixtures

from p2p.formulas.calendar import business_today
from p2p.platform import audit
from p2p.requests import demand, demand_sources, material, replenishment, stock_check

D = Decimal
PLANT = "PLT-CKN"


def _erp_pr(apex: Apex, rows: list[list[str]]) -> demand.DemandReport:
    """Load an ERP purchase requisition file, as the local ERP connector would."""
    folder = apex.folder / uuid.uuid4().hex[:6]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "erp_pr.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["pr_no", "line_no", "item_code", "qty", "unit", "need_by", "location_code", "basis", "status"])
        writer.writerows(rows)
    return demand.import_demand(apex.db, path)


def _requirements(apex: Apex, doc_no: str) -> list[dict[str, object]]:
    return [
        dict(r)
        for r in apex.db.execute(
            text("select * from material_requirement where source_doc_no = :d order by line_key"), {"d": doc_no}
        ).mappings()
    ]


def test_an_erp_purchase_requisition_is_demand_with_its_own_key_and_kind(apex: Apex) -> None:
    report = _erp_pr(
        apex,
        [
            ["PR-77", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", ""],
            ["PR-77", "20", "RM-06", "100", "NOS", "2026-12-10", "", "", ""],
        ],
    )

    assert report.rejected == [] and report.loaded.get("erp_pr") == 2
    rows = _requirements(apex, "PR-77")
    assert [(r["line_key"], r["qty"], r["location_code"]) for r in rows] == [
        ("10", D("40.0000"), PLANT),
        ("20", D("100.0000"), PLANT),  # a row that names no place goes to the main stock location
    ]
    assert {(r["source_kind"], r["requirement_kind"], r["netted_by_erp"], r["status"]) for r in rows} == {
        ("erp_pr", "stock", False, "open")
    }
    assert [r["demand_key"] for r in rows] == ["erp_pr:PR-77:10", "erp_pr:PR-77:20"]
    # the store is asked for it like a production order's component: one material request for the requisition
    mr = apex.db.execute(
        text("select no, order_no, source_kind, product_code from material_request where order_no = 'PR-77'")
    ).one()
    assert (mr.order_no, mr.source_kind, mr.product_code) == ("PR-77", "erp_pr", None)
    assert stock_check.pending(apex.db, mr_no=mr.no), "the store check runs by itself on new demand (D-3)"


def test_the_same_requisition_file_twice_loads_nothing_more(apex: Apex) -> None:
    rows = [["PR-78", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", ""]]
    _erp_pr(apex, rows)
    before = apex.db.execute(text("select count(*) from material_requirement")).scalar_one()

    again = _erp_pr(apex, rows)

    assert again.rows_loaded == 0 and again.already_loaded == 1  # the row this file holds
    assert apex.db.execute(text("select count(*) from material_requirement")).scalar_one() == before
    assert apex.db.execute(text("select count(*) from material_request where order_no = 'PR-78'")).scalar_one() == 1


def test_a_requisition_sent_again_with_less_cuts_what_the_store_was_asked_for(apex: Apex) -> None:
    _erp_pr(apex, [["PR-79", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", ""]])

    changed = _erp_pr(apex, [["PR-79", "10", "RM-01", "25", "NOS", "2026-12-15", PLANT, "gross", ""]])

    assert changed.rows_changed == 1 and changed.changes[0].what == ["qty_down"]
    (mr_no,) = apex.db.execute(text("select no from material_request where order_no = 'PR-79'")).scalars()
    need = apex.db.execute(
        text("select need_qty, status from material_request_line where mr_no = :m and item_code = 'RM-01'"),
        {"m": mr_no},
    ).one()
    assert (D(need.need_qty), need.status) == (D(25), "open")
    requirement = _requirements(apex, "PR-79")[0]
    assert D(str(requirement["qty"])) == D(25)


def test_a_cancelled_requisition_line_cancels_what_the_store_was_asked_for(apex: Apex) -> None:
    _erp_pr(apex, [["PR-80", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", ""]])

    cancelled = _erp_pr(apex, [["PR-80", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", "cancelled"]])

    assert cancelled.rows_changed == 1
    assert _requirements(apex, "PR-80")[0]["status"] == "cancelled"
    mr = apex.db.execute(text("select no, status from material_request where order_no = 'PR-80'")).one()
    assert mr.status == "cancelled"
    assert (
        apex.db.execute(text("select status from material_request_line where mr_no = :m"), {"m": mr.no}).scalar_one()
        == "cancelled"
    )


def test_a_requisition_the_erp_already_netted_takes_no_stock_and_says_so(apex: Apex) -> None:
    _set_stock(apex, "RM-01", "100")
    _set_stock(apex, "RM-06", "100")

    _erp_pr(
        apex,
        [
            ["PR-81", "10", "RM-01", "40", "NOS", "2026-12-15", PLANT, "gross", ""],
            ["PR-81", "20", "RM-06", "40", "NOS", "2026-12-15", PLANT, "net", ""],
        ],
    )

    rows = {r["item_code"]: r for r in _requirements(apex, "PR-81")}
    assert (rows["RM-01"]["netted_by_erp"], rows["RM-01"]["basis"]) == (False, "gross")
    assert (rows["RM-06"]["netted_by_erp"], rows["RM-06"]["basis"]) == (True, "net")
    # the check counts the shelf for the gross line and never for the net one (the ERP already did)
    (proposal,) = stock_check.pending(apex.db)
    from_stock = {line["item_code"]: D(line["from_stock"]) for line in proposal["lines"]}
    assert from_stock == {"RM-01": D(40), "RM-06": D(0)}


def test_a_requisition_row_that_makes_no_sense_is_left_out_with_its_reason(apex: Apex) -> None:
    report = _erp_pr(
        apex,
        [
            ["PR-82", "10", "NO-SUCH", "10", "NOS", "2026-12-15", PLANT, "", ""],
            ["PR-82", "20", "RM-01", "10", "NOS", "2026-12-15", "NO-PLACE", "", ""],
            ["PR-82", "30", "RM-01", "10", "NOS", "2026-12-15", PLANT, "sometimes", ""],
            ["PR-82", "40", "RM-01", "0", "NOS", "2026-12-15", PLANT, "", ""],
        ],
    )

    assert report.rows_loaded == 0
    reasons = [p.reason for p in report.rejected]
    assert any("NO-SUCH" in r for r in reasons) and any("NO-PLACE" in r for r in reasons)
    assert any("gross or net" in r for r in reasons) and any("more than zero" in r for r in reasons)


def test_a_requirement_always_has_one_key_and_no_two_rows_share_it(apex: Apex) -> None:
    _erp_pr(apex, [["PR-83", "10", "RM-01", "10", "NOS", "2026-12-15", PLANT, "", ""]])
    key = apex.db.execute(
        text("select demand_key from material_requirement where source_doc_no = 'PR-83' and line_key = '10'")
    ).scalar_one()
    assert key == "erp_pr:PR-83:10"
    # a writer that names no key gets the derived one, so no row is ever without one
    apex.db.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, item_code, qty, unit, base_qty, "
            "need_by, location_code, import_id) select 'manual', 'MR-1', 'RM-02', 'RM-02', 1, 'NOS', 1, :d, :loc, id "
            "from demand_import limit 1"
        ),
        {"d": business_today(), "loc": PLANT},
    )
    assert (
        apex.db.execute(text("select demand_key from material_requirement where source_doc_no = 'MR-1'")).scalar_one()
        == "manual:MR-1:RM-02"
    )
    with pytest.raises(IntegrityError):
        apex.db.execute(
            text(
                "insert into material_requirement (source_kind, source_doc_no, line_key, demand_key, item_code, qty, unit, "
                "base_qty, need_by, location_code, import_id) select 'manual', 'X', '10', :k, 'RM-01', 1, 'NOS', 1, :d, "
                ":loc, id from demand_import limit 1"
            ),
            {"k": key, "d": business_today(), "loc": PLANT},
        )
    apex.db.rollback()


def test_a_service_or_a_non_stock_requirement_never_asks_the_store(apex: Apex) -> None:
    import_id = demand_sources.opening(apex.db, audit.SYSTEM, "a test entry", 2)
    for item, kind, status in (
        ("RM-01", "stock", "open"),
        ("SV-01", "service", "raised"),
        ("PMP-100", "non_stock", "raised"),
    ):
        demand_sources.record(
            apex.db,
            import_id=import_id,
            source_kind="manual",
            source_doc_no="MR-TEST-1",
            line_key=item,
            requirement_kind=kind,
            item_code=item,
            qty=D(3),
            unit="NOS",
            base_qty=D(3),
            need_by=business_today(),
            location_code=PLANT,
            status=status,
        )
    apex.db.commit()

    made = material.make_requests(apex.db)

    assert made, "the stock requirement is asked of the store"
    asked = set(apex.db.execute(text("select requirement_id from material_request_line")).scalars())
    stock_ids = set(
        apex.db.execute(
            text("select id from material_requirement where source_doc_no = 'MR-TEST-1' and requirement_kind = 'stock'")
        ).scalars()
    )
    assert asked == stock_ids  # and the service and non-stock lines are not on any material request


def test_a_restock_run_records_its_requirement_already_met_by_the_order(apex: Apex) -> None:
    _set_stock(apex, "SP-01", "0")

    result = replenishment.run(apex.db, as_of=business_today(), submit=False)

    assert result.requests, "the item at its reorder point is bought"
    req = apex.db.execute(
        text(
            "select requirement_kind, status, source_doc_no, demand_key, item_code from material_requirement "
            "where source_kind = 'replenishment'"
        )
    ).one()
    assert (req.requirement_kind, req.status, req.item_code) == ("replenishment", "raised", "SP-01")
    assert req.source_doc_no == result.requests[0].no and req.demand_key == f"replenishment:{req.source_doc_no}:SP-01"
    # nothing of it is asked of the store: the order is what meets it
    assert (
        apex.db.execute(text("select count(*) from material_request_line where item_code = 'SP-01'")).scalar_one() == 0
    )
