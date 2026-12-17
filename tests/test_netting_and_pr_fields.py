"""Store-check netting and the fields of a purchase request line the platform writes (audit of 17 Dec 2026).

B1: an acknowledged order nobody pegged, arriving in time (rule Q17/D-5), counts for a new need at its place, earliest
need-by first and once only, so the store check does not buy it twice; late ones do not count; a company may switch it
off (`store_check_counts_open_orders`). B3: a line records `order_by`, the need-by less the supplier lead time on the
place's working calendar. B4: what a minimum order or a pack buys above the shortage is recorded on
`material_request_buy` (`excess_qty`, `excess_reason`), or, with `moq_excess_policy` = ask_buyer, the line is the exact
shortage with a note for the buyer. B7: a shortage only the safety stock causes says so.

Worked on Apex Pumps with the D-5 scenario's helpers (tests/test_stock_check_d5.py).
"""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from test_material_requests import _lines, _orders
from test_stock_check_d5 import (
    CKN,
    NEED,
    World,
    _acknowledged,
    _id,
    _line,
    _propose,
    _setting,
    tenant,
    world,
)

from p2p.formulas import material as rules
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.mrp import offset
from p2p.formulas.replenishment import size_purchase
from p2p.main import app
from p2p.platform import reference
from p2p.platform.sod import user
from p2p.receiving import quality
from p2p.receiving.stock import post_count
from p2p.requests import material, stock_check, supply_dates

__all__ = ["tenant", "world"]  # the D-5 scenario's fixtures, used here by name
D = Decimal
client = TestClient(app)


def _check(w: World) -> material.CheckResult:
    """The one service a confirmed store check calls: sets stock aside and buys what is short."""
    return material._reserve_and_buy(w.db, user(w.uid("store")), tenant=w.slug)


def _bought(w: World, item: str) -> Decimal:
    found = w.db.execute(
        text(
            "select coalesce(sum(rl.qty), 0) from request_line rl join request r on r.no = rl.request_no "
            "where rl.item_code = :i and rl.status <> 'cancelled' and r.status not in ('cancelled', 'rejected')"
        ),
        {"i": item},
    ).scalar_one()
    return D(found)


def _set_stock(w: World, item: str, qty: str) -> None:
    post_count(w.db, w.uid("store"), item, CKN, D(qty), "test set-up")


def _request_line(w: World, item: str) -> dict[str, object]:
    row = (
        w.db.execute(
            text(
                "select rl.request_no, rl.line_no, rl.qty, rl.need_by, rl.order_by, rl.reason from request_line rl "
                "where rl.item_code = :i and rl.status <> 'cancelled' order by rl.request_no desc, rl.line_no limit 1"
            ),
            {"i": item},
        )
        .mappings()
        .one()
    )
    return dict(row)


# ---- B1: an acknowledged order nobody pegged is not bought again -----------------------------------


def test_an_acknowledged_order_nobody_pegged_covers_a_new_need_and_nothing_is_bought_twice(
    world: World,
) -> None:
    # given 30 castings on an acknowledged order promised 3 Dec, bought for no material request, and no castings in stock
    _acknowledged(world, "RM-01", "30", "2026-12-03")
    # when a production order needing 30 castings by 5 Dec is checked
    _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
    check = _propose(world)
    # then the proposal shows the 30 as timely supply and nothing uncovered
    line = _line(check, "RM-01")
    assert D(line["timely"]) == D(30) and D(line["uncovered"]) == D(0)  # type: ignore[arg-type]
    # and confirming the work buys nothing
    world.db.rollback()
    result = _check(world)
    assert result.purchase_requests == []
    assert _bought(world, "RM-01") == D(0)


