"""The MRP sweep: one call plans every place with open production orders, one run per place netted only on that place's
stock and supply; a planner limited to a place sweeps only it; a place that cannot be planned does not stop the others;
items at their reorder point are listed and never requested by MRP; and the daily sweep runs only when switched on and
never when the ERP plans material. Same small pump plan as test_mrp_service."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import copy_demo_with_login_domain
from test_mrp_service import (  # noqa: F401 - company and world are the fixtures
    APEX,
    LOC,
    ORDER,
    PART_A,
    PART_B,
    PUMP,
    SHARED,
    SUBS,
    World,
    _guard_setting,
    _mode,
    company,
    world,
)

from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.mrp import jobs, service
from p2p.platform import demo, routing, tenants, users, worker
from p2p.platform.tokens import create_access_token
from p2p.receiving.stock import post_count

D = Decimal
SECOND = "MO-T9"


def _other(db: Session) -> str:
    return str(
        db.execute(
            text("select code from location where code <> :loc order by code limit 1"),
            {"loc": LOC},
        ).scalar_one()
    )


def _second_place(world: World, product: str = PUMP) -> str:
    """The same pump wanted at a second place, which has none of the first place's stock or orders."""
    other = _other(world.db)
    world.db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "select :no, :p, 10, '2026-12-14', :loc, 'open', min(id) from demand_import"
        ),
        {"no": SECOND, "p": product, "loc": other},
    )
    world.db.commit()
    return other


def _run_lines(db: Session, no: str) -> dict[str, dict[str, D]]:
    rows = db.execute(
        text(
            "select l.item_code, l.on_hand, l.incoming, l.net from mrp_line l join mrp_run r on r.id = l.run_id "
            "where r.no = :no"
        ),
        {"no": no},
    ).all()
    return {str(r[0]): {"on_hand": D(r[1]), "incoming": D(r[2]), "net": D(r[3])} for r in rows}


def _place(result: dict[str, object], code: str) -> dict[str, object]:
    sweep = result["sweep"]
    assert isinstance(sweep, dict)
    return next(p for p in sweep["places"] if p["location"] == code)


def _count(db: Session, table: str) -> int:
    return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - test table names


def test_one_call_plans_two_places_and_nets_each_only_on_its_own_stock(
    world: World,
) -> None:
    # Given open orders at the pump plant (six of the shared part on the shelf, part B on an order in time) and at a
    # second place with no stock and no orders
    db = world.db
    other = _second_place(world)

    # When the planner runs MRP without choosing a place
    result = service.run(db, world.actor)

    # Then both places are planned, one run each, and the answer says so place by place
    here, there = _place(result, LOC), _place(result, other)
    assert here["outcome"] == there["outcome"] == "planned"
    assert result["sweep"]["planned"] == 2 and result["sweep"]["failed"] == 0  # type: ignore[index]
    assert "no" not in result  # several runs: no single run stands for the sweep
    params = {
        str(r[0]): r[1] for r in db.execute(text("select no, parameters from mrp_run where status = 'done'")).all()
    }
    assert params[str(here["no"])]["location"] == LOC
    assert [o["order_no"] for o in params[str(here["no"])]["orders"]] == [ORDER]
    assert params[str(there["no"])]["location"] == other
    assert [o["order_no"] for o in params[str(there["no"])]["orders"]] == [SECOND]

    # and each line is netted on its own place: the plant's shelf and order count there, never at the second place
    plant, second = _run_lines(db, str(here["no"])), _run_lines(db, str(there["no"]))
    assert plant[SHARED]["on_hand"] > 0 and second[SHARED]["on_hand"] == 0
    assert plant[PART_B]["incoming"] > 0 and second[PART_B]["incoming"] == 0
    assert second[SHARED]["net"] > plant[SHARED]["net"]
    assert set(plant) == set(second) == {PUMP, SUBS, PART_A, PART_B, SHARED}


def test_a_planner_limited_to_one_place_sweeps_only_it(world: World) -> None:
    # Given open orders at two places and a planner whose role reaches only the pump plant
    db = world.db
    other = _second_place(world)
    db.execute(
        text("update user_role set scope_location = :loc where user_id = :uid and role = 'Planner'"),
        {"loc": LOC, "uid": world.uid("planner")},
    )
    db.commit()
    planner = {"Authorization": f"Bearer {create_access_token(world.uid('planner'), world.slug, 'Planner')}"}

    # When the planner runs MRP over everything through the screen's call
    response = TestClient(app).post("/api/mrp/run", headers=planner, json={})

    # Then only the plant is planned, and it reads as that one run
    assert response.status_code == 200, response.text
    body = response.json()
    assert [p["location"] for p in body["sweep"]["places"]] == [LOC]
    assert body["location"] == LOC and body["no"]
    planned = db.execute(text("select distinct parameters->>'location' from mrp_run")).scalars().all()
    assert planned == [LOC] and other not in planned


