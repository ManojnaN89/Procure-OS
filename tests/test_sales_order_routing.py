"""Sales orders as the main demand: each line is routed by how its product is fulfilled. A made product becomes a
production order the MRP run plans (unless the company's ERP sends production orders), a bought one a requirement the
store check nets against free stock, a subcontracted one a requirement bought from its subcontractor. A changed or
cancelled line reaches what it made (rule Q21). Worked on the main demo company, Apex Pumps."""

import csv
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_material_requests import (  # noqa: F401 - fixtures
    Apex,
    _check,
    _lines,
    _set_stock,
    apex,
    clear_apex_demand,
    company,
    isolated_company,
)

from p2p.agents import intake
from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.mrp import service as mrp_service
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.requests import demand
from p2p.sourcing import service as sourcing

D = Decimal
PLANT = "PLT-CKN"
NEED = date(2026, 12, 20)
HEADER = ["order_no", "customer", "product_code", "qty", "need_date", "location_code", "status"]
client = TestClient(app)


def _sales(apex: Apex, rows: list[list[str]]) -> demand.DemandReport:
    """Load a sales order file, as the ERP sends it."""
    folder = apex.folder / uuid.uuid4().hex[:6]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "sales_order.csv"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADER)
        writer.writerows(rows)
    return demand.import_demand(apex.db, path, actor=user(apex.uid("store")), tenant=apex.slug)


def _line(no: str, product: str, qty: str, *, need: str = "2027-01-20", status: str = "") -> list[str]:
    return [no, "Sahyadri Pump Distributors", product, qty, need, PLANT, status]


def _route(apex: Apex, no: str) -> str | None:
    apex.db.rollback()
    return apex.db.execute(text("select route from product_demand where doc_no = :n"), {"n": no}).scalar()


def _mr(apex: Apex, no: str) -> str:
    return str(apex.db.execute(text("select no from material_request where order_no = :n"), {"n": no}).scalar_one())


def _requests_for(apex: Apex, mr: str) -> list[tuple[str, str, Decimal, str]]:
    """(request, item, quantity, request status) of the purchase request lines bought for a material request."""
    return [
        (r[0], r[1], D(r[2]), r[3])
        for r in apex.db.execute(
            text(
                "select rl.request_no, rl.item_code, rl.qty, r.status from material_request_buy b "
                "join material_request_line l on l.id = b.mr_line_id "
                "join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no "
                "join request r on r.no = rl.request_no where l.mr_no = :m order by b.id"
            ),
            {"m": mr},
        )
    ]


@pytest.fixture
def standalone(apex: Apex) -> Iterator[Apex]:
    """Apex planned here: no ERP sends production orders, so a made product's order is made by the platform."""
    apex.db.execute(text("update company set operating_profile = 'manufacturing_standalone'"))
    apex.db.commit()
    yield apex
    apex.db.rollback()
    apex.db.execute(text("update company set operating_profile = 'manufacturing_erp_orders'"))
    apex.db.commit()


@pytest.fixture
def subcontracted(apex: Apex) -> Iterator[Apex]:
    """RM-07 made for Apex by an outside firm, SUP-010, in 12 days."""
    apex.db.execute(
        text(
            "update item set make_or_buy = 'subcontract', subcontractor_code = 'SUP-010', subcontract_lead_days = 12 "
            "where code = 'RM-07'"
        )
    )
    apex.db.commit()
    yield apex
    apex.db.rollback()
    apex.db.execute(text("delete from item_single_source where item_code = 'RM-07'"))
    apex.db.execute(
        text(
            "update item set make_or_buy = 'buy', subcontractor_code = null, subcontract_lead_days = null "
            "where code = 'RM-07'"
        )
    )
    apex.db.commit()


# ---- make ----------------------------------------------------------------------------------------------------------


