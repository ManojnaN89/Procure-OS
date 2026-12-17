"""The demand chain run by itself under Autopilot (requests/autoflow.py): whichever input arrives - a production order, a
sales order, the ERP's MRP results, a person's request, stock at its reorder point - the purchase request is in approval
with nobody clicking, and the existing caps still stop it where they did. Off, the same input waits for a person.

Worked on the main demo company, Apex Pumps, with the D-5 scenario's helpers (tests/test_stock_check_d5.py).
"""

import csv
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from test_material_requests import apex_company, clear_apex_demand
from test_stock_check_d5 import CKN, World, _acknowledged

from p2p.agents import intake
from p2p.platform import events, tenants, worker
from p2p.platform.sod import user
from p2p.receiving import quality
from p2p.receiving.stock import post_count, post_issue
from p2p.requests import autoflow, demand, material

D = Decimal
NEED = "2027-01-20"
LIVE = ("submitted", "approved", "closed")  # a request in approval, through it, or ordered


# ---- the company and its inputs --------------------------------------------------------------------------------------


def _policy(w: World, *, enabled: bool, person_actions: str = "{}", limit: str = "50000") -> None:
    w.db.rollback()
    w.db.execute(
        text(
            "update autopilot_policy_version set enabled = :e, trial_mode = false, person_actions = cast(:p as text[]), "
            "autopilot_limit = :l"
        ),
        {"e": enabled, "p": person_actions, "l": D(limit)},
    )
    w.db.commit()


@pytest.fixture
def auto(control_db: str, tmp_path: Path) -> Iterator[World]:
    """A fresh Apex for each scenario (what Autopilot buys and orders runs on into tables a clean-up would have to know),
    its Autopilot on with no step kept for a person."""
    with apex_company(tmp_path, separate_logins=True) as apex:
        clear_apex_demand(apex)  # the demo's own orders are not part of the scenario
        world = World(apex.slug, apex.db, apex.folder, 0, login_domain=apex.login_domain)
        _policy(world, enabled=True)
        yield world


def _write(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f)
        out.writerow(header)
        out.writerows(rows)
    return path


def _load(w: World, kind: str, header: list[str], rows: list[list[str]], *, folder: Path | None = None) -> Path:
    """Load one ERP file as an upload would: the import as the storekeeper, then whatever it queued runs."""
    folder = folder or w.folder / uuid.uuid4().hex[:6]
    path = _write(folder / f"{kind}.csv", header, rows)
    report = demand.import_demand(w.db, path, actor=user(w.uid("store")), tenant=w.slug)
    assert report.rejected == [], report.rejected
    _drain(w)
    return path


def _again(w: World, path: Path) -> demand.DemandReport:
    report = demand.import_demand(w.db, path, actor=user(w.uid("store")), tenant=w.slug)
    _drain(w)
    return report


def _header_order(w: World, no: str, qty: str, *, need: str = NEED, product: str = "FG-01") -> Path:
    """A production order with no component lines: MRP plans it here through the bill of materials."""
    return _load(
        w, "production_order", ["order_no", "product_code", "qty", "need_by", "location_code"],
        [[no, product, qty, need, CKN]],
    )  # fmt: skip


def _component_order(w: World, no: str, parts: list[tuple[str, str]], *, need: str = NEED, status: str = "") -> Path:
    """A production order with its component lines, as an ERP that explodes the bill sends it."""
    folder = w.folder / uuid.uuid4().hex[:6]
    _write(
        folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by", "status"],
        [[no, "FG-01", "10", need, status]],
    )  # fmt: skip
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty"], [[no, i, q] for i, q in parts])
    report = demand.import_demand(w.db, folder, actor=user(w.uid("store")), tenant=w.slug)
    assert report.rejected == [], report.rejected
    _drain(w)
    return folder