def test_sweeping_twice_supersedes_and_buys_nothing_twice(world: World) -> None:
    # Given a sweep over two places whose runs were released by hand
    db = world.db
    other = _second_place(world)
    first = service.run(db, world.actor)
    for code in (LOC, other):
        service.release(db, str(_place(first, code)["no"]), world.actor)
    requirements, requests = (
        _count(db, "material_requirement"),
        _count(db, "material_request"),
    )
    assert requirements > 0 and requests == 2  # one material request per place

    # When MRP sweeps again
    second = service.run(db, world.actor)

    # Then the first runs stay released, the new ones see the released needs as already being bought, and releasing
    # them adds nothing
    statuses = dict(db.execute(text("select no, status from mrp_run")).tuples().all())
    for code in (LOC, other):
        assert statuses[str(_place(first, code)["no"])] == "released"
        assert statuses[str(_place(second, code)["no"])] == "done"
        lines = _run_lines(db, str(_place(second, code)["no"]))
        assert all(line["net"] == 0 for item, line in lines.items() if item in (PART_A, PART_B, SHARED))
        try:
            service.release(db, str(_place(second, code)["no"]), world.actor)
        except service.MrpError:
            db.rollback()  # nothing to buy may also be refused in words: either way nothing new is written
    assert (_count(db, "material_requirement"), _count(db, "material_request")) == (
        requirements,
        requests,
    )


def test_a_sweep_with_nothing_short_releases_nothing_and_does_not_fail(
    world: World,
) -> None:
    # Given automatic release on, two places, and every bought part on the shelf at both
    db = world.db
    other = _second_place(world)
    _guard_setting(world)
    db.execute(text("update location set is_stock_location = true where code = :c"), {"c": other})
    db.commit()
    for place in (LOC, other):
        for item in (PART_A, PART_B, SHARED):
            post_count(
                db,
                world.uid("store"),
                item,
                place,
                D(1000),
                "plenty for the sweep test",
            )

    # When MRP sweeps
    result = service.run(db, world.actor)

    # Then both places are planned with no buy line short, and nothing was released or requested
    for code in (LOC, other):
        place = _place(result, code)
        assert place["outcome"] == "planned" and place["short"] == 0
        assert place["material_requests"] == []
    assert _count(db, "material_requirement") == 0 and _count(db, "material_request") == 0


def test_a_place_that_cannot_be_planned_does_not_stop_the_other(world: World) -> None:
    # Given the second place wants a made item that has no bill of materials in force
    db = world.db
    db.execute(
        text(
            "insert into item (code, name, base_uom, purchase_uom, make_or_buy, active) "
            "values ('PUMP-T9', 'Pump with no bill', 'NOS', 'NOS', 'make', true)"
        )
    )
    db.commit()
    other = _second_place(world, "PUMP-T9")

    # When MRP sweeps
    result = service.run(db, world.actor)

    # Then the plant is planned and the second place is reported with the reason, in words
    assert _place(result, LOC)["outcome"] == "planned"
    failed = _place(result, other)
    assert failed["outcome"] == "failed" and "PUMP-T9, which is made but has no bill of materials" in str(
        failed["detail"]
    )
    assert result["sweep"]["failed"] == 1  # type: ignore[index]
    planned = db.execute(text("select distinct parameters->>'location' from mrp_run")).scalars().all()
    assert planned == [LOC]
    sweep_audit = db.execute(text("select after from audit_event where action = 'mrp.sweep'")).scalar_one()
    assert other in sweep_audit["failed"]

    # and when that is the only place left to plan, the sweep is refused with the same reason
    db.execute(
        text("update production_order set status = 'cancelled' where order_no = :o"),
        {"o": ORDER},
    )
    db.commit()
    with pytest.raises(service.MrpError, match="no bill of materials"):
        service.run(db, world.actor)


def test_items_at_the_reorder_point_are_listed_and_mrp_requests_none(
    world: World,
) -> None:
    # Given the shared part at the plant (a stocked item of a category) has six free and a reorder point of ten
    db = world.db
    db.execute(
        text("update item set category_code = (select min(code) from item_category) where code = :c"), {"c": SHARED}
    )
    db.execute(
        text(
            "update item_location set reorder_policy = 'minmax', reorder_point = 10, max_qty = 50 "
            "where item_code = :c and location_code = :loc"
        ),
        {"c": SHARED, "loc": LOC},
    )
    db.commit()
    requests_before = _count(db, "request")

    # When MRP sweeps
    result = service.run(db, world.actor)

    # Then the result lists it as at its reorder point, says MRP does not request it, and no request was made
    sweep = result["sweep"]
    assert isinstance(sweep, dict)
    found = next(r for r in sweep["reorder_points"] if r["item_code"] == SHARED and r["location"] == LOC)
    assert (D(found["free"]), D(found["reorder_point"]), found["status"]) == (
        D(6),
        D(10),
        "reorder",
    )
    assert "MRP does not request them" in sweep["reorder_note"]
    assert _count(db, "request") == requests_before