def test_a_made_product_gets_a_production_order_that_mrp_can_plan(standalone: Apex) -> None:
    apex = standalone
    # given a sales order for 10 pumps of 1 HP, made in-house, on a company that plans its own production
    # when it is loaded
    report = _sales(apex, [_line("SO-9001", "FG-01", "10")])

    # then a production order is made for it, numbered by the platform, and the line is marked make
    assert report.rejected == [] and report.rows_loaded == 1
    order = apex.db.execute(text("select * from production_order where sales_order_no = 'SO-9001'")).mappings().one()
    assert order["order_no"].startswith("WO-CKN-")
    assert (order["source"], order["product_code"], D(order["qty"]), order["location_code"], order["status"]) == (
        "sales_order", "FG-01", D(10), PLANT, "open",
    )  # fmt: skip
    assert order["reason"] == "SO-9001"
    assert _route(apex, "SO-9001") == "make"
    assert [(r.route, r.made) for r in report.routed] == [("make", order["order_no"])]
    actions = {
        r[0]
        for r in apex.db.execute(
            text("select action from audit_event where action in ('production_order.create', 'sales_order.route')")
        )
    }
    assert actions == {"production_order.create", "sales_order.route"}

    # and MRP plans it through the bill of materials
    run = mrp_service.run(apex.db, user(apex.uid("store")), plan=order["order_no"])
    lines = mrp_service.run_detail(apex.db, str(run["no"]))["lines"]
    assert any(line["item_code"] == "FG-01" and line["make_or_buy"] == "make" for line in lines)
    assert any(line["make_or_buy"] == "buy" for line in lines), "the order explodes into bought components"


def test_when_the_erp_sends_production_orders_none_is_made_and_the_route_is_recorded(apex: Apex) -> None:
    # given Apex, whose ERP sends its production orders
    # when a sales order for a made product is loaded
    report = _sales(apex, [_line("SO-9002", "FG-01", "10")])

    # then no production order is made here, the line is marked make, and the report says the ERP sends it
    assert report.rejected == []
    assert apex.db.execute(text("select count(*) from production_order")).scalar_one() == 0
    assert _route(apex, "SO-9002") == "make"
    (routed,) = report.routed
    assert routed.made is None and "ERP sends the production order" in routed.note


# ---- buy -----------------------------------------------------------------------------------------------------------


def test_a_bought_product_takes_free_stock_and_buys_only_the_shortfall(apex: Apex) -> None:
    # given 12 impellers on the shelf
    _set_stock(apex, "RM-03", "12")

    # when a customer orders 20 (a product the company buys in) and the store check runs
    report = _sales(apex, [_line("SO-9003", "RM-03", "20")])
    _check(apex)

    # then the requirement is the product itself at the place, 12 are set aside and a request buys the other 8
    assert report.rejected == [] and _route(apex, "SO-9003") == "buy"
    req = apex.db.execute(
        text("select source_kind, requirement_kind, item_code, base_qty, location_code from material_requirement "
             "where source_doc_no = 'SO-9003'")
    ).one()  # fmt: skip
    assert tuple(req) == ("sales_order", "stock", "RM-03", D(20), PLANT)
    mr = _mr(apex, "SO-9003")
    assert _lines(apex, mr)["RM-03"][:2] == (D(20), D(12))
    assert [(item, qty) for _, item, qty, _ in _requests_for(apex, mr)] == [("RM-03", D(8))]


def test_a_product_all_in_stock_raises_no_purchase_request(apex: Apex) -> None:
    _set_stock(apex, "RM-03", "30")

    _sales(apex, [_line("SO-9004", "RM-03", "20")])
    result = _check(apex)

    mr = _mr(apex, "SO-9004")
    assert _lines(apex, mr)["RM-03"][:2] == (D(20), D(20))
    assert result.purchase_requests == [] and _requests_for(apex, mr) == []


# ---- subcontract ---------------------------------------------------------------------------------------------------


def test_a_subcontracted_product_is_bought_from_its_subcontractor(subcontracted: Apex) -> None:
    apex = subcontracted
    _set_stock(apex, "RM-07", "0")

    # when a customer orders 4 of a subcontracted product
    report = _sales(apex, [_line("SO-9005", "RM-07", "4", need="2027-01-25")])

    # then a subcontract requirement is raised and the subcontractor is the item's one source
    assert report.rejected == [] and _route(apex, "SO-9005") == "subcontract"
    (routed,) = report.routed
    assert "SUP-010" in routed.note and "12 days" in routed.note
    kind = apex.db.execute(
        text("select requirement_kind from material_requirement where source_doc_no = 'SO-9005'")
    ).scalar_one()
    assert kind == "subcontract"
    assert (
        apex.db.execute(text("select supplier_code from item_single_source where item_code = 'RM-07'")).scalar_one()
        == "SUP-010"
    )

    # when the store check runs, then the request buys all 4 by the sales order's date
    _check(apex)
    ((no, item, qty, status),) = _requests_for(apex, _mr(apex, "SO-9005"))
    assert (item, qty) == ("RM-07", D(4))
    need_by = apex.db.execute(
        text("select need_by from request_line where request_no = :n and item_code = 'RM-07'"), {"n": no}
    ).scalar_one()
    assert need_by.isoformat() == "2027-01-25"

    # and once approved, sourcing buys it from the subcontractor
    if status != "approved":
        apex.db.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
        apex.db.commit()
    sourcing.source_request(apex.db, apex.slug, no, as_of=business_today(), dispatch=False)
    apex.db.rollback()
    decision = apex.db.execute(
        text("select route, supplier_code from sourcing_decision where request_no = :n order by id desc limit 1"),
        {"n": no},
    ).one()
    assert tuple(decision) == ("single_source", "SUP-010")