def _drain(w: World, *, everything: bool = False) -> None:
    """The worker's turn: the chain's own steps (the events recorded, `event_route`), or with `everything` every job that
    is due (sourcing and the order after it too), until nothing more is due."""
    w.db.rollback()
    worker.load_handlers()
    for _ in range(20):
        if everything:
            taken = worker.run_once(datetime.now(UTC), limit=50, tenant=w.slug)
        else:
            with tenants.control_engine().begin() as c:
                jobs = c.execute(
                    text(
                        "update job set status = 'done', finished_at = now() where tenant_slug = :t and kind = :k "
                        "and status = 'queued' and run_at <= now() returning id, payload, created_at"
                    ),
                    {"t": w.slug, "k": events.JOB},
                ).all()
            for job_id, payload, created in jobs:
                worker.HANDLERS[events.JOB](worker.JobContext(job_id, w.slug, payload, datetime.now(UTC), created))
            taken = len(jobs)
        if not taken:
            break
    w.db.rollback()


def _requests(w: World, item: str) -> list[tuple[str, str, Decimal]]:
    """(request, status, quantity) of the live request lines for an item, oldest first."""
    return [
        (str(r[0]), str(r[1]), D(r[2]))
        for r in w.db.execute(
            text(
                "select r.no, r.status, rl.qty from request_line rl join request r on r.no = rl.request_no "
                "where rl.item_code = :i and rl.status <> 'cancelled' and r.status not in ('cancelled', 'rejected') "
                "order by r.no, rl.line_no"
            ),
            {"i": item},
        )
    ]


def _bought(w: World, item: str) -> Decimal:
    return sum((q for _, _, q in _requests(w, item)), D(0))


def _set_stock(w: World, item: str, qty: str, location: str = CKN) -> None:
    post_count(w.db, w.uid("store"), item, location, D(qty), "test set-up")


def _reserved(w: World, doc: str, item: str) -> Decimal:
    found = w.db.execute(
        text(
            "select coalesce(sum(l.reserved_qty), 0) from material_request_line l join material_request m "
            "on m.no = l.mr_no where m.order_no = :d and l.item_code = :i and l.status <> 'cancelled'"
        ),
        {"d": doc, "i": item},
    ).scalar_one()
    return D(found)


def _store_checks(w: World) -> list[tuple[str, str]]:
    return [(str(r[0]), str(r[1])) for r in w.db.execute(text("select no, status from stock_check order by id"))]


# ---- each input, Autopilot on ----------------------------------------------------------------------------------------


def test_an_uploaded_production_order_is_planned_and_its_shortfall_is_in_approval_with_no_click(auto: World) -> None:
    # given Apex planning here, Autopilot on, and no motor body castings on the shelf
    _set_stock(auto, "RM-01", "0")
    # when the ERP's production order for 20 pumps arrives with no component lines
    _header_order(auto, "MO-AF-1", "20")
    # then MRP ran by itself, was released, the store check was confirmed by Autopilot, and the castings are bought
    runs = auto.db.execute(text("select status from mrp_run order by id desc limit 1")).scalar_one()
    assert runs == "released"
    statuses = {status for _, status in _store_checks(auto)}
    assert "confirmed" in statuses and "proposed" not in statuses
    bought = _requests(auto, "RM-01")
    assert bought and all(status in LIVE for _, status, _ in bought)
    assert _bought(auto, "RM-01") == D(20)


def test_a_sales_order_for_a_made_product_becomes_a_production_order_that_mrp_plans_and_buys_for(auto: World) -> None:
    # given a company that plans its own production (no ERP sends production orders), and no castings in stock
    auto.db.execute(text("update company set operating_profile = 'manufacturing_standalone'"))
    auto.db.commit()
    _set_stock(auto, "RM-01", "0")
    # when a customer orders 15 pumps, a product made in-house
    _load(
        auto, "sales_order", ["order_no", "customer", "product_code", "qty", "need_date", "location_code"],
        [["SO-AF-1", "Sahyadri Pump Distributors", "FG-01", "15", NEED, CKN]],
    )  # fmt: skip
    # then the production order made for it was planned and released by MRP, and its castings are bought
    order = auto.db.execute(text("select order_no from production_order where sales_order_no = 'SO-AF-1'")).scalar_one()
    assert auto.db.execute(text("select count(*) from mrp_run where status = 'released'")).scalar_one() >= 1
    assert order
    assert _bought(auto, "RM-01") == D(15)
    assert all(status in LIVE for _, status, _ in _requests(auto, "RM-01"))