def test_free_order_supply_goes_to_the_earliest_need_once(world: World) -> None:
    # given 30 castings on an acknowledged order promised 3 Dec and two orders needing 30 each, by 5 and by 10 Dec
    _acknowledged(world, "RM-01", "30", "2026-12-03")
    later = _orders(world, {"MO-2": ("2026-12-10", [("RM-01", "30")])}).material_requests[0]
    sooner = _orders(world, {"MO-1": (NEED, [("RM-01", "30")])}).material_requests[0]
    # when the store checks both, twice
    _check(world)
    _check(world)
    # then the earliest need is covered by the order, and only the later one is bought, once
    assert _lines(world, sooner)["RM-01"][3] == D(0)
    assert _lines(world, later)["RM-01"][3] == D(30)
    assert _bought(world, "RM-01") == D(30)


def test_a_part_of_an_order_counts_and_only_the_rest_is_bought(world: World) -> None:
    # given 20 castings on an acknowledged order in time and a need for 50
    _acknowledged(world, "RM-01", "20", "2026-12-03")
    _orders(world, {"MO-1": (NEED, [("RM-01", "50")])})
    # when checked
    _check(world)
    # then only 30 are bought
    assert _bought(world, "RM-01") == D(30)


def test_a_late_order_nobody_pegged_does_not_count_and_the_need_is_bought(
    world: World,
) -> None:
    # given 30 castings on an acknowledged order promised 8 Dec, after the need-by of 5 Dec
    _acknowledged(world, "RM-01", "30", "2026-12-08")
    _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
    # when checked
    _check(world)
    # then the late order is not cover: the 30 are bought
    assert _bought(world, "RM-01") == D(30)


def test_the_receiving_buffer_makes_an_unpegged_order_late(world: World) -> None:
    # given the order promised 4 Dec and two working days of receiving: it is usable only after the need-by of 5 Dec
    _acknowledged(world, "RM-01", "30", "2026-12-04")
    _setting(world, "receiving_buffer_days", "2")
    _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
    # when checked
    _check(world)
    # then it does not count
    assert _bought(world, "RM-01") == D(30)


def test_stock_is_used_first_and_the_order_covers_the_rest(world: World) -> None:
    # given 12 castings in stock, 30 on an acknowledged order in time, and a need for 20
    _set_stock(world, "RM-01", "12")
    _acknowledged(world, "RM-01", "30", "2026-12-03")
    mr = _orders(world, {"MO-1": (NEED, [("RM-01", "20")])}).material_requests[0]
    # when checked
    _check(world)
    # then the 12 are set aside, the order covers the 8 left, and nothing is bought
    assert _lines(world, mr)["RM-01"][1] == D(12)
    assert _bought(world, "RM-01") == D(0)


def test_a_company_can_keep_the_old_netting(world: World) -> None:
    # given the setting off, and the same acknowledged order in time
    _setting(world, "store_check_counts_open_orders", "false")
    try:
        _acknowledged(world, "RM-01", "30", "2026-12-03")
        _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
        # when checked
        _check(world)
        # then the store check counts only supply bought for the line: the 30 are bought
        assert _bought(world, "RM-01") == D(30)
    finally:
        world.db.rollback()
        world.db.execute(text("delete from org_setting where key = 'store_check_counts_open_orders'"))
        world.db.commit()


def test_an_order_at_another_plant_does_not_count(world: World) -> None:
    # given the acknowledged order ships to another place
    po = _acknowledged(world, "RM-01", "30", "2026-12-03")
    other = world.db.execute(
        text("select code from location where code <> :c order by (code like 'PLT-%') desc, code limit 1"),
        {"c": CKN},
    ).scalar_one()
    world.db.execute(text("update po set ship_to_location = :l where no = :p"), {"l": other, "p": po})
    world.db.commit()
    _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
    # when the plant's need is checked
    _check(world)
    # then the other plant's order is not cover here
    assert _bought(world, "RM-01") == D(30)


