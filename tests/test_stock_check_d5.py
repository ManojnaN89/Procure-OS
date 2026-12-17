"""D-5 and the rest of the stock check (WP6): one rule for acknowledged incoming shared by the store check and MRP, MRP
on free stock, a second release that buys only the delta, the freshness gate, the discrepancy case and count proposal,
segregation of duties on the confirmation, and the exception-only gate that Phase 1 leaves off.

Worked on the main demo company, Apex Pumps; the store check of `tests/test_store_check.py` covers the proposal and the
confirmation themselves.
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_material_requests import MO1, Apex, _orders, apex_company

from p2p.formulas.calendar import business_today
from p2p.mrp import policy as mrp_policy
from p2p.mrp import service as mrp
from p2p.platform import routing, users
from p2p.platform.audit import SYSTEM
from p2p.platform.sod import user
from p2p.receiving.stock import post_count
from p2p.requests import demand_sources, material, stock_check

D = Decimal
CKN = "PLT-CKN"
NEED = "2026-12-05"


@dataclass
class World(Apex):
    """Apex with the scenario's own orders only, plus a second storekeeper who may decide a count."""

    second_store: int


@pytest.fixture(scope="module")
def tenant(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    with apex_company(tmp_path_factory.mktemp("erp"), separate_logins=True) as apex:
        # Count corrections need a second storekeeper.
        second = users.create_user(apex.slug, f"store2@{apex.login_domain}", "test pass word", "Store Two", "Store")
        yield World(apex.slug, apex.db, apex.folder, second, login_domain=apex.login_domain)


@pytest.fixture
def world(tenant: World) -> World:
    db = tenant.db
    db.rollback()
    for sql in (
        "delete from demand_change_case",
        "delete from demand_change",
        "delete from supply_peg",
        "delete from stock_count_proposal",
        "delete from stock_check",
        "delete from material_request_buy",
        "delete from material_request_line",
        "delete from material_request",
        "delete from material_requirement",
        "delete from production_order",
        "delete from product_demand",
        "delete from demand_import",
        "delete from task where kind = 'stock_discrepancy'",
        "delete from po_line",
        "delete from po",
        "delete from request",
        "delete from stock_movement where source = 'platform'",
        "delete from number_counter where document_type in ('request', 'material_request')",
        "delete from org_setting where key in ('receiving_buffer_days', 'stock_freshness_days', 'count_auto_value')",
    ):
        db.execute(text(sql))
    db.commit()
    return tenant


# ---- helpers -------------------------------------------------------------------------------------


def _acknowledged(world: World, item: str, qty: str, promised: str, *, need_by: str = NEED, supplier: str = "") -> str:
    """An order the supplier has acknowledged, for this item at the plant, pegged by no material request."""
    db = world.db
    code = supplier or str(
        db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalars().first()
    )
    no = f"PO-D5-{uuid.uuid4().hex[:6]}"
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:no, :s, :loc, 'acknowledged', 1200, 1416)"
        ),
        {"no": no, "s": code, "loc": CKN},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
            "values (:no, 1, '', 0, :item, 'd5 test', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, 'contract', "
            "'open')"
        ),
        {
            "no": no,
            "item": item,
            "q": D(qty),
            "need": date.fromisoformat(need_by),
            "promised": date.fromisoformat(promised),
        },
    )
    db.execute(
        text(
            "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by) "
            "select po_no, line_no, request_no, request_line_no, qty, need_by from po_line where po_no = :no"
        ),
        {"no": no},
    )  # an order line carries its one source, as the order service and the ERP load make it
    db.commit()
    return no