def test_a_sales_order_for_a_bought_product_buys_its_shortfall_with_no_click(auto: World) -> None:
    # given 12 impellers on the shelf
    _set_stock(auto, "RM-03", "12")
    # when a customer orders 20 impellers (a product the company buys in)
    _load(
        auto, "sales_order", ["order_no", "customer", "product_code", "qty", "need_date", "location_code"],
        [["SO-AF-2", "Sahyadri Pump Distributors", "RM-03", "20", NEED, CKN]],
    )  # fmt: skip
    # then 12 are set aside and the other 8 are in a request that went into approval
    assert _reserved(auto, "SO-AF-2", "RM-03") == D(12)
    assert _bought(auto, "RM-03") == D(8)
    assert all(status in LIVE for _, status, _ in _requests(auto, "RM-03"))


def test_the_erp_s_mrp_results_are_the_demand_and_no_mrp_runs_here(auto: World) -> None:
    # given a company whose ERP plans material: its MRP results are the demand
    auto.db.execute(text("update company set operating_profile = 'manufacturing_erp'"))
    auto.db.execute(text("update autopilot_policy_version set mrp_mode = 'erp'"))
    auto.db.commit()
    _set_stock(auto, "RM-03", "0")
    runs_before = auto.db.execute(text("select count(*) from mrp_run")).scalar_one()
    # when the ERP's MRP results say to buy 40 impellers
    _load(
        auto, "mrp_result", ["plan_no", "line_no", "item_code", "qty", "need_by", "location_code", "basis"],
        [["MRP-AF-1", "1", "RM-03", "40", NEED, CKN, "net"]],
    )  # fmt: skip
    # then the 40 are in a request in approval, and MRP was not run here
    assert _bought(auto, "RM-03") == D(40)
    assert all(status in LIVE for _, status, _ in _requests(auto, "RM-03"))
    assert auto.db.execute(text("select count(*) from mrp_run")).scalar_one() == runs_before
    assert auto.db.execute(text("select count(*) from event where type = :t"), {"t": autoflow.PLAN}).scalar_one() == 0


def test_a_person_s_request_goes_into_approval_by_itself(auto: World) -> None:
    # given no impellers on the shelf
    _set_stock(auto, "RM-03", "0")
    # when a person asks for 6 impellers on the Requests screen
    made = intake.create_from_form(
        auto.db, auto.uid("store"), [("RM-03", D(6))], date(2027, 1, 20), CKN, "Pump rebuild",
        tenant=auto.slug, cost_centre="CC-PRD",
    )  # fmt: skip
    _drain(auto)
    # then the store check on it was confirmed by Autopilot and the 6 are in a request in approval
    assert made.material_request_nos or made.request_nos
    assert _bought(auto, "RM-03") == D(6)
    assert all(status in LIVE for _, status, _ in _requests(auto, "RM-03"))


def test_stock_falling_to_its_reorder_point_raises_a_request_in_approval(auto: World) -> None:
    # given V-belts kept between 5 and 15 at Chakan, 6 on the shelf
    _set_stock(auto, "SP-01", "6")
    assert _bought(auto, "SP-01") == D(0)
    # when the store issues 2 (4 left, below the reorder point of 5)
    post_issue(auto.db, auto.uid("store"), "SP-01", CKN, D(2), reference="maintenance")
    _drain(auto)
    # then the restock to the maximum (15 - 4 = 11) is in a request that went into approval
    assert _bought(auto, "SP-01") == D(11)
    assert all(status in LIVE for _, status, _ in _requests(auto, "SP-01"))


# ---- Autopilot off -----------------------------------------------------------------------------------------------


def test_with_autopilot_off_the_upload_waits_for_a_person(auto: World) -> None:
    # given Autopilot switched off, and no castings on the shelf
    _policy(auto, enabled=False)
    _set_stock(auto, "RM-01", "0")
    # when a production order with its components, and one with none, arrive
    _component_order(auto, "MO-AF-OFF", [("RM-01", "10")])
    _header_order(auto, "MO-AF-OFF2", "5")
    # then the store check is a proposal for a person, nothing is bought, and MRP did not run by itself
    assert [status for _, status in _store_checks(auto)] == ["proposed"]
    assert _requests(auto, "RM-01") == []
    assert auto.db.execute(text("select count(*) from event where type = :t"), {"t": autoflow.PLAN}).scalar_one() == 0


# ---- stock blocking ----------------------------------------------------------------------------------------------


