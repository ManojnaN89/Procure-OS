"""Scenarios for demand import, need history, and MRP integration."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_mrp_service import LOC, ORDER, PART_A, PUMP, World, _line, _run
from test_mrp_service import company as company
from test_mrp_service import world as world
from test_orders import _quote
from test_orders import shop as shop
from test_sourcing import Outbox, _auto_send, _request, _source
from test_sourcing import db as db
from test_sourcing import outbox as outbox

from p2p.formulas.calendar import business_now, business_today
from p2p.main import app
from p2p.mrp import service as mrp
from p2p.orders import quotes
from p2p.platform import audit, permissions, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.requests import demand, demand_list, demand_sources, need_check

D = Decimal


def test_erp_upload_advances_new_and_changed_demand_in_the_same_import(db: Session, tmp_path: Path) -> None:
    # Given ERP ownership of requisitions and an incoming purchase request
    db.execute(text("update autopilot_policy_version set enabled = true, trial_mode = false, request_mode = 'erp'"))
    db.commit()
    source = tmp_path / "erp_pr.csv"
    tenant = db.info["slug"]
    for qty in (3, 4):
        # When a new or corrected ERP line is imported
        source.write_text(
            f"pr_no,line_no,item_code,qty,need_by,location_code\nERP-TEST,1,A,{qty},2026-12-04,WH-BLR\n",
            encoding="utf-8",
        )
        report = demand.import_demand(db, source, kind="erp_pr", tenant=tenant)

        # Then the same demand identity is checked and advances to the ERP-owned disposition
        assert not report.rejected
        row = db.execute(
            text("""
            select qty, source_revision, status, recommendation_id from autopilot_demand_line
            where source_kind = 'erp_pr' and source_ref = 'ERP-TEST'
        """)
        ).one()
        assert (row.qty, row.source_revision, row.status) == (D(qty), qty - 2, "observed")
        assert row.recommendation_id is not None
    assert demand.import_demand(db, source, kind="erp_pr", tenant=tenant).already_loaded == 1
    assert db.scalar(text("select count(*) from audit_event where action = 'demand.advance'")) == 2


def test_need_check_nets_only_adjustments_linked_to_issues(db: Session) -> None:
    # Given two posted issues, one fully reversed, one partly reversed, and an unrelated count adjustment
    db.execute(
        text("""
        insert into stock_movement (id, item_code, location_code, date, type, qty, ref_doc)
        values ('I1', 'A', 'WH-BLR', '2026-10-20', 'issue', 90, 'MR-1'),
               ('I2', 'A', 'WH-BLR', '2026-10-22', 'issue', 60, 'MR-2'),
               ('R1', 'A', 'WH-BLR', '2026-10-23', 'adjust', 90, 'I1'),
               ('R2', 'A', 'WH-BLR', '2026-10-24', 'adjust', 30, 'I2'),
               ('ADJ', 'A', 'WH-BLR', '2026-10-24', 'adjust', 50, 'COUNT-1')
    """)
    )
    demand_id = demand_list.record(
        db,
        audit.SYSTEM,
        kind="manual",
        system="platform",
        ref="R",
        line="1",
        item="A",
        uom="NOS",
        qty=D(25),
        need_by=date(2026, 12, 7),
        location="WH-BLR",
    )
    # When the requester asks for 25 units
    line = need_check.evaluate(db, db.info["slug"], [demand_id], now=business_now()).lines[demand_id]
    # Then only the remaining 30 consumed units inform the quantity flag
    assert line["figures"]["used_qty"] == D(30)
    assert line["figures"]["usual_monthly_use"] == D(10)
    assert "unusual_qty" in line["flags"]


def test_firm_permission_is_seeded_and_available_to_role_setup(db: Session) -> None:
    # Given a freshly migrated tenant and newly created users
    tenant = db.info["slug"]
    planner = users.create_user(tenant, "planner-d6@x.example", "synthetic phrase", "Planner", "Planner")
    admin = users.create_user(tenant, "admin-d6@x.example", "synthetic phrase", "Admin", "Admin")

    # When permission checks and the setup screen read the tenant's roles
    headers = {"Authorization": f"Bearer {create_access_token(admin, tenant, 'Admin')}"}
    response = TestClient(app).get("/api/setup/roles", headers=headers)

    # Then the permission is editable and only the Planner receives it by default
    assert response.status_code == 200, response.text
    assert "mrp.firm" in response.text
    assert permissions.can(db, planner, "mrp.firm", location="WH-BLR")
    assert not permissions.can_anywhere(db, admin, "mrp.firm")
    buyer = next(role for role in response.json()["roles"] if role["role"] == "Buyer")
    edited = TestClient(app).put(
        "/api/setup/roles/Buyer",
        headers=headers,
        json={"permissions": [*buyer["permissions"], "mrp.firm"], "reason": "Cover the planning queue"},
    )
    assert edited.status_code == 200, edited.text
    assert db.scalar(text("select 1 from role_permission where role = 'Buyer' and action = 'mrp.firm'")) == 1


def test_mrp_release_persists_each_production_project_peg(world: World, tmp_path: Path) -> None:
    # Given the same product for two projects and a third order with no project
    db = world.db
    db.execute(text("insert into project (code, name, status) values ('P1', 'One', 'active'), ('P2', 'Two', 'active')"))
    db.commit()
    source = tmp_path / "production_orders.csv"
    source.write_text(
        "order_no,product_code,qty,need_by,location_code,project_code\n"
        f"{ORDER},{PUMP},10,2026-12-14,{LOC},P1\n"
        f"MO-T2,{PUMP},2,2026-12-14,{LOC},P2\n"
        f"MO-T3,{PUMP},3,2026-12-14,{LOC},\n",
        encoding="utf-8",
    )
    imported = demand.import_demand(db, source, kind="production_order", tenant=world.slug)
    assert not imported.rejected
    # When the planner runs MRP and releases the resulting buy lines
    run = _run(world)
    line = _line(run["lines"], PART_A)
    released = mrp.release(db, str(run["no"]), world.actor, idempotent=True)
    # Then the projects and quantities on the planned pegs survive in the operational requirements
    pegs = {(p["demand_ref"], p["project_code"]): D(p["qty"]) for p in line["pegs"]}
    assert pegs == {(ORDER, "P1"): D(40), ("MO-T2", "P2"): D(8), ("MO-T3", None): D(12)}
    stored = db.execute(
        text("""
        select q.mrp_demand_ref, l.project_code, l.need_qty from material_requirement q
        join material_request_line l on l.requirement_id = q.id where q.item_code = :item
    """),
        {"item": PART_A},
    )
    assert {(ref, project): qty for ref, project, qty in stored} == pegs
    assert mrp.release(db, str(run["no"]), world.actor, idempotent=True) == released


def test_mrp_buy_awards_versioned_shares_only_when_each_offer_can_supply_its_part(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given an approved MRP shortage and equal shares rounded to one unit
    request = _request(shop, "MRP-SHARES", [("B", "3", None, "C1")])
    import_id = demand_sources.opening(shop, audit.SYSTEM, "test MRP", 1)
    requirement = demand_sources.record(
        shop,
        import_id=import_id,
        source_kind="mrp",
        source_doc_no="PLAN",
        line_key="1",
        requirement_kind="stock",
        item_code="B",
        qty=D(3),
        unit="NOS",
        base_qty=D(3),
        need_by=date(2026, 12, 4),
        location_code="WH-BLR",
        basis="net",
    )
    shop.execute(
        text("""
        insert into material_request (no, order_no, location_code, need_by, source_kind)
        values ('MR-SHARES', 'PLAN', 'WH-BLR', '2026-12-04', 'mrp')
    """)
    )
    shop.execute(
        text("""
        with new_line as (
            insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom,
                                               need_qty, need_by)
            values ('MR-SHARES', 1, :id, 'B', 'WH-BLR', 'NOS', 3, '2026-12-04') returning id
        )
        insert into material_request_buy (mr_line_id, request_no, request_line_no, qty)
        select id, :request, 1, 3 from new_line
    """),
        {"request": request, "id": requirement},
    )
    shop.execute(
        text("""
        insert into mrp_policy_version (item_code, effective_from, lot_mode, date_tolerance_workdays, qty_tolerance,
            qty_quantum, receiving_buffer_workdays, rounding_policy, created_by, reason)
        values ('B', '2026-11-06', 'lot_for_lot', 0, 0, 1, 0, 'largest_remainder', 'test', 'whole units');
        insert into mrp_supplier_share_version (item_code, effective_from, shares, created_by, reason)
        values ('B', '2026-11-06', '[{"supplier_code":"S1","pct":"50"},{"supplier_code":"S2","pct":"50"}]',
                'test', 'split supply')
    """)
    )
    shop.commit()
    _auto_send(shop)
    (rfq,) = _source(shop, request).rfqs
    today = business_today()
    # When the second supplier's minimum exceeds its one-unit allocation
    _quote(shop, rfq, "S1", "80")
    _quote(shop, rfq, "S2", "90", moq="2")
    split = {1: [("S1", D(2)), ("S2", D(1))]}
    with pytest.raises(quotes.QuoteError, match="full share allocation"):
        quotes.award(shop, rfq, {}, user(7), splits=split, as_of=today)
    shop.rollback()
    assert shop.scalar(text("select count(*) from award where rfq_no = :no"), {"no": rfq}) == 0
    # Then a qualifying revised quote lets the existing award workflow commit the exact two parts
    _quote(shop, rfq, "S2", "90", moq="1")
    quotes.award(shop, rfq, {}, user(7), splits=split, as_of=today)
    assert (
        shop.execute(
            text("""
        select supplier_code, qty from award where rfq_no = :no order by supplier_code
    """),
            {"no": rfq},
        ).all()
        == split[1]
    )
