"""The edges of the ERP -> MRP flow, each with the sentence a planner or an administrator is shown.

A second run after the ERP changes the plan supersedes the first and releases once; a made item with no bill of
materials, a bill that loops and a plan with nothing in it are refused by name and store nothing; a part with no lead
time is ordered the day it is needed; and a sync that breaks halfway is `failed` with its note, keeps what it loaded,
writes nothing half of the entity that broke, and Retry pulls that one entity again without duplicating the rest.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import copy_demo_with_login_domain
from test_erp_sync import OPEN_POS, Shop, _write
from test_mrp_service import (  # the company, its small pump and the helpers that fill it
    APEX,
    LOC,
    ORDER,
    PART_A,
    PART_B,
    PUMP,
    SHARED,
    SUBS,
    World,
    _boms,
    _clear,
    _items,
    _line,
    _orders,
    _plan,
    _stock,
)

from p2p.erp import sync
from p2p.mrp import service
from p2p.platform import demo, routing, tenants
from p2p.platform.sod import user

D = Decimal


@pytest.fixture(scope="module")
def company(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    slug = "edge" + uuid.uuid4().hex[:8]
    profile = demo.company("apex")
    dataset = tmp_path_factory.mktemp("edge") / "apex-dataset"
    login_domain = copy_demo_with_login_domain(profile, APEX, dataset, slug)
    demo.reset_company(profile, dataset, credentials=None, slug=slug, state="setup")
    with Session(routing.engine_for(slug)) as session:
        yield World(slug, session, login_domain)
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


@pytest.fixture
def world(company: World) -> World:
    """The plan as `test_mrp_service` writes it: a pump of ten, its sub-assembly, three bought parts, stock and orders."""
    db = company.db
    _clear(db)
    _items(db)
    _boms(db)
    _plan(db)
    db.commit()
    _stock(company)
    _orders(db)
    return company


@pytest.fixture
def shop(control_db: str, tmp_path: Path) -> Iterator[Shop]:
    made = Shop(tmp_path)
    yield made
    made.db.close()
    routing.clear_engine_cache()


# ---- 1. a second run after the ERP changes the plan --------------------------------------------------------------


def test_a_second_run_after_the_erp_raised_the_plan_supersedes_the_first_and_releases_once(world: World) -> None:
    db = world.db
    first = service.run(db, world.actor)
    assert _line(first["lines"], PART_A)["gross"] == "40.0000"  # type: ignore[arg-type]

    # when the ERP raises the order by five pumps and the planner runs MRP again
    moved = sync.plan_change(db, world.actor, product_code=PUMP, qty_delta=D(5))
    assert (moved["order_no"], moved["qty"]) == (ORDER, "15")
    second = service.run(db, world.actor)

    # then the first run is superseded, kept exactly as it was, and the new lines carry the raised plan
    assert dict(db.execute(text("select no, status from mrp_run")).all()) == {
        first["no"]: "superseded",
        second["no"]: "done",
    }
    assert _line(first["lines"], PART_A)["gross"] == "40.0000"  # type: ignore[arg-type]  # never edited
    grown = {ln["item_code"]: ln for ln in second["lines"]}  # type: ignore[union-attr]
    assert (D(grown[PART_A]["gross"]), D(grown[PART_A]["net"])) == (D(60), D(60))  # 4 per sub-assembly x 15
    assert (D(grown[PART_B]["gross"]), D(grown[PART_B]["net"])) == (D(30), D(22))  # 8 promised in time
    assert (D(grown[SHARED]["gross"]), D(grown[SHARED]["net"])) == (D(45), D(44))  # 3 x 15 + 5 safety - 6 usable
    assert D(grown[PUMP]["gross"]) == D(15)

    # when the latest run is released, only its three buy lines become requirements: nothing is bought twice
    second_id = db.execute(text("select id from mrp_run where no = :n"), {"n": second["no"]}).scalar_one()
    out = service.release(db, str(second["no"]), world.actor)
    requirements = {
        r["item_code"]: (D(r["qty"]), r["mrp_run_id"])
        for r in db.execute(text("select item_code, qty, mrp_run_id from material_requirement")).mappings()
    }
    assert requirements == {PART_A: (D(60), second_id), PART_B: (D(22), second_id), SHARED: (D(44), second_id)}
    assert len(out["material_requests"]) == 1 and len(out["checks"]) == 1  # type: ignore[arg-type]
    # no stock is set aside by a release: the store check proposes and a storekeeper confirms
    assert db.execute(text("select count(*) from stock_check_line where from_stock <> 0")).scalar_one() == 0

    # and the superseded run cannot be released a second time, so its requirements are never written again
    with pytest.raises(service.MrpError, match="superseded"):
        service.release(db, str(first["no"]), world.actor)
    assert db.execute(text("select count(*) from material_requirement")).scalar_one() == 3
    assert db.execute(text("select count(*) from material_request")).scalar_one() == 1
    with pytest.raises(service.MrpError, match="already with the store"):
        service.release(db, str(second["no"]), world.actor)
    assert db.execute(text("select count(*) from material_requirement")).scalar_one() == 3


# ---- 2. an item with no bill of materials -----------------------------------------------------------------------


def test_a_made_item_with_no_bill_of_materials_refuses_the_run_by_name(world: World) -> None:
    db = world.db
    db.execute(text("delete from production_order"))
    db.execute(
        text(
            "insert into item (code, name, base_uom, purchase_uom, moq, standard_price, default_lead_days, "
            "make_or_buy, lot_size_min, low_level_code, active) "
            "values ('PUMP-TNB', 'Pump with no bill', 'NOS', 'NOS', 1, 100, 2, 'make', 0, 0, true)"
        )
    )
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "select 'MO-TNB', 'PUMP-TNB', 4, '2026-12-14', :loc, 'open', min(id) from demand_import"
        ),
        {"loc": LOC},
    )
    db.commit()

    # when the planner runs MRP, the run says which item cannot be exploded, in words
    with pytest.raises(service.MrpError) as raised:
        service.run(db, world.actor)
    message = str(raised.value)
    assert "MO-TNB" in message and "PUMP-TNB" in message
    assert "no bill of materials" in message
    assert "mark PUMP-TNB as bought" in message

    # and nothing was stored: no empty run on the screen, no lines
    assert db.execute(text("select count(*) from mrp_run")).scalar_one() == 0
    assert db.execute(text("select count(*) from mrp_line")).scalar_one() == 0
    assert service.runs(db) == []


# ---- 3. an item with no lead time -------------------------------------------------------------------------------


def test_a_part_with_no_lead_time_is_ordered_the_day_it_is_needed(world: World) -> None:
    db = world.db
    db.execute(text("update item set default_lead_days = null where code = :c"), {"c": PART_A})
    db.execute(text("update item set default_lead_days = 0 where code = :c"), {"c": PART_B})
    db.commit()

    lines = service.run(db, world.actor)["lines"]

    # a null and a zero lead time are one thing: order it on the day the plant needs it, not before
    for item in (PART_A, PART_B):
        ln = _line(lines, item)  # type: ignore[arg-type]
        assert (ln["lead_days"], ln["order_by"]) == (0, ln["need_date"])
        assert ln["need_date"] == "2026-12-08"  # the sub-assembly's order-by date


# ---- 4. a bill of materials that loops -------------------------------------------------------------------------


def test_a_bill_of_materials_that_loops_refuses_the_run_and_names_the_loop(world: World) -> None:
    db = world.db
    # given a sub-assembly whose bill asks for the pump that contains it
    sub = db.execute(text("select id from bom where parent_item_code = :p"), {"p": SUBS}).scalar_one()
    db.execute(
        text(
            "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
            "values (:b, 9, :c, 1, 'NOS', 0)"
        ),
        {"b": sub, "c": PUMP},
    )
    db.commit()

    # when the planner runs MRP, the run is refused with the items that come round again
    with pytest.raises(service.MrpError) as raised:
        service.run(db, world.actor)
    assert str(raised.value) == f"the bill of materials loops: {PUMP} -> {SUBS} -> {PUMP}"

    # and nothing was stored
    assert db.execute(text("select count(*) from mrp_run")).scalar_one() == 0
    assert service.runs(db) == []


# ---- 5. zero demand ---------------------------------------------------------------------------------------------


def test_a_run_with_no_open_production_order_is_refused_and_leaves_no_run(world: World) -> None:
    db = world.db
    db.execute(text("delete from production_order"))
    db.commit()

    with pytest.raises(service.MrpError, match="nothing to plan: no open production order"):
        service.run(db, world.actor)
    with pytest.raises(service.MrpError, match=f"there is no open production order {ORDER}"):
        service.run(db, world.actor, plan=ORDER)

    # nothing is stored and no empty run appears on the screen
    assert db.execute(text("select count(*) from mrp_run")).scalar_one() == 0
    assert service.runs(db) == []


# ---- 6. a BOM loop in what the ERP sends ------------------------------------------------------------------------


def test_a_bill_of_materials_that_loops_is_refused_by_the_sync_with_the_loop_in_the_reason(shop: Shop) -> None:
    shop.sync()  # the good bills: PMP-100 -> SMA-MOT, RM-06 and SMA-MOT -> RM-07

    # when the ERP sends a second version of the motor assembly that asks for the pump made from it
    _write(
        shop.folder,
        bom=[
            {"parent_item_code": "SMA-MOT", "version": "2", "effective_from": "2026-01-01", "status": "active",
             "line_no": "10", "component_item_code": "PMP-100", "qty_per": "1.0000", "uom": "NOS", "scrap_pct": "0"},
        ],
    )  # fmt: skip
    result = shop.sync(entities=["bom"])

    # then the row is refused with the loop named, and the bill already here is untouched
    assert result["counts"]["bom"] == {"loaded": 0, "updated": 0, "rejected": 1}
    (record,) = shop.records(result["run_id"])
    assert record["outcome"] == "rejected"
    assert record["reason"] == "The bill of materials loops: SMA-MOT → PMP-100 → SMA-MOT."
    assert shop.db.execute(text("select count(*) from bom where version = 2")).scalar_one() == 0
    assert shop.db.execute(text("select count(*) from bom_line")).scalar_one() == 3


# ---- 7. a sync that fails halfway -------------------------------------------------------------------------------


def test_a_sync_that_fails_halfway_is_failed_and_retry_loads_only_what_it_lost(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.taxed()
    _write(shop.folder, pos=OPEN_POS)

    def breaks_after_writing(db: Session, actor: Any, rows: Any, **kwargs: Any) -> Any:
        db.execute(  # a row written before the pull breaks: it must go with the failure
            text(
                "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
                "values ('PO-HALF', 'SUP-001', 'PLT', 'draft', 0, 0)"
            )
        )
        raise RuntimeError("the ERP dropped the line")

    monkeypatch.setattr(sync.open_orders, "record", breaks_after_writing)
    result = shop.sync()

    # then the run is partial with a note naming what could not be loaded
    assert result["status"] == "partial"
    assert result["counts"]["open_po"] == {"loaded": 0, "updated": 0, "rejected": 1}
    run = sync.run_detail(shop.db, result["run_id"])
    assert (run["status"], sync.list_runs(shop.db)[0]["status"]) == ("partial", "partial")
    assert run["note"] == "the open orders could not be loaded: the ERP dropped the line"

    # what was loaded before it is there, the entities after it still ran, and nothing of the broken one was kept
    assert shop.db.execute(text("select count(*) from item")).scalar_one() == 4
    assert shop.db.execute(text("select count(*) from bom_line")).scalar_one() == 3
    assert shop.db.execute(text("select count(*) from stock_level")).scalar_one() == 2
    assert shop.db.execute(text("select count(*) from production_order")).scalar_one() == 1
    assert shop.db.execute(text("select count(*) from po")).scalar_one() == 0  # PO-HALF went with the failure

    # when the administrator retries, only the entity that failed is pulled again, and it adds nothing twice
    monkeypatch.undo()
    items_before = shop.db.execute(text("select count(*) from item")).scalar_one()
    retried = sync.retry(shop.db, user(shop.admin), result["run_id"])
    assert retried["status"] == "complete"
    assert set(retried["counts"]) == {"open_po"}
    assert retried["counts"]["open_po"] == {"loaded": 1, "updated": 0, "rejected": 0}
    assert shop.db.execute(text("select count(*) from po")).scalar_one() == 1
    assert shop.db.execute(text("select count(*) from po_line")).scalar_one() == 1
    assert (items_before, shop.db.execute(text("select count(*) from item")).scalar_one()) == (4, 4)
    assert shop.db.execute(text("select count(*) from production_order")).scalar_one() == 1
    assert shop.db.execute(text("select count(*) from demand_import")).scalar_one() == 1