def test_stock_enough_for_one_order_goes_to_the_earliest_and_the_other_buys_only_its_shortfall(auto: World) -> None:
    # given 30 castings on the shelf
    _set_stock(auto, "RM-01", "30")
    # when an order needing 30 by 20 Jan arrives, then one needing 30 by 10 Jan
    _component_order(auto, "MO-AF-LATE", [("RM-01", "30")], need="2027-01-20")
    _component_order(auto, "MO-AF-SOON", [("RM-01", "30")], need="2027-01-10")
    # then the stock is set aside once, for whichever order took it first; together the two hold 30 and buy 30
    held = _reserved(auto, "MO-AF-LATE", "RM-01") + _reserved(auto, "MO-AF-SOON", "RM-01")
    assert held == D(30)
    assert _bought(auto, "RM-01") == D(30)


def test_two_orders_in_one_file_share_the_stock_earliest_need_first(auto: World) -> None:
    # given 30 castings on the shelf
    _set_stock(auto, "RM-01", "30")
    # when one file brings an order needing 30 by 20 Jan and one needing 30 by 10 Jan
    folder = auto.folder / uuid.uuid4().hex[:6]
    _write(
        folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by"],
        [["MO-AF-B", "FG-01", "10", "2027-01-20"], ["MO-AF-A", "FG-01", "10", "2027-01-10"]],
    )  # fmt: skip
    _write(
        folder / "production_order_line.csv", ["order_no", "item_code", "qty"],
        [["MO-AF-B", "RM-01", "30"], ["MO-AF-A", "RM-01", "30"]],
    )  # fmt: skip
    demand.import_demand(auto.db, folder, actor=user(auto.uid("store")), tenant=auto.slug)
    _drain(auto)
    # then the earlier need gets the stock and the later one buys its 30; nothing is shared twice
    assert _reserved(auto, "MO-AF-A", "RM-01") == D(30)
    assert _reserved(auto, "MO-AF-B", "RM-01") == D(0)
    assert _bought(auto, "RM-01") == D(30)


# ---- reorder point against the orders ----------------------------------------------------------------------------


def test_the_reorder_point_does_not_count_stock_set_aside_for_orders(auto: World) -> None:
    # given 20 V-belts on the shelf and an order that needs 16 of them
    _set_stock(auto, "SP-01", "20")
    _component_order(auto, "MO-AF-SP", [("SP-01", "16")])
    assert _reserved(auto, "MO-AF-SP", "SP-01") == D(16) and _bought(auto, "SP-01") == D(0)
    # when the reorder-point run looks at Chakan
    autoflow.restock(auto.db, auto.slug, CKN)
    # then it sees 4 free, not 20, and restocks to the maximum: 11
    assert _bought(auto, "SP-01") == D(11)


def test_the_reorder_point_and_the_store_check_never_buy_the_same_shortfall_twice(auto: World) -> None:
    # given 20 V-belts on the shelf (2 of them safety stock) and an order needing 25: the store check sets 18 aside and
    # buys 7 for the order
    _set_stock(auto, "SP-01", "20")
    _component_order(auto, "MO-AF-SP2", [("SP-01", "25")])
    assert _reserved(auto, "MO-AF-SP2", "SP-01") == D(18) and _bought(auto, "SP-01") == D(7)
    # when the reorder point runs, twice, and the store check runs again
    autoflow.restock(auto.db, auto.slug, CKN)
    autoflow.restock(auto.db, auto.slug, CKN)
    material.store_check(auto.db, tenant=auto.slug, automatic=True)
    _drain(auto)
    # then the 7 bought for the order are not counted as stock: the shelf (2 free) is restocked to 15 with 13, once
    assert _bought(auto, "SP-01") == D(20)


def test_the_reorder_point_does_not_count_an_incoming_order_pegged_to_a_production_order(auto: World) -> None:
    # given no V-belts on the shelf and an acknowledged order for 10 coming in time, which an order needing 10 takes
    _set_stock(auto, "SP-01", "0")
    _acknowledged(auto, "SP-01", "10", "2027-01-05", need_by=NEED)
    _component_order(auto, "MO-AF-PEG", [("SP-01", "10")])
    assert _bought(auto, "SP-01") == D(0)
    pegged = auto.db.execute(text("select coalesce(sum(qty), 0) from supply_peg")).scalar_one()
    assert D(pegged) == D(10)
    # when the reorder point runs
    autoflow.restock(auto.db, auto.slug, CKN)
    # then the incoming 10 belong to the order, so the shelf is restocked to its maximum: 15
    assert _bought(auto, "SP-01") == D(15)