def test_confirming_pegs_the_free_order_once_and_a_later_need_does_not_count_it(
    world: World,
) -> None:
    # given 30 castings on an acknowledged order nobody bought for, and a need for 30 by 5 Dec
    po = _acknowledged(world, "RM-01", "30", "2026-12-03")
    _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
    check = _propose(world)
    # when the storekeeper confirms the check
    done = stock_check.confirm(
        world.db,
        user(world.uid("store")),
        _id(world, str(check["no"])),
        tenant=world.slug,
    )
    # then the order is pegged for that line (so MRP no longer counts it) and nothing is bought
    assert done["incoming_pegged"] == {f"{po}/1": "30.0000"}
    assert _bought(world, "RM-01") == D(0)
    # and a later order for the same castings, checked with the first, does not count it again
    _orders(world, {"MO-2": ("2026-12-10", [("RM-01", "30")])})
    result = _check(world)
    assert _bought(world, "RM-01") == D(30)
    assert [r.request for r in result.requests if r.order_no == "MO-1"] == [None]
    # and the first line keeps the order as its own, which a later confirmation would not peg twice
    row = (
        world.db.execute(
            text("select id, need_by, location_code, item_code from material_request_line where mr_no = :m"),
            {"m": check["mr_no"]},
        )
        .mappings()
        .one()
    )
    cover = supply_dates.cover_by_date(world.db, [dict(row)])[row["id"]]
    assert cover.timely == D(30) and cover.ordered == []


def test_free_supply_is_shared_earliest_need_first_by_the_formula() -> None:
    # given one part of 30 on 3 Dec and two needs, the later listed first
    cal = BusinessCalendar.of(saturday_working=True)
    parts = [rules.Part(D(30), date(2026, 12, 3), "PO-1/1")]
    got = rules.allocate_supply(
        parts,
        [("late", date(2026, 12, 10), D(30)), ("early", date(2026, 12, 5), D(20))],
        0,
        cal,
    )
    # then the early need takes 20 and the later one the 10 left; nothing is given twice
    assert [p.qty for p in got["early"]] == [D(20)]
    assert [p.qty for p in got["late"]] == [D(10)]


# ---- B3: the day the line must be ordered -------------------------------------------------------


def test_a_shortfall_line_records_the_day_it_must_be_ordered_by(world: World) -> None:
    # given castings bought on a contract that promises 10 working days, though the item master says 30
    before = world.db.execute(text("select default_lead_days from item where code = 'RM-01'")).scalar()
    world.db.execute(text("update item set default_lead_days = 30 where code = 'RM-01'"))
    world.db.commit()
    _orders(world, {"MO-1": ("2026-12-21", [("RM-01", "30")])})
    # when checked
    _check(world)
    # then the line keeps the need-by and orders by ten working days earlier on the plant's calendar
    line = _request_line(world, "RM-01")
    world.db.execute(
        text("update item set default_lead_days = :d where code = 'RM-01'"),
        {"d": before},
    )
    world.db.commit()
    assert line["need_by"] == date(2026, 12, 21)
    assert line["order_by"] == offset(date(2026, 12, 21), 10, reference.calendar_for_location(world.db, CKN))
    assert "already passed" not in str(line["reason"])
    # and the request page shows it beside the need-by
    detail = client.get(
        f"/api/requisitions/{line['request_no']}",
        headers=world.headers("manager", "Manager"),
    )
    assert detail.status_code == 200, detail.text
    shown = next(ln for ln in detail.json()["lines"] if ln["item_code"] == "RM-01")
    assert (shown["need_by"], shown["order_by"]) == (
        "2026-12-21",
        str(line["order_by"]),
    )


def test_with_no_contract_the_item_lead_time_dates_the_line(world: World) -> None:
    # given castings bought with no contract lead time: the place's override of 5 working days counts
    world.db.execute(text("update price_record set lead_days = null where item_code = 'RM-01'"))
    world.db.execute(
        text(
            "insert into item_location (item_code, location_code, lead_days_override) values ('RM-01', :l, 5) "
            "on conflict (item_code, location_code) do update set lead_days_override = 5"
        ),
        {"l": CKN},
    )
    world.db.commit()
    try:
        _orders(world, {"MO-1": ("2026-12-21", [("RM-01", "30")])})
        _check(world)
        line = _request_line(world, "RM-01")
        assert line["order_by"] == offset(date(2026, 12, 21), 5, reference.calendar_for_location(world.db, CKN))
    finally:
        world.db.rollback()
        world.db.execute(text("update price_record set lead_days = 10 where item_code = 'RM-01'"))
        world.db.execute(
            text("update item_location set lead_days_override = null where item_code = 'RM-01' and location_code = :l"),
            {"l": CKN},
        )
        world.db.commit()