def test_a_subcontract_item_without_its_subcontractor_is_refused_at_the_masters_import(
    apex: Apex, tmp_path: Path
) -> None:
    # given the item master with RM-07 marked subcontract but no subcontractor, and RM-09 with a blocked one
    master = tmp_path / "data" / "master"
    master.mkdir(parents=True)
    for f in (Path(__file__).resolve().parents[1] / "data" / "datasets" / "apex-v1" / "master").iterdir():
        (master / f.name).write_bytes(f.read_bytes())
    with (master / "item.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    header = [*rows[0].keys(), "subcontractor_code", "subcontract_lead_days"]
    for r in rows:
        r.update(subcontractor_code="", subcontract_lead_days="")
        if r["code"] == "RM-07":
            r["make_or_buy"] = "subcontract"
        if r["code"] == "RM-09":
            r.update(make_or_buy="subcontract", subcontractor_code="SUP-007", subcontract_lead_days="10")
        if r["code"] == "RM-10":
            r.update(make_or_buy="subcontract", subcontractor_code="SUP-010", subcontract_lead_days="9")
    with (master / "item.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)

    # when it is checked
    report = import_masters(apex.db, tmp_path / "data", dry_run=True)

    # then the item without a subcontractor and the one with a blocked supplier are refused with the reason
    reasons = {p.reason for p in report.rejected if p.table == "item"}
    assert any("needs its subcontractor" in r for r in reasons), reasons
    assert any("SUP-007 is blocked" in r for r in reasons), reasons
    assert not any("RM-10" in r or "SUP-010" in r for r in reasons)


# ---- what a sales order is checked against -------------------------------------------------------------------------


def test_an_unknown_product_and_a_missing_or_unknown_place_are_refused_with_reasons(apex: Apex) -> None:
    report = _sales(
        apex,
        [
            _line("SO-9006", "XX-99", "5"),
            ["SO-9007", "A customer", "RM-03", "5", "2027-01-20", "", ""],
            ["SO-9008", "A customer", "RM-03", "5", "2027-01-20", "PLT-XYZ", ""],
            ["SO-9009", "A customer", "RM-03", "5", "2027-01-20", "HQ-PUN", ""],
        ],
    )

    by_line = {p.line: p.reason for p in report.rejected}
    assert "Product code 'XX-99' is not in the item master" in by_line[2]
    assert "Location code" in by_line[3]
    assert "'PLT-XYZ' is not a location" in by_line[4]
    stock_places = set(apex.db.execute(text("select code from location where is_stock_location")).scalars())
    if "HQ-PUN" not in stock_places and 5 in by_line:
        assert "does not hold stock" in by_line[5] or "is not a location" in by_line[5]
    assert report.rows_loaded == 0
    assert apex.db.execute(text("select count(*) from product_demand where doc_no like 'SO-900%'")).scalar_one() == 0


def test_the_same_sales_order_file_twice_loads_nothing_more(apex: Apex) -> None:
    rows = [_line("SO-9010", "RM-03", "20")]
    _sales(apex, rows)
    before = [
        apex.db.execute(text(f"select count(*) from {t}")).scalar_one()  # noqa: S608 - fixed names
        for t in ("product_demand", "material_requirement", "material_request", "production_order")
    ]

    again = _sales(apex, rows)

    assert (again.rows_loaded, again.rows_changed, again.already_loaded) == (0, 0, 1) and again.routed == []
    after = [
        apex.db.execute(text(f"select count(*) from {t}")).scalar_one()  # noqa: S608 - fixed names
        for t in ("product_demand", "material_requirement", "material_request", "production_order")
    ]
    assert after == before


# ---- changes and cancels (rule Q21) --------------------------------------------------------------------------------


def test_a_cancelled_sales_order_cancels_its_production_order_and_what_was_bought_for_it(standalone: Apex) -> None:
    apex = standalone
    # given a made product's order, planned and released by MRP, with its components checked and bought
    _sales(apex, [_line("SO-9011", "FG-01", "10")])
    order = str(
        apex.db.execute(text("select order_no from production_order where sales_order_no = 'SO-9011'")).scalar_one()
    )
    run = mrp_service.run(apex.db, user(apex.uid("store")), plan=order)
    mrp_service.release(apex.db, str(run["no"]), user(apex.uid("store")))
    _check(apex)
    pegged = apex.db.execute(
        text("select count(*) from material_requirement where mrp_demand_ref = :o and status = 'open'"), {"o": order}
    ).scalar_one()
    assert pegged > 0
    reserved_before = D(
        apex.db.execute(
            text(
                "select coalesce(sum(l.reserved_qty), 0) from material_request_line l join material_requirement r "
                "on r.id = l.requirement_id where r.mrp_demand_ref = :o"
            ),
            {"o": order},
        ).scalar_one()
    )

    # when the customer cancels the sales order
    report = _sales(apex, [_line("SO-9011", "FG-01", "10", status="cancelled")])

    # then the production order and its components are cancelled, the stock set aside is released and the draft or
    # submitted requests not yet with the buyer are cut
    assert report.rows_changed == 1 and report.changes[0].what == ["cancelled"]
    assert (
        apex.db.execute(text("select status from production_order where order_no = :o"), {"o": order}).scalar_one()
        == "cancelled"
    )
    left = apex.db.execute(
        text("select count(*) from material_requirement where mrp_demand_ref = :o and status <> 'cancelled'"),
        {"o": order},
    ).scalar_one()
    assert left == 0
    change = report.changes[0]
    if reserved_before:
        assert change.released
    reserved_after = D(
        apex.db.execute(
            text(
                "select coalesce(sum(l.reserved_qty), 0) from material_request_line l join material_requirement r "
                "on r.id = l.requirement_id where r.mrp_demand_ref = :o"
            ),
            {"o": order},
        ).scalar_one()
    )
    assert reserved_after == 0
    live = apex.db.execute(
        text(
            "select count(*) from material_request_buy b join request_line rl on rl.request_no = b.request_no "
            "and rl.line_no = b.request_line_no join material_request_line l on l.id = b.mr_line_id "
            "join material_requirement r on r.id = l.requirement_id where r.mrp_demand_ref = :o "
            "and rl.status = 'open' and b.qty > 0"
        ),
        {"o": order},
    ).scalar_one()
    assert live == 0 or change.requests_cut
    assert _route(apex, "SO-9011") == "make"


def test_a_cancelled_sales_order_on_an_issued_order_opens_a_high_priority_case_for_the_buyer(
    isolated_company: Apex,
) -> None:
    apex = isolated_company  # its own company: an order made here cannot be cleared for the next test
    clear_apex_demand(apex)
    # given a bought product ordered for a customer, its request approved and sourced (the casting is on contract)
    _set_stock(apex, "RM-01", "0")
    _sales(apex, [_line("SO-9012", "RM-01", "6")])
    _check(apex)
    ((no, _, _, status),) = _requests_for(apex, _mr(apex, "SO-9012"))
    if status != "approved":
        apex.db.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
        apex.db.commit()
    sourcing.source_request(apex.db, apex.slug, no, as_of=business_today(), dispatch=False)
    from p2p.orders import service as orders  # noqa: PLC0415

    orders.order_request(apex.db, apex.slug, no, as_of=business_today())
    apex.db.rollback()
    po = apex.db.execute(text("select po_no from po_line where request_no = :n"), {"n": no}).scalar()
    assert po is not None, "the contract line becomes a purchase order"

    # when the customer cancels
    report = _sales(apex, [_line("SO-9012", "RM-01", "6", status="cancelled")])

    # then the buyer gets a case on the order, marked high priority
    (case,) = report.changes[0].cases
    assert (case["doc_type"], case["doc_no"], case["owner_kind"], case["priority"]) == ("po", po, "buyer", "high")
    assert (
        apex.db.execute(text("select priority from task where id = :t"), {"t": case["task_id"]}).scalar_one() == "high"
    )


def test_a_case_on_a_request_not_yet_ordered_stays_normal_priority(apex: Apex) -> None:
    _set_stock(apex, "RM-01", "0")
    _sales(apex, [_line("SO-9013", "RM-01", "6")])
    _check(apex)
    ((no, _, _, _),) = _requests_for(apex, _mr(apex, "SO-9013"))
    apex.db.execute(text("update request_line set status = 'sourcing' where request_no = :n"), {"n": no})
    apex.db.commit()

    report = _sales(apex, [_line("SO-9013", "RM-01", "6", status="cancelled")])

    (case,) = report.changes[0].cases
    assert (case["doc_type"], case["priority"]) == ("request", "normal")


def test_more_ordered_buys_only_the_extra(apex: Apex) -> None:
    # given 12 on the shelf, a customer's 20 checked: 12 set aside, 8 asked for
    _set_stock(apex, "RM-03", "12")
    _sales(apex, [_line("SO-9014", "RM-03", "20")])
    _check(apex)
    mr = _mr(apex, "SO-9014")

    # when the customer raises the order to 25
    report = _sales(apex, [_line("SO-9014", "RM-03", "25")])
    assert report.changes[0].what == ["qty_up"] and report.changes[0].store_check
    _check(apex)

    # then the line needs 25 and only the extra 5 is bought
    assert _lines(apex, mr)["RM-03"][:2] == (D(25), D(12))
    assert sorted(qty for _, _, qty, _ in _requests_for(apex, mr)) == [D(5), D(8)]


def test_less_ordered_cuts_the_request_and_releases_stock(apex: Apex) -> None:
    # given 12 on the shelf, a customer's 20 checked: 12 set aside and 8 on a request not yet with the buyer
    _set_stock(apex, "RM-03", "12")
    _sales(apex, [_line("SO-9015", "RM-03", "20")])
    _check(apex)
    mr = _mr(apex, "SO-9015")

    # when the customer cuts the order to 10
    report = _sales(apex, [_line("SO-9015", "RM-03", "10")])

    # then the request is cut first (8 -> 0), then 2 of the stock set aside is released
    change = report.changes[0]
    assert change.what == ["qty_down"]
    assert [(c["qty_before"], c["qty_after"]) for c in change.requests_cut] == [("8", "0")]
    assert change.released == {"RM-03": D(2)}
    assert _lines(apex, mr)["RM-03"][:2] == (D(10), D(10))


# ---- tenants and manual requests -----------------------------------------------------------------------------------


def test_another_company_cannot_see_the_routed_demand(apex: Apex, control_db: str) -> None:
    _set_stock(apex, "RM-03", "12")
    _sales(apex, [_line("SO-9016", "RM-03", "20")])
    _sales(apex, [_line("SO-9016", "RM-03", "15")])
    mine = client.get(
        "/api/demand/changes",
        headers={"Authorization": f"Bearer {create_access_token(apex.uid('store'), apex.slug, 'Operations')}"},
    )
    assert mine.status_code == 200 and any(c["doc_no"] == "SO-9016" for c in mine.json()["changes"])

    other = "so" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        uid = users.create_user(other, "store@other-so.example", "a-long-password", "Store", "Store")
        seen = client.get(
            "/api/demand/changes", headers={"Authorization": f"Bearer {create_access_token(uid, other, 'Store')}"}
        )
        assert seen.status_code in (200, 403)
        if seen.status_code == 200:
            assert seen.json()["changes"] == []
        with routing.engine_for(other).connect() as conn:
            assert conn.execute(text("select count(*) from product_demand")).scalar_one() == 0
            assert conn.execute(text("select count(*) from material_requirement")).scalar_one() == 0
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def test_a_manual_request_with_no_cost_centre_to_charge_is_refused(apex: Apex) -> None:
    # given a requester whose department has no active cost centre
    dept = apex.db.execute(
        text("select u.department_code from org_user u where u.email = :e"),
        {"e": f"operations@{apex.login_domain}"},
    ).scalar_one()
    centres = list(
        apex.db.execute(
            text("select code from cost_centre where department_code = :d and active"), {"d": dept}
        ).scalars()
    )
    apex.db.execute(text("update cost_centre set active = false where code = any(:c)"), {"c": centres})
    apex.db.commit()
    try:
        # when they ask for a stocked item on the Requests screen, then they are told to choose a cost centre
        with pytest.raises(intake.FormError, match="Choose a cost centre"):
            intake.create_from_form(
                apex.db, apex.uid("production"), [("RM-06", D(12))], NEED, PLANT, "spares",
                today=business_today(),
            )  # fmt: skip
    finally:
        apex.db.rollback()
        apex.db.execute(text("update cost_centre set active = true where code = any(:c)"), {"c": centres})
        apex.db.commit()
