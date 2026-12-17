"""MRP arithmetic on its own: netting, minimum lots, the lead-time offset, a small three-level explosion and the
formula (batch, yield) bill of materials a process plant keeps beside its assembly bills."""

from datetime import date
from decimal import Decimal

import pytest

from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.mrp import (
    BomPart,
    Bucket,
    Demand,
    ItemFacts,
    batches_started,
    explode,
    net_requirement,
    offset,
    planned_quantity,
    quantity,
)

CAL = BusinessCalendar()  # Saturday and Sunday off, no holidays


def d(text: str) -> date:
    return date.fromisoformat(text)


def dec(text: str) -> Decimal:
    return Decimal(text)


def test_a_quantity_is_four_places_and_half_up():
    assert quantity("1.23445") == dec("1.2345")
    assert quantity(None) == dec("0.0000")


def test_netting_never_goes_below_zero_and_safety_is_a_need_of_its_own():
    # gross + safety - shelf - incoming
    assert net_requirement(dec("100"), dec("40"), dec("0"), dec("20")) == dec("80")
    assert net_requirement(dec("100"), dec("60"), dec("40"), dec("20")) == dec("20")
    assert net_requirement(dec("10"), dec("10"), dec("0"), dec("0")) == dec("0")
    # the shelf may hold more than the need plus safety: nothing to buy
    assert net_requirement(dec("10"), dec("50"), dec("0"), dec("20")) == dec("0")
    # incoming alone can cover it
    assert net_requirement(dec("100"), dec("0"), dec("100"), dec("0")) == dec("0")


def test_lot_for_lot_but_never_below_the_minimum_lot():
    assert planned_quantity(dec("7"), dec("0")) == dec("7")
    assert planned_quantity(dec("7"), dec("10")) == dec("10")
    assert planned_quantity(dec("12.5"), dec("10")) == dec("12.5")
    # nothing needed, nothing planned: a minimum lot is a floor on an order, not an order of its own
    assert planned_quantity(dec("0"), dec("10")) == dec("0")


def test_the_order_date_walks_back_working_days_only():
    # Thursday 10 December 2026 less five working days is Thursday 3 December
    assert offset(d("2026-12-10"), 5, CAL) == d("2026-12-03")
    # and it steps over a weekend: Monday 14 December less one working day is Friday 11 December
    assert offset(d("2026-12-14"), 1, CAL) == d("2026-12-11")
    assert offset(d("2026-12-14"), 0, CAL) == d("2026-12-14")


def test_a_holiday_is_not_a_working_day():
    cal = BusinessCalendar.of([d("2026-12-09")])
    assert offset(d("2026-12-10"), 1, cal) == d("2026-12-08")


def _pump() -> tuple[list, list[BomPart], dict[str, ItemFacts], dict[str, Bucket]]:
    items = {
        "PMP-100": ItemFacts("PMP-100", "NOS", "make", 3, low_level=0),
        "SMA-MOT": ItemFacts("SMA-MOT", "NOS", "make", 2, low_level=1),
        "RM-06": ItemFacts("RM-06", "NOS", "buy", 10, dec("50"), low_level=2),
        "RM-08": ItemFacts("RM-08", "KGS", "buy", 7, low_level=2),
    }
    parts = [
        BomPart("PMP-100", "SMA-MOT", dec("1")),
        BomPart("PMP-100", "RM-08", dec("1.8")),
        BomPart("SMA-MOT", "RM-06", dec("2")),
    ]
    buckets = {
        "PMP-100": Bucket(on_hand=dec("5"), safety=dec("0")),
        "SMA-MOT": Bucket(on_hand=dec("10")),
        "RM-06": Bucket(on_hand=dec("60"), incoming=dec("20"), safety=dec("20")),
    }
    plan = [Demand("PMP-100", dec("50"), d("2026-12-10"), order_no="MO-1")]
    return plan, parts, items, buckets


def test_the_explosion_uses_the_planned_make_quantity_and_offsets_each_level():
    plan, parts, items, buckets = _pump()
    lines = {line.item: line for line in explode(plan, parts, items, buckets, CAL)}

    pump = lines["PMP-100"]
    assert pump.planned_qty == dec("45")  # 50 needed, 5 on the shelf
    assert pump.order_by == d("2026-12-07")  # three working days before 10 December
    assert lines["SMA-MOT"].gross == dec("45")  # children take the planned quantity, not the gross
    assert lines["SMA-MOT"].planned_qty == dec("35")  # 45 less the 10 on the shelf
    assert lines["SMA-MOT"].need_date == d("2026-12-07")
    # bearings: 2 per motor assembly
    assert lines["RM-06"].gross == dec("70")
    # shaft steel: 1.8 kg per pump, from the pump's planned 45
    assert lines["RM-08"].gross == dec("81")


