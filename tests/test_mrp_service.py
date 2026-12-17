"""MRP runs on a small pump, three levels deep: the plan explodes through the bill of materials, a shared component is one
line, the netting counts usable stock only and an acknowledged order only when it is promised in time, and the release
hands the buy lines to the store check as net requirements (retries return the original references)."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import copy_demo_with_login_domain

from p2p.agents import autopilot
from p2p.formulas import mrp
from p2p.formulas.calendar import IST, business_today
from p2p.main import app
from p2p.mrp import release_guard, service
from p2p.platform import audit, demo, mrp_setup_api, routing, tenants, users
from p2p.platform.sod import Actor, user
from p2p.platform.tokens import create_access_token
from p2p.receiving.stock import post_count
from p2p.requests import demand, demand_sources, material, stock_check

ROOT = Path(__file__).resolve().parents[1]
APEX = ROOT / "data" / "datasets" / "apex-v1"
LOC = "PLT-CKN"  # the pump plant the demo company already has
D = Decimal

# the plan: ten pumps by Monday 14 December (the tests run around Friday 6 November 2026)
PUMP, SUBS, PART_A, PART_B, SHARED = "PUMP-T1", "SMA-T1", "PART-A1", "PART-B1", "PART-C1"
ORDER = "MO-T1"


@dataclass
class World:
    slug: str
    db: Session
    login_domain: str

    def uid(self, login: str) -> int:
        found = users.user_id_by_email(self.slug, f"{login}@{self.login_domain}")
        assert found is not None
        return found

    @property
    def actor(self) -> Actor:
        return user(self.uid("planner"))


@pytest.fixture
def company(control_db: str, tmp_path: Path) -> Iterator[World]:
    slug = "mrp" + uuid.uuid4().hex[:8]
    profile = demo.company("apex")
    dataset = tmp_path / "apex-dataset"
    login_domain = copy_demo_with_login_domain(profile, APEX, dataset, slug)
    # made in setup: MRP does not depend on the company having gone live, and go-live readiness is another step's business
    try:
        demo.reset_company(profile, dataset, credentials=None, slug=slug, state="setup")
        with Session(routing.engine_for(slug)) as session:
            yield World(slug, session, login_domain)
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _clear(db: Session) -> None:
    """The demo company's own demand, orders, runs and this test's items: each test starts from the plan below alone."""
    db.rollback()
    # The application's login cannot delete advisory rows. Clear them as the test tenant owner.
    slug = tenants.slug_of(str(db.get_bind().engine.url.database))
    assert slug is not None
    owner = tenants.owner_engine(slug)
    try:
        with owner.begin() as conn:
            conn.execute(text("delete from mrp_exception"))
    finally:
        owner.dispose()
    for sql in (
        "delete from demand_change_case",
        "delete from demand_change",
        "delete from stock_check",
        "delete from material_request_buy",
        "delete from material_request_line",
        "delete from material_request",
        "delete from material_requirement",
        "delete from production_order",
        "delete from product_demand",
        "delete from demand_import",
        "delete from po_line",
        "delete from po",
        "delete from request",
        "delete from mrp_line",
        "delete from mrp_run",
        "delete from bom_line",
        "delete from bom",
        "delete from stock_movement where source = 'platform'",
        "delete from item_location where item_code like 'PART-%' or item_code like 'PUMP-T%' "
        "or item_code like 'SMA-T%'",
        "delete from item where code like 'PART-%' or code like 'PUMP-T%' or code like 'SMA-T%'",
        "delete from number_counter where document_type in ('request', 'material_request')",
    ):
        db.execute(text(sql))
    db.commit()


def _items(db: Session) -> None:
    """A pump made from a sub-assembly and a shared part; the sub-assembly from two bought parts and the same shared one."""
    for code, name, kind, level, lead, lot in (
        (PUMP, "Test pump", "make", 0, 2, "0"),
        (SUBS, "Test sub-assembly", "make", 1, 3, "0"),
        (PART_A, "Bought part A", "buy", 2, 5, "0"),
        (PART_B, "Bought part B", "buy", 2, 4, "0"),
        (SHARED, "Shared bought part C", "buy", 2, 3, "0"),
    ):
        db.execute(
            text(
                "insert into item (code, name, base_uom, purchase_uom, moq, standard_price, default_lead_days, "
                "make_or_buy, lot_size_min, low_level_code, active) values (:c, :n, 'NOS', 'NOS', 1, 100, :l, :k, :lot, "
                ":level, true)"
            ),
            {"c": code, "n": name, "l": lead, "k": kind, "lot": D(lot), "level": level},
        )
        db.execute(
            text("insert into item_location (item_code, location_code, safety_stock) values (:c, :loc, :s)"),
            {"c": code, "loc": LOC, "s": D("5") if code == SHARED else D(0)},
        )


def _boms(db: Session) -> None:
    for parent, lines in (
        (PUMP, ((SUBS, "1"), (SHARED, "2"))),
        (SUBS, ((PART_A, "4"), (PART_B, "2"), (SHARED, "1"))),
    ):
        bom_id = db.execute(
            text(
                "insert into bom (parent_item_code, version, effective_from, status) "
                "values (:p, 1, '2026-01-01', 'active') returning id"
            ),
            {"p": parent},
        ).scalar_one()
        for n, (component, qty) in enumerate(lines, start=1):
            db.execute(
                text(
                    "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
                    "values (:b, :n, :c, :q, 'NOS', 0)"
                ),
                {"b": bom_id, "n": n, "c": component, "q": D(qty)},
            )


def _plan(db: Session) -> None:
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
            "values ('test plan', '{}', 1, 0, 0, 'test') returning id"
        )
    ).scalar_one()
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "values (:no, :p, 10, '2026-12-14', :loc, 'open', :i)"
        ),
        {"no": ORDER, "p": PUMP, "loc": LOC, "i": import_id},
    )


def _stock(world: World) -> None:
    """Six usable and four quarantined of the shared part: only the six can cover a need."""
    post_count(world.db, world.uid("store"), SHARED, LOC, D(6), "opening count for the MRP test")
    world.db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, quality, source, ref_doc) "
            "values ('SM-TEST-QUAR', :c, :loc, :d, 'receipt', 4, 'quarantine', 'platform', 'mrp test')"
        ),
        {"c": SHARED, "loc": LOC, "d": business_today()},
    )
    world.db.commit()


def _orders(db: Session) -> None:
    """Two acknowledged orders: PART-A's arrives after its need date (not counted), PART-B's in time (counted)."""
    supplier = db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalar_one()
    for request_line, (item, qty, promised, need_by) in enumerate(
        (
            (PART_A, "12", "2026-12-09", "2026-12-07"),
            (PART_B, "8", "2026-12-04", "2026-12-07"),
        ),
        start=1,
    ):
        no = f"PO-T-{item}"
        db.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, status, taxable, total, created_at) "
                "values (:no, :s, :loc, 'acknowledged', 1200, 1416, :created_at)"
            ),
            {"no": no, "s": supplier, "loc": LOC, "created_at": datetime.combine(business_today(), time.min, IST)},
        )
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
                "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
                "values (:no, 1, 'REQ-T', :rl, :item, 'test', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, "
                "'contract', 'open')"
            ),
            {
                "no": no,
                "rl": request_line,
                "item": item,
                "q": D(qty),
                "need": date.fromisoformat(need_by),
                "promised": date.fromisoformat(promised),
            },
        )
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by, status) "
                "values (:no, 1, 'REQ-T', :rl, :q, :need, 'open')"
            ),
            {"no": no, "rl": request_line, "q": D(qty), "need": date.fromisoformat(need_by)},
        )
    db.commit()


@pytest.fixture
def world(company: World) -> World:
    db = company.db
    _clear(db)
    _items(db)
    _boms(db)
    _plan(db)
    db.commit()
    _stock(company)
    _orders(db)
    # These cases exercise the manual store-check flow.
    _mode(db, "local", enabled=False)
    db.execute(text("insert into role_permission (role, action) values ('Planner', 'mrp.firm') on conflict do nothing"))
    db.commit()
    return company


def _mode(db: Session, mode: str, *, enabled: bool) -> None:
    db.execute(
        text("update autopilot_policy_version set mrp_mode = :mode, enabled = :enabled"),
        {"mode": mode, "enabled": enabled},
    )
    db.commit()


def _run(world: World) -> dict[str, object]:
    return service.run(world.db, world.actor)


def _line(lines: list[dict[str, object]], item: str) -> dict[str, object]:
    return next(ln for ln in lines if ln["item_code"] == item)


def test_the_run_stores_its_lines_and_the_next_run_supersedes_it(world: World) -> None:
    # when the planner runs MRP twice
    first = _run(world)
    second = _run(world)

    # then each run is stored with the plan it covered, and the first is superseded (never edited)
    assert (first["no"], second["no"]) == ("MRP-2627-0001", "MRP-2627-0002")
    statuses = dict(world.db.execute(text("select no, status from mrp_run")).all())
    assert statuses == {"MRP-2627-0001": "superseded", "MRP-2627-0002": "done"}
    assert len(second["lines"]) == 5  # the pump, its sub-assembly and three bought parts

    stored = service.run_detail(world.db, str(second["no"]))
    assert stored["parameters"]["orders"] == [  # type: ignore[index]
        {"order_no": ORDER, "product_code": PUMP, "qty": "10.0000", "uom": "NOS", "need_by": "2026-12-14"}
    ]
    assert stored["parameters"]["location"] == LOC  # type: ignore[index]
    assert stored["by"] is not None and stored["released_at"] is None
    assert len(stored["lines"]) == 5  # type: ignore[arg-type]
    assert world.db.execute(text("select count(*) from audit_event where action = 'mrp.run'")).scalar_one() == 2
    assert service.runs(world.db)[0]["short"] == 5  # type: ignore[index]


def test_a_shared_component_is_one_line_netted_on_usable_stock(world: World) -> None:
    lines = _run(world)["lines"]

    shared = [ln for ln in lines if ln["item_code"] == SHARED]  # type: ignore[union-attr]
    assert len(shared) == 1  # claimed by the pump and by the sub-assembly, netted once
    line = shared[0]
    assert D(str(line["gross"])) == D(30)  # 2 per pump and 1 per sub-assembly, ten of each
    assert D(str(line["on_hand"])) == D(6)  # the four in quarantine are not stock that covers a need
    assert D(str(line["safety"])) == D(5)
    assert D(str(line["net"])) == D(29)  # 30 + 5 - 6
    assert D(str(line["planned_qty"])) == D(29)
    assert line["level"] == 2 and line["pegged_parent"] == PUMP and line["make_or_buy"] == "buy"


def test_mrp_uses_the_purchase_minimum_for_a_fractional_shortage(world: World) -> None:
    world.db.execute(text("update item set base_uom = 'KGS', purchase_uom = 'KGS' where code = :i"), {"i": SHARED})
    world.db.execute(text("update bom_line set uom = 'KGS' where component_item_code = :i"), {"i": SHARED})
    world.db.commit()
    post_count(world.db, world.uid("store"), SHARED, LOC, D("34.5"), "Usable stock for the minimum lot test")

    line = _line(_run(world)["lines"], SHARED)  # type: ignore[arg-type]

    assert D(str(line["usable_on_hand"])) == D("34.5")
    assert D(str(line["net"])) == D("0.5")
    assert D(str(line["planned_qty"])) == D(1)
    assert D(str(line["minimum_lot_applied"])) == D(1)


def test_a_manual_request_can_take_unreserved_stock_counted_by_an_mrp_run(world: World) -> None:
    run = _run(world)
    today = business_today()
    world.db.execute(text("update item set stocked = true where code = :c"), {"c": SHARED})  # the store keeps it
    manual = demand_sources.manual(
        world.db, user(world.uid("production")), person_code="U01", department_code="PRD", location_code=LOC,
        need_by=today + timedelta(days=7), lines=[demand_sources.ManualLine(SHARED, D(1), "NOS", D(1))],
        source="Test manual need after MRP", today=today,
    )  # fmt: skip
    material.store_check(world.db, audit.SYSTEM, only_mr=manual.no, today=today)
    check_id = world.db.scalar(text("select id from stock_check where mr_no = :no"), {"no": manual.no})

    done = stock_check.confirm(world.db, user(world.uid("store")), check_id, tenant=world.slug, today=today)

    assert D(done["set_aside"][SHARED]) == D(1) and not done["requests"]
    assert (
        world.db.scalar(
            text(
                "select title from notification where user_id = :uid and kind = 'stock_check_request' and link = :link"
            ),
            {"uid": world.uid("operations"), "link": f"#/requisitions/{manual.no}?kind=material"},
        )
        == f"Stock set aside for {manual.no}"
    )
    with pytest.raises(service.Conflict, match="Planning inputs changed"):
        service.release(world.db, str(run["no"]), world.actor)


def test_the_bom_tree_keeps_shared_parts_under_both_parents(world: World) -> None:
    # Given a pump with a component used both directly and in a sub-assembly
    done = service.run(world.db, world.actor)
    # When the planner opens its saved run
    graph = service.run_detail(world.db, str(done["no"]))["bom_tree"]
    # Then both BOM paths lead to the same calculated item line
    assert graph["roots"] == [PUMP]
    assert graph["items"][PUMP]["children"] == [SUBS, SHARED]
    assert graph["items"][SUBS]["children"] == [PART_A, PART_B, SHARED]
    assert graph["items"][SHARED]["line_no"] == _line(done["lines"], SHARED)["line_no"]


def test_a_place_run_nets_all_open_orders_there_and_refuses_outside_scope(world: World) -> None:
    # Given two open orders at the planner's place and one at a second plant
    db = world.db
    other = db.execute(
        text("select code from location where code <> :loc order by code limit 1"), {"loc": LOC}
    ).scalar_one()
    db.execute(
        text("update org_user set location_code = :loc where email = :email"),
        {"loc": LOC, "email": f"planner@{world.login_domain}"},
    )
    db.execute(
        text("""
        insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id)
        select v.no, p.product_code, p.qty, p.need_by, v.loc, v.status, p.import_id
        from production_order p cross join (values ('MO-T2', :loc, 'open'), ('MO-T3', :other, 'open'),
            ('MO-T4', :loc, 'cancelled')) v(no, loc, status) where p.order_no = :original
        """),
        {"loc": LOC, "other": other, "original": ORDER},
    )
    db.commit()
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    client = TestClient(app)

    # When the planner selects their place or one order
    options = client.get("/api/mrp/run-options", headers=planner).json()
    assert options["default_location"] == LOC
    assert {row["order_no"] for row in options["orders"]} == {ORDER, "MO-T2", "MO-T3"}
    assert options["default_scope"] == "all"
    swept = client.post("/api/mrp/run", headers=planner, json={})  # no choice: every place, one run each
    assert swept.status_code == 200, swept.text
    assert {place["location"] for place in swept.json()["sweep"]["places"]} == {LOC, other}
    assert "no" not in swept.json()
    missing = client.post("/api/mrp/run", headers=planner, json={"location": "UNKNOWN-PLANT"})
    assert missing.status_code == 422 and "no place called UNKNOWN-PLANT" in missing.json()["detail"]
    assert client.post("/api/mrp/run", headers=planner, json={"location": LOC, "plan": ORDER}).status_code == 422
    run = client.post("/api/mrp/run", headers=planner, json={"location": LOC})
    assert run.status_code == 200, run.text
    detail = client.get(f"/api/mrp/runs/{run.json()['no']}", headers=planner).json()
    assert {row["order_no"] for row in detail["parameters"]["orders"]} == {ORDER, "MO-T2"}
    assert detail["parameters"]["location"] == LOC
    one = client.post("/api/mrp/run", headers=planner, json={"plan": "MO-T3"})
    assert one.status_code == 200, one.text
    detail = client.get(f"/api/mrp/runs/{one.json()['no']}", headers=planner).json()
    assert [row["order_no"] for row in detail["parameters"]["orders"]] == ["MO-T3"]

    # Then a grant for their own place hides the other plant and refuses a forged selection
    db.execute(
        text("update user_role set scope_location = :loc where user_id = :uid and role = 'Planner'"),
        {"loc": LOC, "uid": world.uid("planner")},
    )
    db.commit()
    scoped = client.get("/api/mrp/run-options", headers=planner).json()
    assert [place["code"] for place in scoped["locations"]] == [LOC]
    assert {row["order_no"] for row in scoped["orders"]} == {ORDER, "MO-T2"}
    refused = client.post("/api/mrp/run", headers=planner, json={"location": other})
    assert refused.status_code == 403 and other in refused.json()["detail"]


def test_mrp_sizes_counted_lots_up_and_keeps_meter_stock_fractional(world: World) -> None:
    # Given a fractional component need in each type of unit
    db = world.db
    db.execute(text("update item set base_uom = 'MTR' where code = :item"), {"item": PART_A})
    db.execute(text("update item set base_uom = 'SET' where code = :item"), {"item": PART_B})
    db.execute(
        text("update bom_line set qty_per = 1.236, uom = 'MTR' where component_item_code = :item"), {"item": PART_A}
    )
    db.execute(
        text("update bom_line set qty_per = 1.236, uom = 'SET' where component_item_code = :item"), {"item": PART_B}
    )
    db.execute(
        text("update po set status = 'sent' where no in (:a, :b)"), {"a": f"PO-T-{PART_A}", "b": f"PO-T-{PART_B}"}
    )
    db.commit()

    # When MRP plans and releases them, then the physical purchase quantities follow each unit
    done = service.run(db, world.actor)
    lines = {line["item_code"]: line for line in done["lines"]}
    assert D(lines[PART_A]["release_qty"]) == D("12.36")
    assert D(lines[PART_B]["release_qty"]) == D("13")
    service.release(db, done["no"], world.actor)
    stored = db.execute(text("select item_code, sum(base_qty) from material_requirement group by item_code")).all()
    assert dict(stored)[PART_A] == D("12.36")
    assert dict(stored)[PART_B] == D("13")


def test_an_acknowledged_order_counts_only_when_it_is_promised_in_time(world: World) -> None:
    lines = _run(world)["lines"]

    late = _line(lines, PART_A)  # promised 9 December, needed 7 December
    in_time = _line(lines, PART_B)  # promised 4 December, needed 7 December
    assert (D(str(late["gross"])), D(str(late["incoming"])), D(str(late["net"]))) == (D(40), D(0), D(40))
    assert (D(str(in_time["gross"])), D(str(in_time["incoming"])), D(str(in_time["net"]))) == (D(20), D(8), D(12))


def test_the_explosion_walks_the_working_calendar_back(world: World) -> None:
    lines = _run(world)["lines"]

    pump, sub, shared = _line(lines, PUMP), _line(lines, SUBS), _line(lines, SHARED)
    # the plant works Monday to Saturday: two working days before Monday 14 December is Friday the 11th
    assert (pump["need_date"], pump["lead_days"], pump["order_by"]) == ("2026-12-14", 2, "2026-12-11")
    assert (sub["need_date"], sub["order_by"]) == ("2026-12-11", "2026-12-08")  # three more working days
    assert shared["need_date"] == "2026-12-08"  # the earliest of its two claims
    assert _line(lines, PART_A)["order_by"] == "2026-12-02"  # five working days before, over the Sunday
    assert pump["make_or_buy"] == "make" and sub["make_or_buy"] == "make"


def test_release_writes_net_requirements_asks_for_the_request_and_proposes_the_check(world: World) -> None:
    run = _run(world)

    out = service.release(world.db, str(run["no"]), world.actor)

    requirements = {
        r["item_code"]: (r["basis"], D(r["qty"]), r["need_by"].isoformat(), r["location_code"], r["source_doc_no"])
        for r in world.db.execute(
            text(
                "select item_code, basis, qty, need_by, location_code, source_doc_no, mrp_run_id "
                "from material_requirement order by item_code"
            )
        ).mappings()
    }
    # every buy line with something to buy is a requirement, net of the stock the plan already counted
    assert requirements == {
        PART_A: ("net", D(40), "2026-12-08", LOC, run["no"]),
        PART_B: ("net", D(12), "2026-12-08", LOC, run["no"]),
        SHARED: ("net", D(29), "2026-12-08", LOC, run["no"]),
    }
    # the make lines stay planned and are reported, never requested
    assert {m["item_code"] for m in out["make"]} == {PUMP, SUBS}  # type: ignore[union-attr]
    # the material request is the one the flow already knows, and the storekeeper has a proposal to look at
    (mr,) = out["material_requests"]  # type: ignore[misc]
    head = (
        world.db.execute(text("select order_no, source_kind, status from material_request where no = :n"), {"n": mr})
        .mappings()
        .one()
    )
    assert (head["order_no"], head["source_kind"], head["status"]) == (f"{run['no']}/{LOC}", "mrp", "open")
    assert len(out["checks"]) == 1  # type: ignore[arg-type]
    check = world.db.execute(text("select no, mr_no, status from stock_check")).mappings().one()
    assert (check["no"], check["mr_no"], check["status"]) == (out["checks"][0], mr, "proposed")  # type: ignore[index]
    # a net line sets no free stock aside in place of buying: the store check shows the full quantity to buy
    assert {
        ln["item_code"]: D(ln["from_stock"])
        for ln in world.db.execute(text("select item_code, from_stock from stock_check_line")).mappings()
    } == {PART_A: D(0), PART_B: D(0), SHARED: D(0)}
    # and the run says it was released
    released = world.db.execute(text("select status, released_at from mrp_run where no = :n"), {"n": run["no"]}).one()
    assert released[0] == "released" and released[1] is not None
    # the detail keeps what the release made, and each line names its request and its check
    detail = service.run_detail(world.db, str(run["no"]))
    assert detail["material_requests"] == out["material_requests"]
    assert detail["checks"] == out["checks"] and detail["released_at"] is not None
    per_line = {ln["item_code"]: (ln["request_no"], ln["check_no"]) for ln in detail["lines"]}  # type: ignore[index,union-attr]
    assert per_line[PART_A] == (mr, out["checks"][0])  # type: ignore[index]
    assert per_line[PUMP] == (None, None)  # a make line became nothing


def test_the_person_who_releases_a_plan_may_confirm_its_stock_check(world: World) -> None:
    # given one login that plans and runs the store (a small company), when it releases the MRP plan,
    # then it may confirm the store check: the quantities come from the production orders, not from its own ask
    run = _run(world)
    store = user(world.uid("store"))
    out = service.release(world.db, str(run["no"]), store)
    check_id = world.db.scalar(text("select id from stock_check where no = :no"), {"no": out["checks"][0]})  # type: ignore[index]

    head, _ = stock_check._load(world.db, int(check_id))  # type: ignore[arg-type]

    # the segregation-of-duties guard lets the releaser answer (it raised "was raised by you" before)
    assert stock_check._answer_permission(world.db, store, head, world.slug, business_today()) is None


def test_a_second_release_returns_the_original_references(world: World) -> None:
    # Given a released local plan
    run = _run(world)
    first = service.release(world.db, str(run["no"]), world.actor)

    # When the planner retries through the API
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    second = TestClient(app).post(f"/api/mrp/runs/{run['no']}/release", headers=planner)

    # Then the API returns the original result
    assert second.status_code == 200 and second.json() == first

    # and the second attempt added nothing
    assert world.db.execute(text("select count(*) from material_requirement")).scalar_one() == 3
    assert world.db.execute(text("select count(*) from material_request")).scalar_one() == 1


def test_a_superseded_run_cannot_be_released(world: World) -> None:
    first = _run(world)
    _run(world)

    with pytest.raises(service.MrpError, match="superseded"):
        service.release(world.db, str(first["no"]), world.actor)
    assert world.db.execute(text("select count(*) from material_requirement")).scalar_one() == 0


def test_release_says_so_when_nothing_is_short(world: World) -> None:
    # given a plan for a bought part the shelf already covers
    db = world.db
    db.execute(text("delete from production_order"))
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "select 'MO-T2', :item, 10, '2026-12-14', :loc, 'open', min(id) from demand_import"
        ),
        {"item": PART_A, "loc": LOC},
    )
    db.commit()
    post_count(db, world.uid("store"), PART_A, LOC, D(100), "plenty for the refusal test")
    run = _run(world)

    # when the planner releases it
    with pytest.raises(service.MrpError, match="(?i)nothing is short"):
        service.release(db, str(run["no"]), world.actor)

    # then nothing was written and the run still waits
    assert db.execute(text("select count(*) from material_requirement")).scalar_one() == 0
    assert db.execute(text("select status from mrp_run where no = :n"), {"n": run["no"]}).scalar_one() == "done"


def test_the_api_takes_an_empty_body_and_shows_what_the_release_made(world: World) -> None:
    world.db.execute(text("update autonomy_setting set level = 'off' where decision_type = 'planning.trigger'"))
    world.db.commit()
    client = TestClient(app)
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    admin = {"Authorization": f"Bearer {create_access_token(world.uid('admin'), world.slug, 'Admin')}"}
    store = {"Authorization": f"Bearer {create_access_token(world.uid('store'), world.slug, 'Store')}"}

    # no body at all, then an empty object: both run the plan
    first = client.post("/api/mrp/run", headers=planner)
    assert first.status_code == 200, first.text
    second = client.post("/api/mrp/run", headers=planner, json={})
    assert second.status_code == 200, second.text
    assert first.json()["no"] == "MRP-2627-0001" and second.json()["no"] == "MRP-2627-0002"
    empty = client.post("/api/mrp/run", headers={**planner, "Content-Type": "application/json"}, content=b"")
    assert empty.status_code == 200, empty.text  # an empty body with JSON said, as a browser fetch sends it
    assert empty.json()["no"] == "MRP-2627-0003"

    # one production order by name, and a plan that is not there refused in plain words
    third = client.post("/api/mrp/run", headers=planner, json={"plan": ORDER})
    assert third.status_code == 200, third.text
    no = third.json()["no"]
    missing = client.post("/api/mrp/run", headers=planner, json={"plan": "MO-NOPE"})
    assert missing.status_code == 422 and "no open production order MO-NOPE" in missing.json()["detail"]
    assert (
        client.post("/api/mrp/run", headers=store).status_code == 403
    )  # the store reads the master data, never runs MRP

    # before the release the detail says nothing was made, and the run before it is superseded
    before = client.get(f"/api/mrp/runs/{no}", headers=planner).json()
    assert before["material_requests"] == [] and before["checks"] == [] and before["released_at"] is None
    assert before["trigger_mode"] == "manual" and before["released_by"] is None and before["store_checks"] == []
    assert {ln["request_no"] for ln in before["lines"]} == {None}
    assert client.get("/api/mrp/runs/MRP-2627-0002", headers=planner).json()["status"] == "superseded"

    assert client.post("/api/mrp/run", headers=admin).status_code == 403
    assert client.post(f"/api/mrp/runs/{no}/release", headers=admin).status_code == 403
    released = client.post(f"/api/mrp/runs/{no}/release", headers=planner).json()
    assert set(released) == {
        "material_requests",
        "checks",
        "store_checks",
        "trigger_mode",
        "make",
        "carried",
        "released",
        "held",
    }
    assert released["carried"] == {}  # nothing was released before this run
    assert released["trigger_mode"] == "manual"
    (check_no,) = released["checks"]
    assert released["store_checks"] == [{"no": check_no, "status": "proposed", "owner": "Sunil Pawar"}]

    # and after it the panel survives a reload
    after = client.get(f"/api/mrp/runs/{no}", headers=planner).json()
    assert after["by"] and after["released_at"]
    assert after["released_by"] == {"kind": "user", "name": "Prasad Kale"}
    assert after["trigger_mode"] == "manual" and after["store_checks"] == released["store_checks"]
    assert after["material_requests"] == released["material_requests"]
    assert after["checks"] == released["checks"]
    bought = [ln for ln in after["lines"] if ln["make_or_buy"] == "buy"]
    assert {ln["request_no"] for ln in bought} == set(released["material_requests"])
    assert {ln["check_no"] for ln in bought} == set(released["checks"])
    assert after["parameters"]["orders"][0]["order_no"] == ORDER

    runs = client.get("/api/mrp/runs", headers=planner).json()
    assert runs[0]["no"] == no and runs[0]["status"] == "released" and runs[0]["lines"] == 5
    assert client.get("/api/mrp/items/PART-A1", headers=planner).json()["make_or_buy"] == "buy"
    assert {b["parent_item_code"] for b in client.get("/api/mrp/boms", headers=planner).json()} == {PUMP, SUBS}
    assert client.get("/api/mrp/runs/NOPE", headers=planner).status_code == 404
    assert client.get("/api/mrp/items/NOPE", headers=planner).status_code == 404


def test_run_detail_recovers_a_historical_autopilot_release(world: World) -> None:
    # Given an automatic release whose original result predates the new metadata.
    world.db.execute(text("update autonomy_setting set level = 'auto' where decision_type = 'planning.trigger'"))
    world.db.commit()
    no = str(_run(world)["no"])
    released = service.release(world.db, no, autopilot.ACTOR)
    world.db.execute(
        text("update mrp_run set release_result = release_result - 'trigger_mode' - 'store_checks' where no = :no"),
        {"no": no},
    )
    world.db.execute(text("update autonomy_setting set level = 'off' where decision_type = 'planning.trigger'"))
    world.db.commit()

    # When the planner opens the historical run after the setting changes.
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    response = TestClient(app).get(f"/api/mrp/runs/{no}", headers=planner)

    # Then release attribution comes from the audit event, and the check still has its owner.
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["by"] == "Prasad Kale"
    assert detail["released_by"] == {"kind": "autopilot", "name": "Autopilot"}
    assert detail["trigger_mode"] == "automatic" and detail["released_at"]
    assert detail["store_checks"] == released["store_checks"]


def test_a_planner_cannot_run_or_release_when_the_erp_sends_its_own_mrp(world: World) -> None:
    # Given a run made while MRP ran here, and then a switch to an ERP that plans material and sends its MRP results
    run = _run(world)
    _mode(world.db, "erp", enabled=True)
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    client = TestClient(app)

    # When the planner runs MRP again or releases that run
    ran = client.post("/api/mrp/run", headers=planner)
    released = client.post(f"/api/mrp/runs/{run['no']}/release", headers=planner)

    # Then both are refused and nothing was planned or released
    assert (ran.status_code, ran.json()["code"]) == (409, "stage_conflict"), ran.text
    assert (released.status_code, released.json()["code"]) == (409, "stage_conflict"), released.text
    assert world.db.execute(text("select count(*) from mrp_run")).scalar_one() == 1
    assert world.db.execute(text("select count(*) from material_requirement")).scalar_one() == 0


@pytest.mark.parametrize("mode", ["off"])
def test_a_planner_can_run_and_release_in_off_mode(world: World, mode: str) -> None:
    # Given a planner and a tenant with the MRP stage off
    _mode(world.db, mode, enabled=True)
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    client = TestClient(app)

    # When the planner runs MRP and releases that run
    ran = client.post("/api/mrp/run", headers=planner)
    assert ran.status_code == 200, ran.text
    released = client.post(f"/api/mrp/runs/{ran.json()['no']}/release", headers=planner)

    # Then the planner's release creates net demand without an Autopilot decision
    assert released.status_code == 200, released.text
    assert released.json()["released"]
    assert world.db.execute(text("select count(*) from material_requirement")).scalar_one() == 3
    assert world.db.execute(text("select count(*) from autopilot_log where action = 'mrp.run'")).scalar_one() == 0


def test_messages_persist_and_bom_edits_leave_replay_unchanged(world: World) -> None:
    # Given an MRP run against the first version of the pump bill
    run = _run(world)
    db = world.db
    retained = db.execute(text("select input_snapshot from mrp_run where no = :no"), run).scalar_one()
    prior = mrp.plan(retained)

    # When an existing bill changes and history is read
    db.execute(text("update bom_line set qty_per = 10 where component_item_code = :item"), {"item": PART_A})
    db.commit()
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    response = TestClient(app).get(f"/api/mrp/runs/{run['no']}/exceptions", headers=planner)

    # Then the same exception shape and original input remain on record
    assert response.status_code == 200
    rows = response.json()["items"]
    assert len(rows) == run["exception_count"] and rows
    assert [row["id"] for row in rows] == sorted(row["id"] for row in rows)
    advised = next(row for row in rows if row["item_code"] == PART_A)
    assert advised == {
        "id": advised["id"],
        "run_no": run["no"],
        "line_no": advised["line_no"],
        "item_code": PART_A,
        "location": LOC,
        "source_ref": f"PO-T-{PART_A}/1",
        "kind": "bring_forward",
        "qty": "12.0000",
        "uom": "NOS",
        "current_due_on": "2026-12-09",
        "target_due_on": "2026-12-08",
        "firm": False,
        "inside_fence": False,
        "policy_revision": 1,
    }
    assert mrp.plan(db.execute(text("select input_snapshot from mrp_run where no = :no"), run).scalar_one()) == prior
    with pytest.raises(service.Conflict, match="Planning inputs changed"):
        service.release(db, str(run["no"]), world.actor)


def test_firming_is_scoped_idempotent_immutable_and_audited(world: World) -> None:
    # Given a local plan and the planner's scoped permission
    run = _run(world)
    line = _line(run["lines"], PART_A)
    no = run["no"]
    path = f"/api/mrp/runs/{no}/lines/{line['line_no']}/firm"
    planner = {
        "Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}",
        "Idempotency-Key": "firm-test",
    }
    store = {
        "Authorization": f"Bearer {create_access_token(world.uid('store'), world.slug, 'Store')}",
        "Idempotency-Key": "firm-test",
    }
    client = TestClient(app)

    # When the planner firms the calculated line and retries it
    assert client.post(path, json={"reason": "confirmed"}, headers=store).status_code == 403
    response = client.post(path, json={"reason": "confirmed"}, headers=planner)
    assert response.status_code == 201, response.text
    firm = response.json()

    # Then the original response is stable, changed bodies conflict and replanning counts firm supply once
    assert client.post(path, json={"reason": "confirmed"}, headers=planner).json() == firm
    assert client.post(path, json={"reason": "changed"}, headers=planner).status_code == 409
    second = _line(_run(world)["lines"], PART_A)
    assert second["firm_refs"] == [firm["source_ref"]] and second["release_qty"] == "0.0000"
    edit = {
        "revision": firm["revision"],
        "qty": firm["qty"],
        "due_on": firm["due_on"],
        "status": "unfirmed",
        "reason": "Return to planning",
    }
    revised = client.put(f"/api/mrp/firm-orders/{firm['id']}", json=edit, headers=planner)
    assert revised.status_code == 200 and revised.json()["revision"] == 2
    assert client.put(f"/api/mrp/firm-orders/{firm['id']}", json=edit, headers=planner).status_code == 409
    assert world.db.execute(text("select revision, status from mrp_firm_order order by revision")).all() == [
        (1, "firm"),
        (2, "unfirmed"),
    ]
    assert world.db.execute(text("select count(*) from audit_event where action like 'mrp.firm%'")).scalar_one() == 2


def test_versioned_setup_uses_business_date_scope_and_stale_revision(world: World) -> None:
    # Given the seeded baseline and the administrator setup router
    setup_app = FastAPI()
    setup_app.include_router(mrp_setup_api.router)
    client = TestClient(setup_app)
    admin = {"Authorization": f"Bearer {create_access_token(world.uid('admin'), world.slug, 'Admin')}"}
    path = "/api/setup/mrp-policy"
    before = client.get(path, headers=admin).json()
    edit = {
        "item_code": PART_A,
        "location": LOC,
        "policy": {"lot_mode": "fixed_pack", "fixed_lot": "12", "pack_qty": "8"},
        "effective_from": "2026-11-09",
        "expected_revision": before["revision"],
        "reason": "Order in supplier packs",
    }

    # When the scoped policy is published
    response = client.put(path, headers=admin, json=edit)

    # Then only the matching scope and date resolve it, and retrying the stale edit is refused
    assert response.status_code == 200, response.text
    assert client.get(path, headers=admin, params={"item_code": PART_A, "location": LOC}).json() == before
    resolved = client.get(path, headers=admin, params={"item_code": PART_A, "location": LOC, "on": "2026-11-09"}).json()
    assert resolved["revision"] == response.json()["revision"]
    assert resolved["policy"]["fixed_lot"] == "12.0000" and resolved["policy"]["pack_qty"] == "8.0000"
    assert client.put(path, headers=admin, json=edit).status_code == 409
    assert world.db.execute(text("select count(*) from setup_change where area = 'mrp_policy'")).scalar_one() == 1


def test_projects_survive_a_manual_shortage_and_purchase_request_copy(world: World) -> None:
    # Given a requester entering one stocked item for two projects and one unallocated demand
    db = world.db
    db.execute(text("insert into project (code, name, status) values ('P1', 'One', 'active'), ('P2', 'Two', 'active')"))
    db.execute(
        text("""
        update item set stocked = true, category_code = (select category_code from item where code = 'RM-08')
        where code = :item
        """),
        {"item": PART_A},
    )
    db.execute(text("update po set status = 'cancelled' where no = :po"), {"po": f"PO-T-{PART_A}"})
    db.commit()
    sensitive_writes = text("select count(*) from audit_event where action ~ '(invoice|bank|payment)'")
    before = db.execute(sensitive_writes).scalar_one()
    login = world.uid("planner")
    headers = {"Authorization": f"Bearer {create_access_token(login, world.slug, 'Planner')}"}
    client = TestClient(app)
    payload = {
        "need_by": "2026-11-20",
        "location": LOC,
        "lines": [
            {"item_code": PART_A, "qty": str(qty), "project_code": code}
            for qty, code in [(1, " P1 "), (2, "P2"), (3, " ")]
        ],
    }
    bad = {**payload, "lines": [{**payload["lines"][0], "project_code": "UNKNOWN"}]}
    assert client.post("/api/requisitions", headers=headers, json=bad).status_code == 422

    # When the store confirms the shortage and the buyer's request is copied
    response = client.post("/api/requisitions", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    (material_no,) = response.json()["material_request_nos"]
    assert db.execute(
        text("select project_code, need_qty from material_request_line where mr_no = :no order by line_no"),
        {"no": material_no},
    ).all() == [("P1", D(1)), ("P2", D(2)), (None, D(3))]
    check = db.execute(text("select id from stock_check where mr_no = :no"), {"no": material_no}).scalar_one()
    stock_check.confirm(db, user(world.uid("store")), check, submit=False)
    (no,) = db.execute(text("select distinct request_no from material_request_buy")).scalars()
    copied = client.post(f"/api/requisitions/{no}/copy", headers=headers)
    assert copied.status_code == 200, copied.text

    # Then each document retains the original per-project quantities
    for request_no in (no, copied.json()["id"]):
        detail = client.get(f"/api/requests/{request_no}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert [(row["project_code"], D(row["qty"])) for row in detail.json()["lines"]] == [
            ("P1", D(1)),
            ("P2", D(2)),
            (None, D(3)),
        ]

    assert db.execute(sensitive_writes).scalar_one() == before


def test_bom_import_rejects_a_cycle_in_active_and_draft_versions(world: World) -> None:
    from p2p.masters import bom_import

    # Given a proposed reverse edge to a currently selected pump BOM
    base = {
        "parent_item_code": SUBS,
        "version": "2",
        "line_no": "1",
        "component_item_code": PUMP,
        "qty_per": "1",
        "status": "active",
        "effective_from": "2026-11-01",
        "effective_to": "2026-11-25",
    }

    # When the active version would close a cycle during that interval
    rejected = bom_import.import_bom(world.db, world.actor, [base])

    # Then both statuses are checked before the cyclic version can be stored
    assert len(rejected.rejected) == 1 and "loops" in rejected.rejected[0][1]
    draft = bom_import.import_bom(world.db, world.actor, [{**base, "status": "draft"}])
    assert len(draft.rejected) == 1 and "loops" in draft.rejected[0][1]
    assert (
        world.db.execute(
            text("select effective_to from bom where parent_item_code = :item and version = 2"), {"item": SUBS}
        ).scalar_one_or_none()
        is None
    )


def test_versioned_supplier_shares_can_be_resolved_disabled_and_checked(world: World) -> None:
    from p2p.sourcing import mrp_shares

    # Given an administrator and two suppliers on a scoped rule
    setup_app = FastAPI()
    setup_app.include_router(mrp_setup_api.router)
    client = TestClient(setup_app)
    admin = {"Authorization": f"Bearer {create_access_token(world.uid('admin'), world.slug, 'Admin')}"}
    a, b = world.db.execute(text("select code from supplier where status = 'active' order by code limit 2")).scalars()
    path = "/api/setup/mrp-supplier-shares"
    rule = {
        "item_code": PART_A,
        "location": LOC,
        "reason": "Share by policy",
        "effective_from": "2026-11-06",
        "expected_revision": None,
        "shares": [{"supplier_code": a, "pct": "50"}, {"supplier_code": b, "pct": "50"}],
    }

    # When the rule is published and sourcing supplies live eligibility
    response = client.put(path, headers=admin, json=rule)
    assert response.status_code == 200, response.text
    revision = response.json()["revision"]
    good = mrp_shares.allocation_for(world.db, PART_A, LOC, D(3), business_today(), lambda code, qty: True)
    stop = mrp_shares.allocation_for(world.db, PART_A, LOC, D(3), business_today(), lambda code, qty: code == a)
    world.db.rollback()

    # Then sourcing receives the complete split or a stop, and an empty version disables the rule
    assert good["status"] == "ready" and good["revision"] == revision
    assert good["parts"] == [{"supplier_code": a, "qty": D("1.5")}, {"supplier_code": b, "qty": D("1.5")}]
    assert stop["status"] == "stop" and len(stop["parts"]) == 2
    disabled = client.put(path, headers=admin, json={**rule, "shares": [], "expected_revision": revision})
    assert disabled.status_code == 200, disabled.text
    assert (
        mrp_shares.allocation_for(world.db, PART_A, LOC, D(3), business_today(), lambda code, qty: True)["status"]
        == "no_rule"
    )


def test_a_run_and_its_exceptions_are_hidden_outside_planner_location(world: World) -> None:
    # Given a run and a planner whose grants now reach a different location
    saved = _run(world)
    db = world.db
    other = db.execute(
        text("select code from location where code <> :loc order by code limit 1"), {"loc": LOC}
    ).scalar_one()
    db.execute(
        text("update user_role set scope_location = :loc where user_id = :uid and role = 'Planner'"),
        {"loc": other, "uid": world.uid("planner")},
    )
    db.commit()
    headers = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}
    client = TestClient(app)

    # When the user reads history or tries to release the out-of-scope run
    path = f"/api/mrp/runs/{saved['no']}"

    # Then both history and writes are isolated by location
    assert client.get("/api/mrp/runs", headers=headers).json() == []
    assert client.get(path, headers=headers).status_code == 404
    assert client.get(f"{path}/exceptions", headers=headers).status_code == 404
    assert client.post(f"{path}/release", headers=headers).status_code == 404


def _guard_setting(world: World, key: str = release_guard.AUTO, value: str = "true") -> None:
    world.db.execute(
        text(
            "insert into app_setting (key, value) values (:key, :value) on conflict (key) do update set value = :value"
        ),
        {"key": key, "value": value},
    )
    world.db.commit()


@pytest.mark.parametrize("background", [False, True], ids=["operations", "background"])
def test_a_clean_run_releases_itself_and_creates_the_material_request(world: World, background: bool) -> None:
    # Given a clean plan with no past issues for its new items
    _guard_setting(world)

    # When Operations or the background planning job calls the MRP service
    run = service.run(world.db, audit.SYSTEM if background else world.actor)

    # Then the release has the same links as a manual release and records one reason for the trail
    assert run["status"] == "released"
    assert "no usage history" in run["release_guard"]["reason"]
    detail = service.run_detail(world.db, run["no"])
    assert detail["released_by"] == {"kind": "autopilot", "name": "Autopilot"}
    assert len(detail["material_requests"]) == 1 and detail["checks"]
    retry = service.release(world.db, run["no"], world.actor, idempotent=True)
    assert retry["material_requests"] == detail["material_requests"] == run["material_requests"]
    reasons = (
        world.db.execute(
            text("select reason from audit_event where entity_id = :n and action = :action"),
            {"n": run["no"], "action": release_guard.ACTION},
        )
        .scalars()
        .all()
    )
    assert reasons == [detail["release_guard"]["reason"]]


def test_a_run_above_the_value_limit_is_held_and_operations_can_release_by_hand(world: World) -> None:
    # Given a buy value above the default Rs 5,00,000 limit (the shared part: never ordered, so its standard price counts)
    _guard_setting(world)
    db = world.db
    db.execute(text("update item set standard_price = 25000 where code = :code"), {"code": SHARED})
    db.commit()

    # When the plan completes
    run = service.run(db, world.actor)

    # Then it has no material request, shows the reason, and can be released by Operations
    assert run["release_guard"]["status"] == "held"
    reason = run["release_guard"]["reason"]
    assert "above the Rs 5,00,000 limit" in reason
    assert run["material_requests"] == []
    assert db.execute(text("select count(*) from material_request")).scalar_one() == 0
    assert service.release(db, run["no"], world.actor)["material_requests"]
    detail = service.run_detail(db, run["no"])
    assert detail["status"] == "released" and detail["release_guard"]["reason"] == reason


def test_a_quantity_spike_is_held_against_six_months_of_usage(world: World) -> None:
    # Given one unit used recently and a much larger issue outside the six-month window
    _guard_setting(world)
    for movement, age, qty in (("SM-SPIKE-RECENT", 10, 1), ("SM-SPIKE-OLD", 200, 1000)):
        world.db.execute(
            text("""
            insert into stock_movement (id, item_code, location_code, date, type, qty, source)
            values (:id, :item, :loc, :day, 'issue', :qty, 'platform')
            """),
            {"id": movement, "item": PART_A, "loc": LOC, "day": business_today() - timedelta(days=age), "qty": qty},
        )
    world.db.commit()

    # When the plan asks for far more than three times the average month
    run = service.run(world.db, world.actor)

    # Then the excess quantity and item are recorded as the hold reason
    assert run["release_guard"]["status"] == "held"
    assert PART_A in run["release_guard"]["reason"] and "3× its average monthly use" in run["release_guard"]["reason"]


@pytest.mark.parametrize("duplicate", [False, True], ids=["changed", "duplicate"])
def test_a_changed_or_duplicated_production_order_is_held(world: World, duplicate: bool) -> None:
    # Given a previous run and a new import that changes or duplicates its production order
    service.run(world.db, world.actor)
    _guard_setting(world)
    row = {
        "order_no": ORDER,
        "product_code": PUMP,
        "qty": D(10 if duplicate else 11),
        "need_by": date(2026, 12, 14),
        "location_code": LOC,
    }
    outcomes, problems = demand.import_rows(
        world.db,
        world.actor,
        "production_order",
        [(1, row), (2, row)] if duplicate else [(1, row)],
        source="synthetic plan update",
        tenant=world.slug,
    )
    assert outcomes[1] == ("unchanged" if duplicate else "updated")
    assert not problems

    # When the next run is completed
    run = service.run(world.db, audit.SYSTEM)

    # Then the demand evidence keeps it with Operations
    assert run["release_guard"]["status"] == "held"
    expected = "has a duplicate" if duplicate else "changed since the previous run"
    assert f"production order {ORDER} {expected}" in run["release_guard"]["reason"]
    assert run["checks"] == []


def test_switching_off_mrp_auto_release_leaves_every_run_for_the_click(world: World) -> None:
    # Given an explicitly disabled setting
    _guard_setting(world, value="false")

    # When Operations and the background job both run the plan
    for actor in (world.actor, audit.SYSTEM):
        run = service.run(world.db, actor)

        # Then each run waits for a manual release
        assert run["status"] == "done" and run["release_guard"]["status"] == "manual"
        assert run["material_requests"] == []
    assert service.release(world.db, run["no"], world.actor)["material_requests"]


def test_a_shortage_inside_supplier_lead_time_is_held(world: World) -> None:
    # Given a buy item with a long lead time
    _guard_setting(world)
    world.db.execute(text("update item set default_lead_days = 99 where code = :code"), {"code": PART_A})
    world.db.commit()

    # When the plan runs
    run = service.run(world.db, world.actor)

    # Then Operations can see which shortage needs a buyer
    assert run["release_guard"]["status"] == "held"
    assert PART_A in run["release_guard"]["reason"] and "supplier lead time 99" in run["release_guard"]["reason"]


def test_a_bom_error_leaves_a_reviewable_run_without_a_release(world: World) -> None:
    # Given a made item without a bill in force
    _guard_setting(world)
    world.db.execute(text("update bom set status = 'draft' where parent_item_code = :code"), {"code": SUBS})
    world.db.commit()

    # When its bill cannot be exploded
    run = service.run(world.db, world.actor)

    # Then Operations can open the run and see what to fix before running it again
    detail = service.run_detail(world.db, run["no"])
    assert detail["parameters"]["planning_failed"] and detail["release_guard"]["status"] == "held"
    assert "has no bill of materials in force" in detail["release_guard"]["reason"]
    assert detail["material_requests"] == []
    with pytest.raises(service.Conflict, match="Fix the planning data"):
        service.release(world.db, run["no"], world.actor)