def _pegged(world: World, item: str, qty: str, promised: str, *, mr_no: str, mr_line_id: int) -> str:
    """A purchase request line bought for this material request line, ordered and acknowledged, promised for a day: the
    supply the store check counts, and that confirmation pegs."""
    db = world.db
    code = str(
        db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalars().first()
    )
    req = f"REQ-D5-{uuid.uuid4().hex[:6]}"
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, priority, channel, status, total_value, requester) "
            "values (:no, :loc, 'goods', 'normal', 'planning', 'approved', 0, 'system:system')"
        ),
        {"no": req, "loc": CKN},
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, base_qty, est_price, need_by, status, "
            "stock_qty) values (:no, 1, :item, :q, 'NOS', :q, 100, :need, 'ordered', 0)"
        ),
        {"no": req, "item": item, "q": D(qty), "need": date.fromisoformat(NEED)},
    )
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :no, 1, :q)"),
        {"l": mr_line_id, "no": req, "q": D(qty)},
    )
    po = f"PO-D5P-{uuid.uuid4().hex[:6]}"
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:no, :s, :loc, 'acknowledged', 1200, 1416)"
        ),
        {"no": po, "s": code, "loc": CKN},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
            "values (:no, 1, :req, 1, :item, 'd5 test', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, 'contract', "
            "'open')"
        ),
        {
            "no": po, "req": req, "item": item, "q": D(qty),
            "need": date.fromisoformat(NEED), "promised": date.fromisoformat(promised),
        },
    )  # fmt: skip
    db.commit()
    return po


def _propose(world: World) -> dict[str, object]:
    material.store_check(world.db, user(world.uid("store")), tenant=world.slug)
    checks = stock_check.pending(world.db)
    assert len(checks) == 1
    return checks[0]


def _line(check: dict[str, object], item: str) -> dict[str, object]:
    return next(ln for ln in check["lines"] if ln["item_code"] == item)  # type: ignore[index,union-attr]


def _id(world: World, no: str) -> int:
    return int(world.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())


def _mrp_order(world: World, item: str, qty: str, need_by: str = NEED) -> None:
    """One open production order for a bought item: MRP plans it directly, with no bill of materials in the way."""
    db = world.db
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
            "values ('d5 test', '{}', 1, 0, 0, 'test') returning id"
        )
    ).scalar_one()
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "values ('MO-D5', :item, :q, :need, :loc, 'open', :i)"
        ),
        {"item": item, "q": D(qty), "need": date.fromisoformat(need_by), "loc": CKN, "i": import_id},
    )
    db.commit()


def _setting(world: World, key: str, value: str) -> None:
    world.db.execute(
        text(
            "insert into org_setting (key, value, description) values (:k, :v, 'd5 test') "
            "on conflict (key) do update set value = :v"
        ),
        {"k": key, "v": value},
    )
    world.db.commit()


# ---- D-5: one rule, asked by both paths -----------------------------------------------------------


def test_the_store_check_counts_acknowledged_incoming_that_is_usable_before_the_need(world: World) -> None:
    # given MO-1's castings are short and the order bought for that line is promised before the need
    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)
    line = _line(check, "RM-01")
    _pegged(world, "RM-01", "30", "2026-12-03", mr_no=str(check["mr_no"]), mr_line_id=int(line["mr_line_id"]))

    # when the check is proposed again
    fresh = _propose(world)

    # then it counts those 30 as cover, bought for nothing, and the line says where it came from
    line = _line(fresh, "RM-01")
    assert D(line["from_incoming"]) == D(30)  # type: ignore[arg-type]
    assert D(line["timely"]) == D(30) and D(line["late"]) == D(0)  # type: ignore[arg-type]

    # and a count of the plant's own stock is unchanged: reading a check never moves stock
    assert (
        world.db.execute(text("select coalesce(sum(qty), 0) from stock_movement where source = 'platform'")).scalar()
        == 0
    )