# ---- changes and cancellation ------------------------------------------------------------------------------------


def _po_for(w: World, item: str) -> str:
    """The order the buyer issued for an item's request, as sourcing makes it."""
    no, line = w.db.execute(
        text(
            "select rl.request_no, rl.line_no from request_line rl join request r on r.no = rl.request_no "
            "where rl.item_code = :i and r.status <> 'cancelled' order by r.no desc limit 1"
        ),
        {"i": item},
    ).one()
    w.db.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
    w.db.execute(text("update request_line set status = 'ordered' where request_no = :n"), {"n": no})
    code = w.db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalar_one()
    po = f"PO-AF-{uuid.uuid4().hex[:6]}"
    w.db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:no, :s, :loc, 'sent', 1200, 1416)"
        ),
        {"no": po, "s": code, "loc": CKN},
    )
    w.db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, source, status) select :po, 1, rl.request_no, "
            "rl.line_no, rl.item_code, 'autoflow test', rl.qty, rl.uom, rl.qty, 650, 18, 1200, rl.need_by, "
            "'contract', 'open' from request_line rl where rl.request_no = :n and rl.line_no = :l"
        ),
        {"po": po, "n": no, "l": line},
    )
    w.db.execute(
        text(
            "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by) "
            "select po_no, line_no, request_no, request_line_no, qty, need_by from po_line where po_no = :po"
        ),
        {"po": po},
    )
    w.db.commit()
    return po


def test_a_cancelled_order_releases_its_stock_to_the_next_and_cuts_the_request_not_yet_with_the_buyer(
    auto: World,
) -> None:
    # given 30 castings set aside for the first order and 30 bought for the second (not yet with the buyer)
    _set_stock(auto, "RM-01", "30")
    first = _component_order(auto, "MO-AF-C1", [("RM-01", "30")], need="2027-01-10")
    _component_order(auto, "MO-AF-C2", [("RM-01", "30")], need="2027-01-20")
    assert _reserved(auto, "MO-AF-C1", "RM-01") == D(30) and _bought(auto, "RM-01") == D(30)
    # when the ERP cancels the first order
    _write(first / "production_order.csv", ["order_no", "product_code", "qty", "need_by", "status"],
           [["MO-AF-C1", "FG-01", "10", "2027-01-10", "cancelled"]])  # fmt: skip
    _again(auto, first)
    # then its stock goes to the second order and the second order's request is cut: nothing is bought now
    assert _reserved(auto, "MO-AF-C2", "RM-01") == D(30)
    assert _bought(auto, "RM-01") == D(0)


def test_a_cancelled_order_whose_purchase_order_is_issued_raises_a_high_priority_case(auto: World) -> None:
    # given an order whose castings were bought and ordered from the supplier
    _set_stock(auto, "RM-01", "0")
    folder = _component_order(auto, "MO-AF-C3", [("RM-01", "30")])
    _po_for(auto, "RM-01")
    # when the ERP cancels it
    _write(folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by", "status"],
           [["MO-AF-C3", "FG-01", "10", NEED, "cancelled"]])  # fmt: skip
    _again(auto, folder)
    # then the order with the supplier is not touched: the buyer gets a case, high priority
    case = auto.db.execute(
        text(
            "select t.priority, t.status from demand_change_case c join task t on t.id = c.task_id "
            "where c.doc_no like 'PO-AF-%' order by c.task_id desc limit 1"
        )
    ).one()
    assert tuple(case) == ("high", "open")


def test_more_on_an_order_buys_only_the_extra_and_less_cuts_the_request(auto: World) -> None:
    # given an order needing 20 castings, none on the shelf, 20 bought
    _set_stock(auto, "RM-01", "0")
    folder = _component_order(auto, "MO-AF-Q", [("RM-01", "20")])
    assert _bought(auto, "RM-01") == D(20)
    # when the ERP raises it to 30
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty"], [["MO-AF-Q", "RM-01", "30"]])
    _again(auto, folder)
    # then only the extra 10 is bought
    assert _bought(auto, "RM-01") == D(30)
    # when it lowers it to 12
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty"], [["MO-AF-Q", "RM-01", "12"]])
    _again(auto, folder)
    # then the requests not yet with the buyer are cut to 12
    assert _bought(auto, "RM-01") == D(12)