def test_the_daily_sweep_is_off_by_default_and_runs_when_switched_on(
    world: World,
) -> None:
    # Given a company that has not switched the daily MRP run on
    db = world.db
    morning = datetime(2026, 12, 18, 5, 0, tzinfo=IST)

    # Then nothing is queued and the job does nothing
    assert jobs.schedule(db, world.slug) is None
    assert jobs.run_daily(db, world.slug, now=morning) is None
    assert _count(db, "mrp_run") == 0

    # When the setting is switched on, the run is queued for its hour, India time
    _guard_setting(world, jobs.SETTING, "true")
    job_id = jobs.schedule(db, world.slug, now=datetime(2026, 12, 17, 18, 0, tzinfo=UTC))
    assert job_id is not None
    with tenants.control_engine().begin() as c:
        run_at = c.execute(text("select run_at from job where id = :i"), {"i": job_id}).scalar_one()
    assert run_at.astimezone(IST) == morning

    # and the worker runs it: every place planned as the system, and the next morning's run queued
    with tenants.control_engine().begin() as c:
        c.execute(text("update job set status = 'running' where id = :i"), {"i": job_id})  # as the worker claims it
    worker.HANDLERS[jobs.JOB](worker.JobContext(job_id, world.slug, {}, morning.astimezone(UTC)))
    db.rollback()
    runs = db.execute(text("select run_by, status from mrp_run")).all()
    assert runs == [(None, "done")]
    with tenants.control_engine().begin() as c:
        queued = (
            c.execute(
                text("select run_at from job where tenant_slug = :t and kind = :k and status = 'queued'"),
                {"t": world.slug, "k": jobs.JOB},
            )
            .scalars()
            .all()
        )
    assert [q.astimezone(IST) for q in queued] == [datetime(2026, 12, 19, 5, 0, tzinfo=IST)]

    # and switching it off takes the queued run away
    _guard_setting(world, jobs.SETTING, "false")
    assert jobs.schedule(db, world.slug) is None
    with tenants.control_engine().begin() as c:
        left = c.execute(
            text("select count(*) from job where tenant_slug = :t and kind = :k and status = 'queued'"),
            {"t": world.slug, "k": jobs.JOB},
        ).scalar_one()
    assert left == 0


def test_the_daily_sweep_is_refused_when_the_erp_plans_material(world: World) -> None:
    # Given the daily run switched on in a company whose ERP sends its own MRP results
    db = world.db
    _guard_setting(world, jobs.SETTING, "true")
    _mode(db, "erp", enabled=True)

    # When the morning's job runs
    outcome = jobs.run_daily(db, world.slug, now=datetime(2026, 12, 18, 5, 0, tzinfo=IST))

    # Then nothing is planned and the refusal is recorded
    assert outcome is not None and outcome["skipped"] == "stage_conflict"
    assert _count(db, "mrp_run") == 0
    reason = db.execute(text("select reason from audit_event where action = 'mrp.sweep_skipped'")).scalar_one()
    assert "ERP plans material" in reason


def test_another_company_neither_sees_nor_is_swept_by_this_ones_mrp(
    world: World, control_db: str, tmp_path: Path
) -> None:
    # Given a second company with the same demo data and its own planner
    slug = "mrpb" + uuid.uuid4().hex[:8]
    profile = demo.company("apex")
    domain = copy_demo_with_login_domain(profile, APEX, tmp_path / "second", slug)
    demo.reset_company(profile, tmp_path / "second", credentials=None, slug=slug, state="setup")
    try:
        other_uid = users.user_id_by_email(slug, f"planner@{domain}")
        assert other_uid is not None
        with Session(routing.engine_for(slug)) as other_db:
            before = set(other_db.execute(text("select no from mrp_run")).scalars())

        # When this company sweeps, by hand and through its daily job
        result = service.run(world.db, world.actor)
        no = str(result["no"])
        _guard_setting(world, jobs.SETTING, "true")
        jobs.run_daily(world.db, world.slug, now=datetime(2026, 12, 18, 5, 0, tzinfo=IST))

        # Then the other company has no new run, and its planner cannot read this company's run
        with Session(routing.engine_for(slug)) as other_db:
            assert set(other_db.execute(text("select no from mrp_run")).scalars()) == before
        assert no not in before
        headers = {"Authorization": f"Bearer {create_access_token(other_uid, slug, 'Planner')}"}
        client = TestClient(app)
        assert client.get(f"/api/mrp/runs/{no}", headers=headers).status_code == 404
        assert no not in {r["no"] for r in client.get("/api/mrp/runs", headers=headers).json()}
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