def test_the_receiving_buffer_is_the_same_rule_on_the_store_check(world: World) -> None:
    # given the same order, promised four days before the need, and two working days of receiving and inspection
    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)
    line = _line(check, "RM-01")
    _pegged(world, "RM-01", "30", "2026-12-04", mr_no=str(check["mr_no"]), mr_line_id=int(line["mr_line_id"]))
    _setting(world, "receiving_buffer_days", "2")

    # when the check is proposed again
    fresh = _propose(world)

    # then the goods cannot be received and inspected by the need date (two working days before Sat 5 is Thu 3), so
    # nothing counts
    line = _line(fresh, "RM-01")
    assert D(line["from_incoming"]) == D(0)  # type: ignore[arg-type]
    assert D(line["timely"]) == D(0) and D(line["late"]) == D(30)  # type: ignore[arg-type]


def test_mrp_counts_the_same_incoming_by_the_same_rule(world: World) -> None:
    # given one open plan line for a bought part and an acknowledged order promised in time
    _mrp_order(world, "RM-01", "50")
    _acknowledged(world, "RM-01", "30", "2026-12-03")

    # when MRP runs
    lines = mrp.run(world.db, user(world.uid("buyer")))["lines"]

    # then it counts the same 30 the store check counted
    line = next(ln for ln in lines if ln["item_code"] == "RM-01")  # type: ignore[union-attr]
    assert (D(str(line["gross"])), D(str(line["incoming"])), D(str(line["net"]))) == (D(50), D(30), D(20))

    # MRP gets the same two working days as the store check from its versioned planning policy.
    today = business_today()
    on = today + timedelta(days=1)
    mrp_policy.publish(
        world.db,
        SYSTEM,
        tenant=world.slug,
        item="RM-01",
        location=CKN,
        on=on,
        today=today,
        expected=None,
        reason="Set the same receiving buffer used by the store check",
        values={"receiving_buffer_workdays": 2},
    )
    world.db.execute(text("update po_line set promised_date = '2026-12-04' where item_code = 'RM-01'"))
    world.db.commit()
    again = mrp.run(world.db, user(world.uid("buyer")), today=on)["lines"]
    line = next(ln for ln in again if ln["item_code"] == "RM-01")  # type: ignore[union-attr]
    assert (D(str(line["incoming"])), D(str(line["net"]))) == (D(0), D(50))


def test_an_order_is_given_to_the_line_it_was_bought_for_only(world: World) -> None:
    # given two orders at the plant that both need the same castings, and one order for 30 bought for the later one
    _orders(world, {"MO-1": ("2026-11-20", [("RM-01", "30")]), "MO-2": ("2026-12-05", [("RM-01", "30")])})
    material.store_check(world.db, user(world.uid("store")), tenant=world.slug)
    mo2 = next(c for c in stock_check.pending(world.db) if c["order_no"] == "MO-2")
    _pegged(
        world, "RM-01", "30", "2026-12-03", mr_no=str(mo2["mr_no"]), mr_line_id=int(_line(mo2, "RM-01")["mr_line_id"])
    )

    # when the check is proposed again
    material.store_check(world.db, user(world.uid("store")), tenant=world.slug)

    # then only the line it was bought for counts it: the earliest need does not see it
    by_order = {
        check["order_no"]: {ln["item_code"]: D(ln["from_incoming"]) for ln in check["lines"]}
        for check in stock_check.pending(world.db)  # type: ignore[index,union-attr]
    }
    assert by_order["MO-1"]["RM-01"] == D(0)
    assert by_order["MO-2"]["RM-01"] == D(30)
    assert sum(v for row in by_order.values() for v in row.values()) == D(30)


