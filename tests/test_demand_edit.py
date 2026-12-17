"""Demand changed in the app instead of a file sent again: a production order's quantity or need-by, its cancel, a
sales order line, and a material request line.

A production order edited on the screen goes through the same change path as the ERP's re-sent file, so the oracle is
the same truth file the re-imports are checked against (truth/truth_demand_change.csv, worked out by the generator on
its own): editing PRO-CKN-2627-00001 to 60 must end exactly as scenario A4-up does, a cut to 60 of PRO-CKN-2627-00002 as
A1-cut, a need-by of 3 Dec as A3-earlier, and a cancel once the buyer has the lines as A2-cancel. Then the material
request line edit, the ERP's documents refused, wrong input refused, the audit row, and one company never touching
another's demand."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from stock_check_support import confirm_all
from test_bom_edit import make_world, set_profile
from test_demand_changes import (
    World,
    _approve_and_source,
    _check_truth,
    _lines,
    _requests,
    make,  # noqa: F401 - the fixture
)

from p2p.main import app
from p2p.platform import routing, tenants
from p2p.platform.sod import user

D = Decimal
client = TestClient(app)
MO1, MO2 = "PRO-CKN-2627-00001", "PRO-CKN-2627-00002"


def standalone(w: World) -> World:
    set_profile(w.db, "manufacturing_standalone")  # Apex's ERP keeps its orders; standalone, they are edited here
    return w


def edit(w: World, order: str, body: dict[str, object], login: str = "store") -> dict[str, object]:
    response = client.put(f"/api/demand/production-orders/{order}", json=body, headers=w.headers(login))
    assert response.status_code == 200, response.text
    confirm_all(w.db, user(w.second_store()), tenant=w.slug)  # D-4: the storekeeper confirms the fresh check
    w.db.rollback()
    return dict(response.json())


def test_an_order_up_from_50_to_60_buys_only_the_ten_more_as_the_erps_file_would(
    make,
) -> None:  # type: ignore[no-untyped-def]
    # given Apex after one store check, run here (no ERP keeps its orders)
    w = standalone(make("apex"))
    before = _requests(w)
    # when the storekeeper sets the first order to 60 with a reason
    done = edit(w, MO1, {"qty": "60", "reason": "Customer added ten pumps"})
    # then the same outcome as scenario A4-up: one new request for the difference, nothing taken from the next order
    assert _check_truth(w, "A4-up", before) == 10
    new = _requests(w) - before
    assert len(new) == 1
    assert w.db.execute(text("select total_value from request where no = :n"), {"n": new.pop()}).scalar() == D(
        "31370.00"
    )
    assert w.db.execute(text("select qty from production_order where order_no = :o"), {"o": MO1}).scalar() == D(60)
    assert "header_qty" in {w for c in done["changes"] for w in c["what"]}  # type: ignore[attr-defined]
    # the import is named after the edit, and the audit row says who, before, after and why
    source = w.db.execute(text("select source from demand_import order by id desc limit 1")).scalar()
    assert source.startswith(f"{MO1} edited in the app by ")
    row = w.db.execute(
        text("select actor_id, before, after, reason from audit_event where action = 'production_order.edit'")
    ).one()
    assert row.actor_id == str(w.uid("store")) and row.reason == "Customer added ten pumps"
    assert (row.before["qty"], row.after["qty"]) == ("50", "60")


def test_an_order_cut_to_60_cuts_its_requests_and_releases_stock_as_the_erps_file_would(
    make,
) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    before = _requests(w)
    edit(w, MO2, {"qty": "60", "reason": "Plan cut"})
    assert _check_truth(w, "A1-cut", before) == 12
    assert _requests(w) == before  # nothing new is bought


def test_an_order_needed_earlier_moves_its_dates_as_the_erps_file_would(make) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    before = _requests(w)
    edit(w, MO2, {"need_by": "2026-12-03", "reason": "Customer wants it sooner"})
    assert _check_truth(w, "A3-earlier", before) == 10
    assert w.db.execute(text("select need_by from material_request where order_no = :o"), {"o": MO2}).scalar() == date(
        2026, 12, 3
    )


def test_cancelling_an_order_the_buyer_has_raises_the_buyer_cases_as_the_erps_cancel_would(
    make,
) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    _approve_and_source(w, MO1)
    before = _requests(w)
    response = client.post(
        f"/api/demand/production-orders/{MO1}/cancel",
        json={"reason": "Order lost"},
        headers=w.headers("store"),
    )
    assert response.status_code == 200, response.text
    confirm_all(w.db, user(w.second_store()), tenant=w.slug)
    w.db.rollback()
    assert _check_truth(w, "A2-cancel", before) == 19
    assert w.db.execute(text("select status from production_order where order_no = :o"), {"o": MO1}).scalar() == (
        "cancelled"
    )
    owners = {r[0] for r in w.db.execute(text("select owner_kind from demand_change_case"))}
    assert owners == {"buyer"}
    # a cancelled order is not changed again
    again = client.put(
        f"/api/demand/production-orders/{MO1}",
        json={"qty": "5", "reason": "x"},
        headers=w.headers("store"),
    )
    assert again.status_code == 409


def test_an_order_edited_to_zero_is_cancelled_its_stock_released_and_its_draft_request_cut(
    make,
) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    held = {k: v for k, v in _lines(w).items() if k[0] == MO2}
    assert any(D(x["open_cover"]) > 0 for v in held.values() for x in v)
    edit(w, MO2, {"qty": "0", "reason": "Plan dropped"})
    assert w.db.execute(text("select status from material_request where order_no = :o"), {"o": MO2}).scalar() == (
        "cancelled"
    )
    for lines in (v for k, v in _lines(w).items() if k[0] == MO2):
        assert all((x["status"], D(x["reserved_qty"]), D(x["open_cover"])) == ("cancelled", 0, 0) for x in lines)
    request = w.db.execute(
        text("select r.status from request r join material_request m on m.no = r.source_ref where m.order_no = :o"),
        {"o": MO2},
    ).scalar()
    assert request == "cancelled"


def test_a_material_request_line_cut_then_raised_is_cut_then_bought_again(make) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    mr = w.db.execute(text("select no from material_request where order_no = :o"), {"o": MO1}).scalar_one()
    line = w.db.execute(
        text("select line_no from material_request_line where mr_no = :n and item_code = 'RM-03'"),
        {"n": mr},
    ).scalar_one()
    url = f"/api/material-requests/{mr}/lines/{line}"
    down = client.put(url, json={"qty": "40", "reason": "Ten fewer"}, headers=w.headers("store"))
    assert down.status_code == 200, down.text
    ln = _lines(w)[(MO1, "RM-03")][0]
    assert D(ln["need_qty"]) == 40 and D(ln["reserved_qty"]) + D(ln["open_cover"]) == 40
    assert down.json()["released"] == {"RM-03": "10"}  # the stock set aside beyond the new need goes back
    up = client.put(url, json={"qty": "70", "reason": "Thirty more"}, headers=w.headers("store"))
    assert up.status_code == 200, up.text
    confirm_all(w.db, user(w.second_store()), tenant=w.slug)
    ln = _lines(w)[(MO1, "RM-03")][0]
    assert D(ln["need_qty"]) == 70 and D(ln["reserved_qty"]) + D(ln["open_cover"]) == 70
    audit = w.db.execute(
        text("select before, after, reason from audit_event where action = 'material_request.edit_line' order by id")
    ).all()
    assert [(a.before["qty"], a.after["qty"], a.reason) for a in audit] == [
        ("50", "40", "Ten fewer"),
        ("40", "70", "Thirty more"),
    ]
    # the material requirement it stands on moved with it
    assert w.db.execute(
        text("select base_qty from material_requirement r join material_request_line l on l.requirement_id = r.id "
             "where l.mr_no = :n and l.line_no = :l"),
        {"n": mr, "l": line},
    ).scalar() == D(70)  # fmt: skip


def test_the_erps_orders_and_their_lines_are_changed_in_the_erp(make) -> None:  # type: ignore[no-untyped-def]
    w = make("apex")  # Apex as it is: the ERP sends its production orders and sales orders
    store = w.headers("store")
    order = client.put(
        f"/api/demand/production-orders/{MO1}",
        json={"qty": "60", "reason": "x"},
        headers=store,
    )
    assert order.status_code == 409 and "ERP" in order.json()["detail"]
    sales = client.put(
        "/api/demand/sales-orders/SO-1001/FG-01",
        json={"qty": "70", "reason": "x"},
        headers=store,
    )
    assert sales.status_code == 409
    mr = w.db.execute(text("select no from material_request where order_no = :o"), {"o": MO1}).scalar_one()
    line = client.put(
        f"/api/material-requests/{mr}/lines/1",
        json={"qty": "1", "reason": "x"},
        headers=store,
    )
    assert line.status_code == 409
    listed = client.get("/api/demand/orders", headers=store).json()
    assert listed["production_orders"] and all(o["read_only_reason"] for o in listed["production_orders"])
    w.db.rollback()
    assert w.db.execute(text("select qty from production_order where order_no = :o"), {"o": MO1}).scalar() == D(50)


def test_a_sales_order_line_is_changed_and_cancelled_through_the_import(make) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    store = w.headers("store")
    listed = client.get("/api/demand/orders", headers=store).json()
    assert {"order_no": "SO-1001", "product_code": "FG-01"}.items() <= listed["sales_orders"][0].items()
    assert listed["sales_orders"][0]["read_only_reason"] is None
    done = client.put(
        "/api/demand/sales-orders/SO-1001/FG-01", json={"qty": "70", "need_by": "2026-12-12", "reason": "More"},
        headers=store,
    )  # fmt: skip
    assert done.status_code == 200, done.text
    w.db.rollback()
    row = w.db.execute(
        text("select qty, need_by from product_demand where kind = 'sales_order' and doc_no = 'SO-1001'")
    ).one()
    assert (row.qty, row.need_by) == (D(70), date(2026, 12, 12))
    assert w.db.execute(text("select count(*) from demand_change where kind = 'sales_order'")).scalar() == 1
    gone = client.post(
        "/api/demand/sales-orders/SO-1001/FG-01/cancel",
        json={"reason": "Lost"},
        headers=store,
    )
    assert gone.status_code == 200, gone.text
    w.db.rollback()
    assert w.db.execute(
        text("select status from product_demand where kind = 'sales_order' and doc_no = 'SO-1001'")
    ).scalar() == "cancelled"  # fmt: skip
    assert client.get("/api/demand/orders", headers=store).json()["sales_orders"] == []


@pytest.mark.parametrize(
    ("path", "body", "status", "says"),
    [
        (
            f"/api/demand/production-orders/{MO1}",
            {"qty": "60", "reason": " "},
            422,
            "Say why",
        ),
        (
            f"/api/demand/production-orders/{MO1}",
            {"qty": "-1", "reason": "x"},
            422,
            "above zero",
        ),
        (
            f"/api/demand/production-orders/{MO1}",
            {"qty": "abc", "reason": "x"},
            422,
            "number",
        ),
        (
            f"/api/demand/production-orders/{MO1}",
            {"qty": "50", "reason": "x"},
            422,
            "Nothing changed",
        ),
        (
            "/api/demand/production-orders/NOPE",
            {"qty": "5", "reason": "x"},
            404,
            "no production order",
        ),
    ],
)
def test_a_wrong_edit_is_refused_with_the_reason_and_writes_nothing(make, path, body, status, says) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    imports = w.db.execute(text("select count(*) from demand_import")).scalar()
    response = client.put(path, json=body, headers=w.headers("store"))
    assert response.status_code == status and says in response.json()["detail"]
    w.db.rollback()
    assert w.db.execute(text("select count(*) from demand_import")).scalar() == imports


def test_a_person_without_demand_import_cannot_edit_an_order(make) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    response = client.put(
        f"/api/demand/production-orders/{MO1}",
        json={"qty": "60", "reason": "x"},
        headers=w.headers("buyer"),
    )
    assert response.status_code == 403


def test_one_company_never_changes_anothers_order(make, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    w = standalone(make("apex"))
    other = make_world(tmp_path)
    try:
        set_profile(other.db, "manufacturing_standalone")
        edit(w, MO1, {"qty": "60", "reason": "Mine"})
        other.db.rollback()
        assert other.db.execute(text("select qty from production_order where order_no = :o"), {"o": MO1}).scalar() == D(
            50
        )
        listed = client.get("/api/demand/orders", headers=w.headers("store")).json()
        assert {o["order_no"]: o["qty"] for o in listed["production_orders"]}[MO1] == "60"
        theirs = client.get("/api/demand/orders", headers=other.headers("operations")).json()
        assert {o["order_no"]: o["qty"] for o in theirs["production_orders"]}[MO1] == "50"
    finally:
        other.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(other.slug)
