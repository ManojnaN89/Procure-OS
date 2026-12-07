"""The Plan tracker shows where each open production order stands, part by part: its status (not planned, at risk, late,
on track), the bar of its bought parts, the next step with who does it, and for one order the trail and its parts grouped
by stage. Read only: nothing here writes to the plan."""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock

from fastapi.testclient import TestClient
from sqlalchemy import text
from test_material_requests import Apex, apex, company  # noqa: F401 - fixtures
from test_plan_tracker import _id, _plan

from p2p.formulas.material import Part as Supply
from p2p.main import app
from p2p.platform import plan_order, plan_progress
from p2p.platform.sod import user
from p2p.requests import stock_check
from p2p.requests.supply_dates import LineCover

client = TestClient(app)


def _bare_order(apex: Apex, no: str) -> None:
    """A production order from the ERP with no component lines and no MRP run yet."""
    import_id = apex.db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) "
            "values ('test', '[]'::jsonb, 1, 0, 0) returning id"
        )
    ).scalar_one()
    apex.db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "values (:n, 'FG-01', 5, '2026-12-20', 'PLT-CKN', 'open', :i)"
        ),
        {"n": no, "i": import_id},
    )
    apex.db.commit()


def test_an_order_with_no_released_mrp_run_is_not_planned(apex: Apex) -> None:
    # given an open production order that no MRP run has planned
    apex.db.execute(text("delete from mrp_line"))
    apex.db.execute(text("delete from mrp_run"))
    _bare_order(apex, "MO-BARE")

    # when the tracker is read
    (row,) = plan_progress.orders(apex.db, plan_no="MO-BARE", today=date(2026, 12, 1))

    # then it is not planned, with no bought parts, and the planner is asked to run MRP for the plant
    assert row["status"] == "not_planned" and row["status_label"] == "Not planned"
    assert row["bar"]["total"] == 0
    assert row["next_step"]["action"] == "run MRP for Chakan"
    assert row["next_step"]["href"] == "#/mrp"
    assert plan_progress.cards([row])["not_planned"]["value"] == 1

    # and a run made but not released yet asks for its release instead
    run_id = apex.db.execute(
        text("insert into mrp_run (no, status, parameters) values ('MRP-DRAFT', 'done', '{}'::jsonb) returning id")
    ).scalar_one()
    apex.db.execute(
        text(
            "insert into mrp_line (run_id, line_no, item_code, level, make_or_buy, pegged_order_no, need_date, gross, "
            "net, planned_qty, uom) values (:r, 1, 'FG-01', 0, 'make', 'MO-BARE', '2026-12-20', 5, 5, 5, 'nos')"
        ),
        {"r": run_id},
    )
    (row,) = plan_progress.orders(apex.db, plan_no="MO-BARE", today=date(2026, 12, 1))
    assert row["status"] == "not_planned"
    assert row["next_step"]["action"] == "release the Chakan MRP run"
    assert row["next_step"]["href"] == "#/mrp/MRP-DRAFT"
    apex.db.rollback()


def test_a_part_past_its_order_by_date_puts_the_order_at_risk(apex: Apex) -> None:
    # given a plan line whose released run says RM-06 must be ordered by 28 Nov, and nothing is ordered yet
    _plan(apex)

    # when the tracker is read on 1 Dec, then the order is at risk because of that part
    (row,) = plan_progress.orders(apex.db, plan_no="PRO-CKN-2627-00001", today=date(2026, 12, 1))
    assert row["status"] == "at_risk"
    assert "order by 28 Nov has passed" in row["status_reason"]
    parts = {p["item_code"]: p for g in row["groups"] for p in g["parts"]}
    assert parts["RM-06"]["overdue"] is True and parts["RM-06"]["order_by"] == "2026-11-28"

    # and on 27 Nov, the day before, the same order is on track
    (before,) = plan_progress.orders(apex.db, plan_no="PRO-CKN-2627-00001", today=date(2026, 11, 27))
    assert before["status"] == "on_track"