def test_confirming_pegs_the_incoming_and_mrp_no_longer_counts_it(world: World) -> None:
    # given a check that counts 30 of acknowledged incoming bought for the line
    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)
    line = _line(check, "RM-01")
    po = _pegged(world, "RM-01", "30", "2026-12-03", mr_no=str(check["mr_no"]), mr_line_id=int(line["mr_line_id"]))
    check = _propose(world)

    # when it is confirmed
    done = stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(check["no"])), tenant=world.slug)

    # then the peg is recorded against the order line and the material request line
    assert done["incoming_pegged"] == {f"{po}/1": "30.0000"}
    peg = world.db.execute(text("select item_code, mr_no, qty from supply_peg where po_no = :p"), {"p": po}).one()
    assert (peg[0], D(peg[2])) == ("RM-01", D(30)) and peg[1] == check["mr_no"]

    # and MRP, planning the same part, does not count that order again
    world.db.execute(text("update production_order set status = 'cancelled'"))
    world.db.commit()
    _mrp_order(world, "RM-01", "50")
    line = next(ln for ln in mrp.run(world.db, user(world.uid("buyer")))["lines"] if ln["item_code"] == "RM-01")  # type: ignore[union-attr]
    assert D(str(line["incoming"])) == D(0)


# ---- MRP nets free stock, not reserved stock (G4) -------------------------------------------------


def test_mrp_nets_free_stock_not_stock_set_aside_for_another_order(world: World) -> None:
    # given 30 bearings set aside for an open material request
    _orders(world, {"MO-1": ("2026-11-20", [("RM-06", "30")])})
    check = _propose(world)
    stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(check["no"])), tenant=world.slug)
    reserved = D(
        world.db.execute(text("select reserved_qty from material_request_line where item_code = 'RM-06'")).scalar_one()
    )
    assert reserved == D(30)
    on_hand = D(world.db.execute(text("select on_hand from stock_level where item_code = 'RM-06'")).scalar_one())
    world.db.execute(text("update production_order set status = 'cancelled'"))
    world.db.commit()

    # when MRP plans the same part for another order
    _mrp_order(world, "RM-06", "50")
    line = next(ln for ln in mrp.run(world.db, user(world.uid("buyer")))["lines"] if ln["item_code"] == "RM-06")  # type: ignore[union-attr]

    # then it nets the free stock only: what is set aside for the first order is not cover for the second
    assert D(str(line["on_hand"])) == on_hand - reserved
    assert D(str(line["net"])) == D(50) - (on_hand - reserved)


# ---- a second release buys only the delta (G3, Q12) -----------------------------------------------


def test_a_second_run_after_a_release_buys_nothing_and_a_plan_change_buys_only_the_delta(world: World) -> None:
    # given a released run for 50 castings
    _mrp_order(world, "RM-01", "50")
    first = mrp.run(world.db, user(world.uid("buyer")))
    mrp.release(world.db, str(first["no"]), user(world.uid("buyer")))
    assert D(world.db.execute(text("select sum(qty) from material_requirement")).scalar_one()) == D(50)

    # when the planner runs MRP again and releases it
    second = mrp.run(world.db, user(world.uid("buyer")))
    line = next(ln for ln in second["lines"] if ln["item_code"] == "RM-01")  # type: ignore[union-attr]
    assert (D(str(line["incoming"])), D(str(line["net"]))) == (D(50), D(0))  # the open requirement is supply
    with pytest.raises(mrp.MrpError, match="Nothing is short in this run"):
        mrp.release(world.db, str(second["no"]), user(world.uid("buyer")))
    assert D(world.db.execute(text("select sum(qty) from material_requirement")).scalar_one()) == D(50)

    # and when the plan grows by ten, only the ten are bought
    world.db.execute(text("update production_order set qty = 60 where order_no = 'MO-D5'"))
    world.db.commit()
    third = mrp.run(world.db, user(world.uid("buyer")))
    line = next(ln for ln in third["lines"] if ln["item_code"] == "RM-01")  # type: ignore[union-attr]
    assert (D(str(line["incoming"])), D(str(line["net"]))) == (D(50), D(10))
    out = mrp.release(world.db, str(third["no"]), user(world.uid("buyer")))
    assert out["carried"] == {"RM-01": "50.0000"}
    assert D(world.db.execute(text("select sum(qty) from material_requirement")).scalar_one()) == D(60)


# ---- the freshness gate ----------------------------------------------------------------------------


