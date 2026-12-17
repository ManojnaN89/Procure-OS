"""The shortage list: what a storekeeper confirmed the stock cannot cover, earliest need-by first, with the order it is
for and the draft purchase request it went into. Read only; one company never sees another's shortages."""

import uuid
from datetime import date
from decimal import Decimal
from typing import cast
from unittest.mock import Mock

from fastapi.testclient import TestClient
from sqlalchemy import text
from stock_check_support import confirm_all
from test_material_requests import MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures

from p2p.invoices.track import Reader
from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.requests import lifecycle, material, shortages

D = Decimal
client = TestClient(app)


def _confirmed(apex: Apex) -> None:
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    confirm_all(apex.db, tenant=apex.slug)


def _shortages(apex: Apex) -> list[dict[str, object]]:
    resp = client.get("/api/shortages", headers=apex.headers("store", "Store"))
    assert resp.status_code == 200
    return cast(list[dict[str, object]], resp.json())


def test_the_confirmed_short_lines_are_listed_with_their_order_and_request(apex: Apex) -> None:
    # given a production order whose store check a storekeeper confirmed
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)

    # when the shortage list is read
    rows = _shortages(apex)

    # then every line still short is there, with its order, need-by and the request it went into
    by_item = {str(r["item_code"]): r for r in rows}
    assert set(by_item) == {"RM-01", "RM-06", "RM-08", "PK-01"}  # RM-03 was covered from stock
    rm06 = by_item["RM-06"]
    assert rm06["order_no"] == "MO-1" and str(rm06["mr_no"]).startswith("MR-")
    assert rm06["source_kind"] == "production_order"
    assert rm06["item_name"] and rm06["uom"] == "NOS"
    assert (D(str(rm06["need_qty"])), D(str(rm06["from_stock"])), D(str(rm06["short_qty"]))) == (
        D(100),
        D(40),
        D(60),
    )
    assert rm06["need_by"] == "2026-12-05"
    line = (
        apex.db.execute(
            text(
                "select rl.cost_centre_code, rl.qty, r.status from request_line rl "
                "join request r on r.no = rl.request_no where rl.request_no = :n and rl.line_no = :l"
            ),
            {"n": rm06["request_no"], "l": rm06["request_line_no"]},
        )
        .mappings()
        .one()
    )
    assert rm06["cost_centre_code"] == line["cost_centre_code"] and line["cost_centre_code"]
    assert D(str(rm06["request_qty"])) == D(line["qty"])
    assert rm06["request_status"] == line["status"]
    assert [str(r["need_by"]) for r in rows] == sorted(str(r["need_by"]) for r in rows)


def test_the_list_is_earliest_need_by_first(apex: Apex) -> None:
    # given two orders short of the same item, the second needed the earlier
    _orders(apex, {"MO-1": ("2026-12-05", MO1), "MO-2": ("2026-11-20", [("RM-01", "20")])})
    _confirmed(apex)

    # when the list is read
    rows = _shortages(apex)

    # then the earlier need-by comes first
    assert rows[0]["order_no"] == "MO-2" and rows[0]["need_by"] == "2026-11-20"
    assert [str(r["need_by"]) for r in rows] == sorted(str(r["need_by"]) for r in rows)


def test_a_line_whose_request_was_cancelled_is_absent(apex: Apex) -> None:
    # given a confirmed check whose short lines went into one draft request
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)
    rows = _shortages(apex)
    (no,) = {str(r["request_no"]) for r in rows}
    gone = {str(r["item_code"]) for r in rows if r["request_no"] == no}

    # when the request is cancelled
    lifecycle.cancel(apex.db, apex.slug, no, apex.uid("buyer"), "not needed after all")

    # then its lines are no longer shortages, and nothing else changed
    left = _shortages(apex)
    assert all(r["request_no"] != no for r in left)
    assert not gone & {str(r["item_code"]) for r in left}


def test_a_requester_without_stock_view_is_refused(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)

    # the four-role demo has no requester-only login, so make one
    uid = users.create_user(apex.slug, f"requester.{apex.slug}@example.com", "correct horse battery", "Requester")
    headers = {"Authorization": f"Bearer {create_access_token(uid, apex.slug, 'Requester')}"}

    resp = client.get("/api/shortages", headers=headers)

    assert resp.status_code == 403
    assert client.get("/api/shortages?planning=true", headers=headers).status_code == 403