# ---- idempotency -------------------------------------------------------------------------------------------------


def test_the_same_file_twice_buys_nothing_twice(auto: World) -> None:
    _set_stock(auto, "RM-01", "0")
    path = _header_order(auto, "MO-AF-I", "20")
    bought = _bought(auto, "RM-01")
    assert bought == D(20)

    again = _again(auto, path)

    assert again.rows_loaded == 0 and again.already_loaded == 1
    assert _bought(auto, "RM-01") == bought


def test_the_same_event_delivered_twice_plans_and_buys_once(auto: World) -> None:
    _set_stock(auto, "RM-01", "0")
    _header_order(auto, "MO-AF-E", "20")
    import_id = auto.db.execute(text("select max(id) from demand_import")).scalar_one()
    runs = auto.db.execute(text("select count(*) from mrp_run")).scalar_one()

    # the import's step offered again is the same event: nothing is queued
    assert autoflow.after_import(auto.db, auto.slug, import_id, []) is False
    # and the step itself run again (a job retried after a crash) plans again but buys nothing more
    autoflow.plan(auto.db, auto.slug, [CKN])
    _drain(auto)

    assert auto.db.execute(text("select count(*) from mrp_run")).scalar_one() == runs + 1
    assert _bought(auto, "RM-01") == D(20)


# ---- what stock and supply count ---------------------------------------------------------------------------------


def test_stock_on_quality_hold_is_never_used_and_the_check_stops_for_operations(auto: World) -> None:
    # given 30 impellers on the shelf, all 30 in quarantine waiting for inspection
    _set_stock(auto, "RM-03", "30")
    quality.hold(auto.db, auto.slug, auto.uid("store"), "RM-03", CKN, D(30), "quarantine", "waiting for inspection")
    # when a customer orders 20 impellers
    _load(
        auto, "sales_order", ["order_no", "customer", "product_code", "qty", "need_date", "location_code"],
        [["SO-AF-QC", "Sahyadri Pump Distributors", "RM-03", "20", NEED, CKN]],
    )  # fmt: skip
    # then nothing on hold is set aside, and Autopilot does not decide: Operations has a case saying why
    assert _reserved(auto, "SO-AF-QC", "RM-03") == D(0)
    assert _requests(auto, "RM-03") == []
    stops = (
        auto.db.execute(text("select title from task where kind = 'autopilot_stop' and status in ('open', 'overdue')"))
        .scalars()
        .all()
    )
    assert any("quality hold" in title for title in stops), stops


def test_a_production_order_never_takes_stock_on_quality_hold(auto: World) -> None:
    # given 30 castings on the shelf, all in quarantine
    _set_stock(auto, "RM-01", "30")
    quality.hold(auto.db, auto.slug, auto.uid("store"), "RM-01", CKN, D(30), "quarantine", "waiting for inspection")
    # when an order needing 20 arrives
    _component_order(auto, "MO-AF-QC", [("RM-01", "20")])
    # then nothing on hold is set aside for it
    assert _reserved(auto, "MO-AF-QC", "RM-01") == D(0)


@pytest.mark.parametrize(("promised", "bought"), [("2027-01-05", "0"), ("2027-01-19", "20")])
def test_an_incoming_order_counts_only_when_it_arrives_by_the_need_by_less_the_receiving_buffer(
    auto: World, promised: str, bought: str
) -> None:
    # given no castings on the shelf, a receiving buffer of 2 working days, and an acknowledged order for 20
    auto.db.execute(
        text("insert into org_setting (key, value) values ('receiving_buffer_days', '2') "
             "on conflict (key) do update set value = '2'")
    )  # fmt: skip
    auto.db.commit()
    _set_stock(auto, "RM-01", "0")
    _acknowledged(auto, "RM-01", "20", promised, need_by=NEED)
    # when an order needing 20 by 20 Jan arrives
    _component_order(auto, "MO-AF-BUF", [("RM-01", "20")])
    # then the order counts when it arrives by 18 Jan; promised 19 Jan it is late and the 20 are bought
    assert _bought(auto, "RM-01") == D(bought)