def _backdate(world: World, item: str, days: int) -> list[tuple[str, date]]:
    """Move the item's movements back, as a shelf nobody has refreshed; returns the dates to put back."""
    rows = [
        (str(r[0]), r[1])
        for r in world.db.execute(
            text("select id, date from stock_movement where item_code = :i and location_code = :loc"),
            {"i": item, "loc": CKN},
        ).all()
    ]
    world.db.execute(
        text("update stock_movement set date = :d where item_code = :i and location_code = :loc"),
        {"d": business_today() - timedelta(days=days), "i": item, "loc": CKN},
    )
    world.db.commit()
    return rows


def _restore(world: World, rows: list[tuple[str, date]]) -> None:
    for movement, day in rows:
        world.db.execute(text("update stock_movement set date = :d where id = :i"), {"d": day, "i": movement})
    world.db.commit()


def test_stale_stock_blocks_the_confirmation_with_the_age_and_the_threshold(world: World) -> None:
    # given a plant whose stock data was last moved 60 days before the check, and a company that allows 40
    _orders(world, {"MO-1": (NEED, MO1)})
    moved = _backdate(world, "RM-06", 60)
    _setting(world, "stock_freshness_days", "40")
    try:
        check = _propose(world)

        # when the storekeeper confirms it
        with pytest.raises(
            stock_check.StockCheckError, match=r"RM-06 at PLT-CKN was last moved 60 days ago, more than the 40 days"
        ):
            stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(check["no"])), tenant=world.slug)
        assert (
            world.db.execute(text("select status from stock_check where no = :n"), {"n": check["no"]}).scalar()
            == "proposed"
        )

        # and when the company decides 120 days are acceptable, the same check goes through
        _setting(world, "stock_freshness_days", "120")
        done = stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(check["no"])), tenant=world.slug)
        assert done["status"] == "confirmed"
    finally:
        _setting(world, "stock_freshness_days", "90")
        _restore(world, moved)


def test_a_count_makes_the_stock_fresh_again(world: World) -> None:
    # given a stale shelf
    _orders(world, {"MO-1": (NEED, MO1)})
    moved = _backdate(world, "RM-06", 120)
    _setting(world, "stock_freshness_days", "40")
    try:
        check = _propose(world)
        with pytest.raises(stock_check.StockCheckError, match="days ago"):
            stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(check["no"])), tenant=world.slug)

        # when the storekeeper counts the shelf, the check is superseded and the fresh one is confirmed
        books = D(
            world.db.execute(
                text("select on_hand from stock_level where item_code = 'RM-06' and location_code = :l"), {"l": CKN}
            ).scalar_one()
        )
        post_count(world.db, world.uid("store"), "RM-06", CKN, books + D(1), "count found one more")
        material.store_check(world.db, user(world.uid("store")), tenant=world.slug)
        (fresh,) = stock_check.pending(world.db)
        done = stock_check.confirm(world.db, user(world.uid("store")), _id(world, str(fresh["no"])), tenant=world.slug)
        assert done["status"] == "confirmed"
    finally:
        _setting(world, "stock_freshness_days", "90")
        _restore(world, moved)


# ---- segregation of duties on the confirmation (G13) ------------------------------------------------


def test_the_person_who_asked_cannot_confirm_their_own_check(world: World) -> None:
    # given a material request raised by the storekeeper themselves
    demand = demand_sources.manual(
        world.db,
        user(world.uid("store")),
        person_code="U02",
        department_code="PRD",
        location_code=CKN,
        need_by=date.fromisoformat(NEED),
        lines=[demand_sources.ManualLine("RM-01", D(50), "NOS", D(50))],
        source="Typed by the storekeeper",
        today=business_today(),
    )
    world.db.commit()
    check = stock_check.propose_one(world.db, mr_no=demand.no, tenant=world.slug)
    assert check

    # when they confirm it
    with pytest.raises(stock_check.StockCheckError, match="segregation of duties"):
        stock_check.confirm(world.db, user(world.uid("store")), _id(world, check), tenant=world.slug)

    # and a second person in the store confirms it instead
    done = stock_check.confirm(world.db, user(world.second_store), _id(world, check), tenant=world.slug)
    assert done["status"] == "confirmed"