def test_operations_planning_lists_stock_cover_and_short_parts_without_commercial_details(apex: Apex) -> None:
    # given a production order with some components in stock and some to buy
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)

    # when Operations reads the planning list
    response = client.get("/api/shortages?planning=true", headers=apex.headers("store", "Store"))

    # then stock and purchasing show separately, the original feed stays unchanged, and prices are absent
    assert response.status_code == 200
    rows = {r["item_code"]: r for r in response.json()}
    assert set(rows) == {item for item, _ in MO1}
    covered = rows["RM-03"]
    assert covered["category"] == "stock" and Decimal(covered["short_qty"]) == 0
    assert covered["document_type"] == "check" and covered["document_no"] == covered["check_no"]
    assert covered["plant"] and covered["product_name"]
    short = rows["RM-06"]
    assert short["category"] == "buying" and short["document_type"] == "request"
    assert short["document_href"] == "" and Decimal(short["short_qty"]) == 60
    assert short["expected"] is None
    assert all(not {"price", "unit_price", "amount", "budget", "quotes"} & row.keys() for row in rows.values())
    assert "RM-03" not in {r["item_code"] for r in _shortages(apex)}


def test_a_split_purchase_shows_the_late_delivery_and_the_buyers_name() -> None:
    # given two ordered parts of one shortage, one late and one on time
    need = date(2026, 12, 7)
    late = date(2026, 12, 9)
    row = {
        "request_no": "REQ-001",
        "request_status": "approved",
        "short_qty": Decimal(30),
        "need_by": need,
        "rfq_buyer": None,
        "owner_name": None,
        "approver_name": None,
    }
    parts = [
        {"doc_type": "po", "doc_no": "PO-001", "asked": need},
        {"doc_type": "po", "doc_no": "PO-002", "asked": late},
        {"doc_type": "request", "doc_no": "REQ-001", "asked": date(2026, 12, 10)},
    ]
    orders = {"PO-001": ("sent", None), "PO-002": ("acknowledged", "BUYER-1")}
    reader = Mock(spec=Reader)
    reader.can_read.return_value = False

    # when purchasing cover is shown
    result = shortages._planning_stage(row, parts, orders, {"BUYER-1": ("Neha Kulkarni", None)}, reader)

    # then the recorded delivery, document and person identify the late supply
    assert result["category"] == "late" and result["late_days"] == 2
    assert result["expected"] == late and result["document_no"] == "PO-002"
    assert result["stage"] == "acknowledged"
    assert result["owner"] == "Neha Kulkarni" and result["owner_role"] == "Buyer"
    assert not result["document_href"]


def test_one_company_never_sees_another_s_shortages(apex: Apex) -> None:
    # given shortages in the first company
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)
    assert _shortages(apex)

    # when a person of a second company reads them
    other = "sh" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        uid = users.create_user(
            other, f"admin{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "Person", "Admin"
        )
        headers = {"Authorization": f"Bearer {create_access_token(uid, other, 'Admin')}"}
        resp = client.get("/api/shortages", headers=headers)

        # then there is nothing of the first company's
        assert resp.status_code == 200 and resp.json() == []
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def test_the_waiting_shortage_tile_counts_the_same_confirmed_parts_as_planning(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)
    apex.db.execute(
        text(
            "delete from material_request_buy b using material_request_line l "
            "where b.mr_line_id = l.id and l.item_code = 'RM-06'"
        )
    )
    apex.db.commit()

    headers = apex.headers("store", "Store")
    board = client.get("/api/workspace/board/operations", headers=headers).json()
    planning = client.get("/api/shortages?planning=true", headers=headers).json()
    tile = next(kpi for kpi in board["kpis"] if kpi["key"] == "shortages")
    waiting = [line for line in planning if line["category"] == "none"]

    assert any(line["item_code"] == "RM-06" for line in waiting)
    assert int(tile["value"]) == len(waiting)