def test_one_order_has_the_trail_its_parts_by_stage_and_who_acts_next(apex: Apex) -> None:
    # given a plan line whose store check waits for the storekeeper
    plan = _plan(apex)

    (row,) = plan_progress.orders(apex.db, plan_no="PRO-CKN-2627-00001", today=date(2026, 11, 27))

    # then every bought part waits on the stock check, and the storekeeper confirms it next
    assert row["bar"] == {"total": 5, "done": 0, "ordered": 0, "quoting": 0, "not_started": 5}
    assert (
        row["next_step"]["who"] == "Store"
    )  # nobody holds the Store role in the four-role Apex, so the screen says the role
    assert row["next_step"]["action"] == "confirm the stock check"
    assert row["next_step"]["href"] == f"#/store-check/{plan['check_no']}"
    not_started = next(g for g in row["groups"] if g["key"] == "not_started")
    assert {p["stage"] for p in not_started["parts"]} == {"Stock check to confirm"}
    # the trail: loaded and MRP done, the request is the current step, the rest to come
    assert [s["name"] for s in row["trail"]] == [
        "Order loaded",
        "MRP run",
        "Request approved",
        "Buying",
        "Goods received",
        "Quality check",
        "Accepted into stock",
        "Ready to build",
    ]
    assert [s["done"] for s in row["trail"]] == [True, True, False, False, False, False, False, False]
    assert row["trail"][5]["lines"] == ["Not started"]  # nothing has come in to check yet
    assert row["trail"][1]["no"] == plan["run_no"]


def test_the_plan_read_carries_the_progress_and_the_cards(apex: Apex) -> None:
    _plan(apex)
    headers = apex.headers("store", "Store")

    body = client.get("/api/trace/plan", headers=headers).json()

    (line,) = body["lines"]
    assert line["stage"] == "check"  # the fields the strips and dashboards read are kept
    assert line["progress"]["plan_no"] == "PRO-CKN-2627-00001" and line["progress"]["plant"] == "Chakan"
    assert "groups" not in line["progress"]  # the parts come with one order only
    assert body["cards"]["open"]["value"] == 1
    assert body["cards_by_plant"]["PLT-CKN"]["open"]["value"] == 1

    one = client.get("/api/trace/plan?plan_no=PRO-CKN-2627-00001", headers=headers).json()
    assert len(one["lines"][0]["progress"]["trail"]) == 8


def test_given_a_confirmed_check_when_stores_opens_an_order_then_it_gets_status_only(
    apex: Apex,
) -> None:
    plan = _plan(apex)
    check_id = _id(apex, plan["check_no"])
    (request_no,) = stock_check.confirm(apex.db, user(apex.uid("store")), check_id, tenant=apex.slug)["requests"]
    headers = apex.headers("store", "Store")

    response = client.get("/api/trace/plan?plan_no=PRO-CKN-2627-00001", headers=headers)

    assert response.status_code == 200
    detail = response.json()["lines"][0]["progress"]["detail"]
    assert detail["product_code"] == "FG-01" and detail["mrp_no"] == plan["run_no"]
    assert detail["imported_at"] and "start_date" not in detail
    assert [step["name"] for step in detail["trail"]] == [
        "Imported",
        "MRP run",
        "Released",
        "Store check",
        "Parts bought",
        "Parts received",
        "Ready to build",
    ]
    check = detail["trail"][3]
    assert check["done"] and check["at"] and check["who"] == "Rahul Deshmukh"
    assert any(p["no"] == request_no and p["status"] == "Draft" for p in detail["purchases"])
    assert any(e.get("key") == "stock_check.confirm" for e in detail["events"])
    assert all(
        {"amount", "unit_price", "price", "quotes", "budget"}.isdisjoint(document) for document in detail["purchases"]
    )


def test_given_split_orders_when_the_balance_is_late_then_the_part_uses_the_second_date() -> None:
    need = date(2026, 12, 5)
    early, late = date(2026, 12, 3), date(2026, 12, 7)
    cover = LineCover(need, 0)
    orders = []
    for number, arrival in (("PO-1", early), ("PO-2", late)):
        cover.parts.append(Supply(Decimal(3), arrival, {"doc_type": "po", "doc_no": number, "line_no": 1}))
        orders.append(
            {
                "no": number,
                "request_no": "REQ-1",
                "request_line_no": 1,
                "po_line_no": 1,
                "line_status": "open",
                "status": "acknowledged",
                "qty": Decimal(10),
                "received_qty": Decimal(0),
                "sent_at": early,
                "promised_date": arrival,
                "need_by": need,
                "uom": "nos",
                "supplier": "Apex Supply",
                "buyer": None,
            }
        )
    part = plan_progress.Part(
        "RM-1",
        "Casting",
        "nos",
        Decimal(8),
        Decimal(6),
        need,
        pos=orders,
        mr={"reserved_qty": Decimal(2), "issued_qty": Decimal(0), "mr_status": "open"},
    )

    row, purchases = plan_order._part(part, Decimal(10), [], cover, Mock(), early)

    assert row["stock"] == "10" and row["set_aside"] == "2"
    assert row["expected"] == "2026-12-07" and row["status"] == "2 days late"
    assert row["risk"] and row["bought"] and not row["ready"]
    assert [p["for_order"] for p in purchases] == ["3", "3"]