# ---- a correction: a case, a count proposal, and a second person --------------------------------


@pytest.mark.parametrize("automatic", [True, False])
def test_a_store_check_correction_posts_within_the_limit_or_waits_for_a_second_person(
    world: World, automatic: bool
) -> None:
    # given a proposed check showing forty bearings on the shelf
    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)
    line = _line(check, "RM-06")
    books = D(line["usable"])  # type: ignore[arg-type]
    if not automatic:
        world.db.execute(text("insert into org_setting (key, value) values ('count_auto_value', '100')"))

    # when the storekeeper corrects it to thirty with a reason
    done = stock_check.correct(
        world.db, user(world.uid("store")), _id(world, str(check["no"])), int(line["mr_line_id"]), D(30),
        "ten bearings are missing from the rack", tenant=world.slug,
    )  # fmt: skip

    if automatic:
        assert done["movement"] and done["count_proposal"] is None
        assert not stock_check.count_proposals(world.db)
        assert world.db.scalar(
            text("select on_hand from stock_level where item_code = 'RM-06' and location_code = :l"), {"l": CKN}
        ) == D(30)
        return

    # then the balance is untouched, a case waits for the buyer and a count waits for a second person
    assert (
        D(
            world.db.execute(
                text("select on_hand from stock_level where item_code = 'RM-06' and location_code = :l"), {"l": CKN}
            ).scalar_one()
        )
        == books
    )
    case = world.db.execute(text("select kind, title from task where kind = 'stock_discrepancy'")).one()
    assert line["item_code"] in case[1] and "30" in case[1]
    (proposal,) = stock_check.count_proposals(world.db)
    assert (proposal["status"], D(proposal["books_qty"]), D(proposal["counted_qty"])) == ("proposed", books, D(30))
    assert done["count_proposal"] == proposal["id"]

    # and the person who counted cannot approve it
    with pytest.raises(stock_check.StockCheckError, match="second person"):
        stock_check.decide_count(world.db, user(world.uid("store")), int(proposal["id"]), "approve")

    # when the second storekeeper approves it, the balance becomes the counted figure, once
    decided = stock_check.decide_count(
        world.db, user(world.second_store), int(proposal["id"]), "approve", "count confirmed"
    )
    assert decided["status"] == "approved" and decided["movement"]
    assert D(
        world.db.execute(
            text("select on_hand from stock_level where item_code = 'RM-06' and location_code = :l"), {"l": CKN}
        ).scalar_one()
    ) == D(30)
    actions = set(world.db.execute(text("select action from audit_event")).scalars())
    assert {"stock_check.correct", "stock.count_proposed", "stock.count_approved", "stock.adjust"} <= actions


# ---- the exception-only gate, off in Phase 1 (G12) -------------------------------------------------


def test_a_check_is_never_confirmed_without_a_person_whatever_the_table_says(world: World) -> None:
    from p2p.agents import autonomy

    # given a check waiting
    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)

    # then the gate exists, the decision is one only a person makes, and it leaves every check to a person
    row = world.db.execute(text("select level from autonomy_setting where decision_type = 'stock_check.confirm'")).one()
    assert row[0] == "propose"
    assert "stock_check.confirm" in autonomy.LOCKED
    assert "person" in stock_check.confirm_without_person(world.db, _id(world, str(check["no"])))

    # and nobody can switch it on: not through the gate's own settings...
    with pytest.raises(ValueError, match="always decided by a person"):
        autonomy.configure(world.db, user(world.uid("admin")), "stock_check.confirm", level="auto")

    # ... and not by editing the table by hand: a corrected check stays with people either way
    world.db.execute(text("update autonomy_setting set level = 'auto' where decision_type = 'stock_check.confirm'"))
    world.db.commit()
    line = _line(check, "RM-06")
    stock_check.correct(
        world.db, user(world.uid("store")), _id(world, str(check["no"])), int(line["mr_line_id"]), D(30),
        "ten missing", tenant=world.slug,
    )  # fmt: skip
    assert "person" in stock_check.confirm_without_person(world.db, _id(world, str(check["no"])))