def test_an_order_by_already_past_is_flagged_on_the_line(world: World) -> None:
    # given a contract lead time of 60 working days and a need a month away
    world.db.execute(text("update price_record set lead_days = 60 where item_code = 'RM-01'"))
    world.db.commit()
    try:
        _orders(world, {"MO-1": (NEED, [("RM-01", "30")])})
        # when checked
        _check(world)
        # then the line says the order-by day has passed
        line = _request_line(world, "RM-01")
        assert isinstance(line["order_by"], date) and line["order_by"] < date(2026, 11, 6)
        assert "already passed" in str(line["reason"])
    finally:
        world.db.rollback()
        world.db.execute(text("update price_record set lead_days = 10 where item_code = 'RM-01'"))
        world.db.commit()


# ---- B4: the minimum order --------------------------------------------------------------------------


def test_the_minimum_order_rounds_up_and_says_why() -> None:
    sized = size_purchase(D(12), base_per_purchase_unit=D(1), moq=D(25))
    assert (sized.qty, sized.excess, sized.reason) == (D(25), D(13), "moq")
    exact = size_purchase(D(12), base_per_purchase_unit=D(1), moq=D(25), round_up_moq=False)
    assert (exact.qty, exact.excess, exact.reason, exact.moq_qty) == (
        D(12),
        D(0),
        None,
        D(25),
    )
    packed = size_purchase(D(12), base_per_purchase_unit=D(10), moq=D(0))
    assert (packed.qty, packed.excess, packed.reason) == (D(2), D(8), "pack")
    none = size_purchase(D(30), base_per_purchase_unit=D(1), moq=D(25))
    assert (none.qty, none.excess, none.reason) == (D(30), D(0), None)
    assert size_purchase(D(0), base_per_purchase_unit=D(1), moq=D(25)).qty == D(0)


def _moq(w: World, item: str, moq: str) -> None:
    w.db.execute(
        text("update item set moq = :m, purchase_uom = null, pack_size = null where code = :i"),
        {"m": D(moq), "i": item},
    )
    w.db.commit()


def test_a_shortage_below_the_minimum_order_records_the_excess(world: World) -> None:
    # given castings with a minimum order of 25 and a shortage of 12
    _moq(world, "RM-01", "25")
    _orders(world, {"MO-1": (NEED, [("RM-01", "12")])})
    # when checked (round up, the default)
    _check(world)
    # then the line buys 25 and the link records 13 above the shortage for the minimum order
    assert _bought(world, "RM-01") == D(25)
    excess = world.db.execute(text("select qty, excess_qty, excess_reason from material_request_buy")).one()
    assert (D(excess[0]), D(excess[1]), excess[2]) == (D(12), D(13), "moq")


def test_ask_the_buyer_drafts_the_exact_shortage_with_a_note(world: World) -> None:
    # given the company asks the buyer about the minimum order
    _setting(world, "moq_excess_policy", "ask_buyer")
    try:
        _moq(world, "RM-01", "25")
        _orders(world, {"MO-1": (NEED, [("RM-01", "12")])})
        # when checked
        _check(world)
        # then the line is the exact 12, nothing is recorded above it, and the buyer is told the minimum is 25
        assert _bought(world, "RM-01") == D(12)
        row = world.db.execute(text("select excess_qty, excess_reason from material_request_buy")).one()
        assert (D(row[0]), row[1]) == (D(0), None)
        reason = str(_request_line(world, "RM-01")["reason"])
        assert "minimum order is 25" in reason and "buyer" in reason
    finally:
        world.db.rollback()
        world.db.execute(text("delete from org_setting where key = 'moq_excess_policy'"))
        world.db.commit()