def test_the_netting_shows_what_the_store_check_will_see():
    plan, parts, items, buckets = _pump()
    rm06 = {line.item: line for line in explode(plan, parts, items, buckets, CAL)}["RM-06"]
    assert (rm06.on_hand, rm06.incoming, rm06.safety) == (
        dec("60"),
        dec("20"),
        dec("20"),
    )
    assert rm06.net == dec("10")  # 70 gross + 20 safety - 60 shelf - 20 incoming
    assert rm06.planned_qty == dec("50")  # the minimum lot is bigger than the net


def test_scrap_is_added_to_the_component_quantity():
    parts = [BomPart("PMP-100", "RM-08", dec("1.8"), dec("10"))]
    plan = [Demand("PMP-100", dec("10"), d("2026-12-10"))]
    items = {
        "PMP-100": ItemFacts("PMP-100", "NOS", "make", 0, low_level=1),
        "RM-08": ItemFacts("RM-08", "KGS", "buy", 0, low_level=2),
    }
    assert {ln.item: ln for ln in explode(plan, parts, items, {}, CAL)}["RM-08"].gross == dec("19.8")


def test_a_make_item_that_stock_covers_explodes_no_components():
    parts = [BomPart("PMP-100", "RM-08", dec("1.8"))]
    plan = [Demand("PMP-100", dec("5"), d("2026-12-10"))]
    items = {
        "PMP-100": ItemFacts("PMP-100", "NOS", "make", 0, low_level=1),
        "RM-08": ItemFacts("RM-08", "KGS", "buy", 0, low_level=2),
    }
    lines = explode(plan, parts, items, {"PMP-100": Bucket(on_hand=dec("5"))}, CAL)
    assert [ln.item for ln in lines] == ["PMP-100"]
    assert lines[0].planned_qty == dec("0")


def test_an_item_shared_by_both_pumps_is_netted_once():
    """The shared component appears in one line, with the demand of every parent added up."""
    plan = [
        Demand("PMP-100", dec("10"), d("2026-12-10")),
        Demand("PMP-200", dec("20"), d("2026-12-20")),
    ]
    parts = [
        BomPart("PMP-100", "RM-06", dec("2")),
        BomPart("PMP-200", "RM-06", dec("2")),
    ]
    items = {
        "PMP-100": ItemFacts("PMP-100", "NOS", "make", 0, low_level=0),
        "PMP-200": ItemFacts("PMP-200", "NOS", "make", 0, low_level=0),
        "RM-06": ItemFacts("RM-06", "NOS", "buy", 0, low_level=1),
    }
    lines = explode(plan, parts, items, {}, CAL)
    shared = [ln for ln in lines if ln.item == "RM-06"]
    assert len(shared) == 1
    assert shared[0].gross == dec("60")
    assert shared[0].need_date == d("2026-12-10")  # the earliest parent's order date


def test_an_unknown_item_is_still_a_line():
    plan = [Demand("GHOST", dec("3"), d("2026-12-10"))]
    lines = explode(plan, [], {}, {}, CAL)
    assert lines[0].item == "GHOST"
    assert lines[0].make_or_buy == "buy"
    assert lines[0].planned_qty == dec("3")


def test_a_loop_in_the_bill_of_materials_is_refused_not_hung():
    items = {
        "A": ItemFacts("A", "NOS", "make", 0, low_level=1),
        "B": ItemFacts("B", "NOS", "make", 0, low_level=2),
    }
    parts = [BomPart("A", "B", dec("1")), BomPart("B", "A", dec("1"))]
    with pytest.raises(ValueError):
        explode([Demand("A", dec("1"), d("2026-12-10"))], parts, items, {}, CAL)


# ---- a formula bill: whole batches, the yield of the process, components per batch ------------------------------


def test_a_formula_batch_is_raised_to_whole_batches_of_good_output():
    # 250 kg a batch at 96% yield gives 240 kg good; 500 kg needs three batches, not two and a bit
    assert planned_quantity(dec("500"), dec("0"), dec("250"), dec("96")) == dec("720")
    assert planned_quantity(dec("480"), dec("0"), dec("250"), dec("96")) == dec("480")  # exactly two
    assert planned_quantity(dec("240"), dec("0"), dec("250"), dec("96")) == dec("240")
    # the boundary: one gram over two batches is a third batch
    assert planned_quantity(dec("240.0001"), dec("0"), dec("250"), dec("96")) == dec("480")
    assert planned_quantity(dec("480.0001"), dec("0"), dec("250"), dec("96")) == dec("720")
    # nothing needed, nothing mixed; a full yield is one batch per batch_size
    assert planned_quantity(dec("0"), dec("0"), dec("250"), dec("96")) == dec("0")
    assert planned_quantity(dec("251"), dec("0"), dec("250"), dec("100")) == dec("500")