# ---- two confirmations at once (Q12, concurrency) ---------------------------------------------------


def test_a_manual_request_gets_its_check_through_the_hook(world: World) -> None:
    # given a material request whose lines nothing has checked yet (the manual-source hook A5 calls)
    _orders(world, {"MO-1": (NEED, MO1)})
    mr_no = str(stock_check.pending(world.db)[0]["mr_no"])
    world.db.execute(text("delete from stock_check where mr_no = :m"), {"m": mr_no})
    world.db.commit()

    # when the hook proposes its check
    no = stock_check.propose_one(world.db, user(world.uid("store")), mr_no, tenant=world.slug)

    # then one proposal waits for the storekeeper, for that material request only, and nothing is reserved
    assert no is not None and no.startswith("SC-")
    (waiting,) = stock_check.pending(world.db)
    assert waiting["no"] == no and waiting["mr_no"] == mr_no
    assert world.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0


def test_two_storekeepers_confirming_the_same_check_at_once_set_stock_aside_once(world: World) -> None:
    import threading

    _orders(world, {"MO-1": (NEED, MO1)})
    check = _propose(world)
    check_id = _id(world, str(check["no"]))
    answers: list[object] = [None, None]
    gate = threading.Barrier(2)

    def go(i: int, who: int) -> None:
        with Session(routing.engine_for(world.slug)) as db:
            gate.wait(timeout=30)
            try:
                answers[i] = stock_check.confirm(db, user(who), check_id, tenant=world.slug)["status"]
            except stock_check.StockCheckError as exc:
                answers[i] = type(exc).__name__

    threads = [
        threading.Thread(target=go, args=(0, world.uid("store"))),
        threading.Thread(target=go, args=(1, world.second_store)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)

    # one confirmation wins; the other finds the check claimed or already confirmed
    assert sorted(str(a) for a in answers) == ["StockCheckError", "confirmed"]
    world.db.rollback()
    reserved = D(
        world.db.execute(
            text("select coalesce(sum(reserved_qty), 0) from material_request_line where item_code = 'RM-06'")
        ).scalar_one()
    )
    free = D(
        world.db.execute(
            text("select on_hand from stock_level where item_code = 'RM-06' and location_code = :l"), {"l": CKN}
        ).scalar_one()
    )
    assert reserved <= free


def test_a_check_proposed_for_one_item_keeps_the_other_lines_of_the_check_it_replaces(world: World) -> None:
    # given MO-1's check waits with a line for every item
    _orders(world, {"MO-1": (NEED, MO1)})
    waiting = _propose(world)
    items = {ln["item_code"] for ln in waiting["lines"]}  # type: ignore[union-attr]
    assert len(items) > 1

    # when the stock of one item moves and the system proposes a check for that item alone
    world.db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, ref_doc, source) "
            "values ('SM-GR-D5-1', 'RM-01', :loc, :d, 'receipt', 3, 'GR-D5', 'platform')"
        ),
        {"loc": CKN, "d": business_today()},
    )
    world.db.commit()
    stock_check.propose(world.db, tenant=world.slug, places=[("RM-01", CKN)], trigger="change")

    # then the one check now waiting still has every line, so none is left without a proposal
    checks = stock_check.pending(world.db)
    assert len(checks) == 1
    assert {ln["item_code"] for ln in checks[0]["lines"]} == items  # type: ignore[union-attr]
    assert checks[0]["no"] != waiting["no"]