def test_a_combined_line_records_the_excess_once(world: World) -> None:
    # given a minimum of 25 and two orders short 6 and 8 within the combining window
    _moq(world, "RM-01", "25")
    _orders(
        world,
        {"MO-1": (NEED, [("RM-01", "6")]), "MO-2": ("2026-12-07", [("RM-01", "8")])},
    )
    # when checked
    _check(world)
    # then one line of 25 buys for both, and 11 above their 14 is recorded once
    assert _bought(world, "RM-01") == D(25)
    rows = world.db.execute(text("select qty, excess_qty, excess_reason from material_request_buy")).all()
    assert sum(D(r[0]) for r in rows) == D(14)
    assert sum(D(r[1]) for r in rows) == D(11)
    assert {r[2] for r in rows if D(r[1])} == {"moq"}


# ---- B7: safety stock -------------------------------------------------------------------------------


def test_a_shortage_only_the_safety_stock_causes_says_so(world: World) -> None:
    # given 30 castings in stock, 20 of them safety stock, and a need for 25
    _moq(world, "RM-01", "0")
    _set_stock(world, "RM-01", "30")
    world.db.execute(
        text(
            "insert into item_location (item_code, location_code, safety_stock) values ('RM-01', :l, 20) "
            "on conflict (item_code, location_code) do update set safety_stock = 20"
        ),
        {"l": CKN},
    )
    world.db.commit()
    try:
        _orders(world, {"MO-1": (NEED, [("RM-01", "25")])})
        # when checked
        _check(world)
        # then 10 are set aside, 15 bought, and the line says the 15 are short only because of the safety stock
        line = _request_line(world, "RM-01")
        assert D(str(line["qty"])) == D(15)
        assert "safety stock" in str(line["reason"])
    finally:
        world.db.rollback()
        world.db.execute(
            text("update item_location set safety_stock = null where item_code = 'RM-01' and location_code = :l"),
            {"l": CKN},
        )
        world.db.commit()


# ---- what stock counts (quarantine is covered by test_stock_block2.py) -------------------------------


def test_blocked_stock_is_not_set_aside_and_the_need_is_bought(world: World) -> None:
    # given 30 castings on the shelf, 20 of them blocked by the store
    _moq(world, "RM-01", "0")
    _set_stock(world, "RM-01", "30")
    quality.hold(
        world.db,
        world.slug,
        world.uid("store"),
        "RM-01",
        CKN,
        D(20),
        "blocked",
        "damaged in the rack",
    )
    mr = _orders(world, {"MO-1": (NEED, [("RM-01", "25")])}).material_requests[0]
    # when checked
    _check(world)
    # then only the 10 usable are set aside and 15 are bought
    assert _lines(world, mr)["RM-01"][1] == D(10)
    assert _bought(world, "RM-01") == D(15)


def test_stock_at_another_plant_does_not_cover_this_plants_need(world: World) -> None:
    # given the second plant keeps stock, 50 castings there and none here
    world.db.execute(text("update location set is_stock_location = true where code = 'PLT-SND'"))
    world.db.commit()
    try:
        post_count(world.db, world.uid("store"), "RM-01", "PLT-SND", D(50), "test set-up")
        mr = _orders(world, {"MO-1": (NEED, [("RM-01", "30")])}).material_requests[0]
        # when the Chakan need is checked
        _check(world)
        # then nothing is set aside from Sanand and the 30 are bought for Chakan
        assert _lines(world, mr)["RM-01"][1] == D(0)
        assert _bought(world, "RM-01") == D(30)
    finally:
        world.db.rollback()
        world.db.execute(text("delete from stock_movement where location_code = 'PLT-SND' and item_code = 'RM-01'"))
        world.db.execute(text("update location set is_stock_location = false where code = 'PLT-SND'"))
        world.db.commit()