def test_the_minimum_lot_is_a_floor_before_the_batches():
    # a bought part still never orders less than its minimum lot; a formula item's lot is a batch figure
    assert planned_quantity(dec("7"), dec("10")) == dec("10")
    assert planned_quantity(dec("7"), dec("10"), dec("250"), dec("96")) == dec("240")


def test_a_batch_count_is_whole_and_the_yield_is_the_good_share():
    assert batches_started(dec("720"), dec("250"), dec("96")) == dec("3")
    assert batches_started(dec("240"), dec("250"), dec("96")) == dec("1")
    # a quantity that is not a whole number of batches still starts the batch it is in
    assert batches_started(dec("241"), dec("250"), dec("96")) == dec("2")
    # not a formula item: the count is the quantity itself, for the assembly arithmetic
    assert batches_started(dec("12.5"), dec("0")) == dec("12.5")


def test_a_formula_explosion_claims_every_component_once_per_batch_started():
    items = {
        "FG-COOKIE": ItemFacts(
            "FG-COOKIE", "CTN", "make", 2, low_level=0, batch_size=dec("125"), yield_pct=dec("96")
        ),  # 120 cases good a batch
        "SF-DOUGH": ItemFacts(
            "SF-DOUGH", "KGS", "make", 1, low_level=1, batch_size=dec("250"), yield_pct=dec("96")
        ),  # 240 kg good a batch
        "RM-MAIDA": ItemFacts("RM-MAIDA", "KGS", "buy", 7, dec("500"), low_level=2),
    }
    parts = [
        BomPart("FG-COOKIE", "SF-DOUGH", dec("225")),  # kg a batch (125 cases x 24 x 75 g)
        BomPart("FG-COOKIE", "PK-CARTON", dec("3000")),  # one carton a pack, 24 packs a case
        BomPart("SF-DOUGH", "RM-MAIDA", dec("120")),  # kg a 250 kg dough batch
    ]
    plan = [Demand("FG-COOKIE", dec("900"), d("2026-12-10"), order_no="MO-1")]
    lines = {line.item: line for line in explode(plan, parts, items, {}, CAL)}

    cookie = lines["FG-COOKIE"]
    assert cookie.batches == dec("8")  # 900 cases is 7.5 batches of 120 good cases, so eight
    assert cookie.planned_qty == dec("960")  # eight batches x 120 good cases
    assert lines["SF-DOUGH"].gross == dec("1800")  # eight batches x 225 kg
    assert lines["SF-DOUGH"].planned_qty == dec("1920")  # 1800 kg is 7.5 dough batches of 240 kg
    assert lines["SF-DOUGH"].batches == dec("8")
    assert lines["RM-MAIDA"].gross == dec("960")  # eight dough batches x 120 kg
    # a bought component of the formula bill is claimed per batch too, and its own minimum lot still applies
    assert lines["PK-CARTON"].gross == dec("24000")
    assert lines["PK-CARTON"].planned_qty == dec("24000")


def test_a_formula_item_covered_by_stock_mixes_no_batch():
    items = {
        "FG-COOKIE": ItemFacts("FG-COOKIE", "CTN", "make", 0, low_level=0, batch_size=dec("125"), yield_pct=dec("96")),
        "RM-MAIDA": ItemFacts("RM-MAIDA", "KGS", "buy", 0, low_level=1),
    }
    parts = [BomPart("FG-COOKIE", "RM-MAIDA", dec("120"))]
    plan = [Demand("FG-COOKIE", dec("120"), d("2026-12-10"))]
    lines = explode(plan, parts, items, {"FG-COOKIE": Bucket(on_hand=dec("120"))}, CAL)
    assert [line.item for line in lines] == ["FG-COOKIE"]
    assert lines[0].planned_qty == dec("0")
    assert lines[0].batches == dec("0")


def test_a_zero_yield_batch_is_a_refused_bill_not_a_division_by_zero():
    items = {"FG": ItemFacts("FG", "KGS", "make", 0, low_level=0, batch_size=dec("100"), yield_pct=dec("0"))}
    with pytest.raises(ValueError):
        explode([Demand("FG", dec("10"), d("2026-12-10"))], [BomPart("FG", "RM", dec("1"))], items, {}, CAL)