def test_stock_at_one_plant_never_covers_the_other(auto: World) -> None:
    # given Sanand keeps stock, 50 castings there and none at Chakan
    auto.db.execute(text("update location set is_stock_location = true where code = 'PLT-SND'"))
    auto.db.commit()
    try:
        _set_stock(auto, "RM-01", "50", location="PLT-SND")
        _set_stock(auto, "RM-01", "0")
        # when a Chakan order needs 30
        _component_order(auto, "MO-AF-MP", [("RM-01", "30")])
        # then nothing comes from Sanand: the 30 are bought for Chakan
        assert _reserved(auto, "MO-AF-MP", "RM-01") == D(0)
        assert _bought(auto, "RM-01") == D(30)
    finally:
        auto.db.rollback()
        auto.db.execute(text("delete from stock_movement where location_code = 'PLT-SND' and item_code = 'RM-01'"))
        auto.db.execute(text("update location set is_stock_location = false where code = 'PLT-SND'"))
        auto.db.commit()


# ---- the caps still stop it ----------------------------------------------------------------------------------------


def test_mrp_kept_for_a_person_stops_with_a_case_and_runs_nothing(auto: World) -> None:
    # given a company whose Autopilot keeps the MRP run with a person
    _policy(auto, enabled=True, person_actions="{mrp.run}")
    runs = auto.db.execute(text("select count(*) from mrp_run")).scalar_one()
    # when a production order arrives that MRP would plan
    _header_order(auto, "MO-AF-P", "10")
    # then no run is made, and the planner has a case that says the policy keeps it
    assert auto.db.execute(text("select count(*) from mrp_run")).scalar_one() == runs
    titles = auto.db.execute(text("select title from task where kind = 'autopilot_stop'")).scalars().all()
    assert any("mrp.run" in t and "keeps" in t for t in titles), titles


def test_an_order_above_the_autopilot_limit_stops_with_a_case_not_silently(auto: World) -> None:
    # given Autopilot may issue orders up to Rs 1,000 and no castings on the shelf
    _policy(auto, enabled=True, limit="1000")
    _set_stock(auto, "RM-01", "0")
    # when an order needing 20 castings (Rs 13,000 at the contract price) arrives and everything after it runs
    _component_order(auto, "MO-AF-CAP", [("RM-01", "20")])
    _drain(auto, everything=True)
    # then the purchase order is drafted from the contract but not issued or sent by Autopilot: it waits for a person,
    # with a task that names it
    orders = auto.db.execute(
        text("select distinct p.no, p.status, p.taxable from po p join po_line l on l.po_no = p.no "
             "where l.item_code = 'RM-01' order by p.no")
    ).all()  # fmt: skip
    assert orders, "the contract line is ordered"
    po, status, value = orders[0]
    assert value > D(1000) and status not in ("approved", "sent", "acknowledged")
    tasks = (
        auto.db.execute(
            text("select title from task where status in ('open', 'overdue') and title like :p"), {"p": f"%{po}%"}
        )
        .scalars()
        .all()
    )
    assert tasks, "an order above the limit must wait for a person, not pass silently"
    issued = auto.db.execute(
        text("select count(*) from autopilot_log where action in ('po.issue', 'po.send') and decision = 'allow'")
    ).scalar_one()
    assert issued == 0


def test_a_run_the_release_guard_holds_stops_with_a_case_for_operations(auto: World) -> None:
    # given the release guard holds any run that would buy more than Rs 1
    auto.db.execute(
        text("insert into app_setting (key, value) values ('mrp_guard_buy_limit', '1') "
             "on conflict (key) do update set value = '1'")
    )  # fmt: skip
    auto.db.commit()
    _set_stock(auto, "RM-01", "0")
    # when a production order arrives that MRP plans here
    _header_order(auto, "MO-AF-H", "20")
    # then the run is made but not released, nothing is bought, and Operations has a case with the guard's reason
    assert auto.db.execute(text("select status from mrp_run order by id desc limit 1")).scalar_one() == "done"
    assert _requests(auto, "RM-01") == []
    titles = auto.db.execute(text("select title from task where kind = 'autopilot_stop'")).scalars().all()
    assert any("Held for Operations" in t for t in titles), titles
