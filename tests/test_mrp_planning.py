"""Step 11 planning boundary scenarios use only normalized, synthetic facts."""

from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest

from p2p.formulas import mrp
from p2p.sourcing import mrp_shares

D = Decimal
MON, TUE, WED, THU = (date(2026, 11, day) for day in range(23, 27))


def snapshot(*, day=MON, qty="10", need=WED):
    return {
        "business_date": day,
        "location": "L",
        "calendar": {"working_weekdays": [0, 1, 2, 3, 4], "holidays": []},
        "items": [{"code": "X", "uom": "NOS", "make_or_buy": "buy", "lead_days": 0, "lot_size_min": D(0)}],
        "demands": [{"ref": "D1", "item": "X", "qty": D(qty), "need_on": need, "project_code": None}],
        "boms": [],
        "stock": [],
        "supply": [],
        "policy": [
            {
                "item": "X",
                "revision": 1,
                "receiving_buffer_workdays": 0,
                "qty_quantum": D("0.0001"),
                "qty_tolerance": D(0),
                "date_tolerance_workdays": 0,
            }
        ],
    }


def supply(due, qty="10", *, firm=False, ref="PO-1/1"):
    return {"ref": ref, "item": "X", "qty": D(qty), "due_on": due, "firm": firm, "source_type": "purchase_order"}


@pytest.mark.parametrize(
    ("net", "fixed", "pack", "minimum", "expected"),
    [
        ("0", "12", "8", "10", "0"),
        ("0.0001", "12", "8", "10", "24"),
        ("24", "12", "8", "10", "24"),
        ("24.0001", "12", "8", "10", "48"),
        ("8", None, "8", "0", "8"),
        ("8.0001", None, "8", "0", "16"),
        ("24.0001", None, None, "10", "24.0001"),
    ],
)
def test_lots_round_up_to_the_common_increment(net, fixed, pack, minimum, expected):
    # Given independently configured purchase increments
    quantum = D("0.0001")

    # When the uncovered demand is sized
    actual = mrp.lot_qty(D(net), D(minimum), D(fixed) if fixed else None, D(pack) if pack else None, None, quantum)

    # Then exact multiples stay exact and nothing is ordered at zero
    assert actual == D(expected)


@pytest.mark.parametrize("bad", ["0", "0.00001", "NaN"])
def test_invalid_increments_are_refused(bad):
    # Given an unusable fixed lot
    fixed = D(bad)

    # When the policy is checked, even for zero net
    with pytest.raises(ValueError):
        mrp.lot_qty(D(0), D(0), fixed, None, None, D("0.0001"))

    # Then no planning quantity can be produced with that increment


def bom(version, part, qty, *, starts=MON, ends=None, status="active", batch=None):
    return {
        "parent": "X",
        "version": version,
        "status": status,
        "effective_from": starts,
        "effective_to": ends,
        "batch_qty": batch,
        "yield_pct": D(90),
        "parts": [{"component": part, "qty_per": D(qty), "scrap_pct": D(0), "uom": "NOS"}],
    }


def assembly(data):
    item = data["items"][0]
    data["items"].append({**item, "code": "Y"})
    item["make_or_buy"] = "make"


def test_formula_batches_and_packs_explode_whole_starts():
    # Given nine good units per batch and pack increments of six
    data = snapshot()
    assembly(data)
    data["boms"] = [bom(1, "Y", "4", batch=D(10))]
    data["policy"][0]["pack_qty"] = D(6)

    # When the ten-unit demand is planned
    parent, child = mrp.plan(data).lines

    # Then two batches are started and the components are required twice
    assert (parent["planned_qty"], parent["batches"], child["gross"]) == (D(18), D(2), D(8))


@pytest.mark.parametrize(
    ("need", "state", "release"), [(WED, "held_by_fence", 0), (THU, "ready", 10), (TUE, "held_by_fence", 0)]
)
def test_the_fence_includes_its_last_working_day(need, state, release):
    # Given Monday as day zero and a fence of two working days
    data = snapshot(need=need)
    data["policy"][0]["fence_workdays"] = 2

    # When the plan is calculated
    (line,) = mrp.plan(data).lines

    # Then only starts strictly after Wednesday are released
    assert (line["disposition"], line["planned_qty"], line["release_qty"]) == (state, D(10), D(release))


def test_firm_on_time_supply_is_reused_without_a_new_order():
    # Given a fixed firm order for the exact requirement
    data = snapshot()
    data["supply"] = [supply(WED, firm=True)]

    # When the same facts are replayed
    first = mrp.plan(data)
    second = mrp.plan(data)

    # Then its due quantity is counted once and stays frozen
    assert first == second
    assert first.exceptions == []
    assert first.lines[0]["incoming"] == D(10)
    assert first.lines[0]["release_qty"] == 0
    assert first.lines[0]["firm_refs"] == ["PO-1/1"]


def test_on_hand_keeps_stock_the_run_did_not_use():
    data = snapshot(qty="285.6")
    data["stock"] = [{"item": "X", "on_hand": D(460), "usable": D(400), "safety": D(30)}]

    (line,) = mrp.plan_with_details(data).lines

    assert (line["usable_on_hand"], line["on_hand"], line["safety"], line["net"]) == (D(460), D("315.6"), D(30), D(0))


def test_a_component_retains_the_earlier_need_even_when_the_first_shortage_is_later():
    jan, feb = date(2027, 1, 12), date(2027, 2, 10)
    data = snapshot(qty="3", need=jan)
    assembly(data)
    parent, component = data["items"]
    parent["lead_days"] = 2
    data["items"].append({**parent, "code": "APFC"})
    data["demands"].append({**data["demands"][0], "ref": "D2", "item": "APFC", "qty": D(4), "need_on": feb})
    data["boms"] = [bom(1, "Y", "1"), {**bom(1, "Y", "1"), "parent": "APFC"}]
    data["stock"] = [{"item": component["code"], "on_hand": D(3), "usable": D(3), "safety": D(0)}]

    line = next(line for line in mrp.plan_with_details(data).lines if line["item_code"] == "Y")

    assert (line["first_need_on"], line["need_on"]) == (date(2027, 1, 8), date(2027, 2, 8))
    assert [(c["demand_ref"], c["parent"], c["parent_due"], c["parent_lead_days"]) for c in line["claims"]] == [
        ("D1", "X", jan, 2),
        ("D2", "APFC", feb, 2),
    ]
    (shortage,) = line["pegs"]
    assert (shortage["demand_ref"], shortage["need_on"], shortage["qty"]) == ("D2", date(2027, 2, 8), D(4))


@pytest.mark.parametrize(
    ("due", "qty", "tolerance", "expected"),
    [
        (THU, "10", 0, [("bring_forward", WED, "10")]),
        (TUE, "10", 0, [("push_out", WED, "10")]),
        (WED, "10", 0, []),
        (THU, "10", 1, []),
        (WED, "20", 0, [("cancel_extra", None, "10")]),
    ],
)
def test_reschedule_advice_uses_signed_working_dates_and_remaining_supply(due, qty, tolerance, expected):
    # Given a supply receipt whose date and quantity may differ from the requirement
    data = snapshot()
    data["supply"] = [supply(due, qty)]
    data["policy"][0]["date_tolerance_workdays"] = tolerance

    # When the engine pegs the supply
    result = mrp.plan(data)

    # Then the advice describes the receipt without changing the purchase quantity
    assert [(row["kind"], row["target_due_on"], row["qty"]) for row in result.exceptions] == [
        (kind, target, D(amount)) for kind, target, amount in expected
    ]
    assert result.lines[0]["release_qty"] == (D(10) if due == THU else D(0))
    if due == THU:
        assert (result.lines[0]["incoming"], result.lines[0]["net"], result.lines[0]["reschedule_qty"]) == (0, 10, 10)


@pytest.mark.parametrize(("extra", "messages"), [("0.0001", 0), ("0.0002", 1)])
def test_quantity_tolerance_is_strict_after_a_partial_peg(extra, messages):
    # Given exact-date supply with a small unneeded balance
    data = snapshot()
    data["supply"] = [supply(WED, str(D(10) + D(extra)))]
    data["policy"][0]["qty_tolerance"] = D("0.0001")

    # When the remaining portion is evaluated
    result = mrp.plan(data)

    # Then only a strictly larger remainder gets a message
    assert len(result.exceptions) == messages
    if messages:
        assert result.exceptions[0]["qty"] == D(extra)


def test_dated_pegs_consume_supply_once_and_preserve_project_quantities():
    # Given two dated demands and one receipt shared between them
    data = snapshot(qty="4")
    data["demands"][0]["project_code"] = "P1"
    data["demands"] += [
        {"ref": "D2", "item": "X", "qty": D(6), "need_on": THU, "project_code": "P2"},
        {"ref": "D3", "item": "X", "qty": D(2), "need_on": THU, "project_code": None},
    ]
    data["supply"] = [supply(WED, "5")]

    # When Wednesday is covered first
    result = mrp.plan(data)

    # Then the balance is pegged one unit at a time and only the unmet demands are released
    (line,) = result.lines
    assert line["release_qty"] == 7
    assert line["pegs"] == [
        {"demand_ref": "D2", "project_code": "P2", "qty": D(5)},
        {"demand_ref": "D3", "project_code": None, "qty": D(2)},
    ]


@pytest.mark.parametrize(("day", "version", "gross"), [(WED, 1, 8), (THU, 3, 16), (date(2026, 11, 27), 2, 12)])
def test_bom_effectivity_is_inclusive_and_highest_active_version_wins(day, version, gross):
    # Given adjacent versions, one one-day override and a draft
    data = snapshot(day=day, qty="4", need=day)
    assembly(data)
    data["boms"] = [
        bom(1, "Y", "2", ends=WED),
        bom(2, "Y", "3", starts=THU),
        bom(3, "Y", "4", starts=THU, ends=THU),
        bom(4, "Y", "9", status="draft"),
    ]
    original = deepcopy(data)

    # When the plan is run and the input bill is later edited
    parent, child = mrp.plan(data).lines
    data["boms"][version - 1]["parts"][0]["qty_per"] = D(100)

    # Then the saved facts still replay the original decisions
    assert (parent["bom_version"], child["gross"]) == (version, D(gross))
    assert mrp.plan(original).lines == [parent, child]
    assert mrp.plan(data).lines[1]["gross"] == D(400)


@pytest.mark.parametrize("cycle", [False, True])
def test_a_missing_component_bill_or_selected_cycle_names_the_parent(cycle):
    # Given a made component with a missing bill or a bill that returns to its parent
    data = snapshot()
    assembly(data)
    data["items"][1]["make_or_buy"] = "make"
    data["boms"] = [bom(1, "Y", "1")]
    if cycle:
        data["boms"].append({**bom(1, "X", "1"), "parent": "Y"})

    # When the item is planned
    with pytest.raises(ValueError, match="Y"):
        mrp.plan(data)

    # Then no usable plan has been produced


SHARES = [{"supplier_code": "B", "pct": D(50)}, {"supplier_code": "A", "pct": D(50)}]


@pytest.mark.parametrize(("qty", "a", "b"), [(3, 2, 1), (4, 2, 2)])
def test_shares_distribute_whole_units_by_remainder_then_supplier(qty, a, b):
    # Given two equal configured shares
    # When the quantity is divided into whole units
    parts = mrp.split_qty(D(qty), SHARES, D(1))

    # Then any tied remainder goes to A and the total is conserved
    assert parts == [{"supplier_code": "A", "qty": D(a)}, {"supplier_code": "B", "qty": D(b)}]


def test_invalid_shares_or_input_quantum_are_refused():
    # Given a split below 100% and a separate input between quanta
    invalid = [{"supplier_code": "A", "pct": D("99.9999")}]

    # When an allocation is attempted
    with pytest.raises(ValueError):
        mrp.split_qty(D(3), invalid, D(1))
    with pytest.raises(ValueError):
        mrp.split_qty(D("3.1"), SHARES, D(1))

    # Then neither allocation is returned


def test_an_ineligible_required_supplier_stops_the_entire_allocation(monkeypatch):
    # Given a rule whose buyer would accept only supplier A
    monkeypatch.setattr(mrp_shares.policy, "lock", lambda db: None)
    monkeypatch.setattr(mrp_shares.policy, "get_shares", lambda *args: {"shares": SHARES, "revision": 3})
    monkeypatch.setattr(mrp_shares.policy, "get", lambda *args: {"policy": {"qty_quantum": D(1)}})

    # When the adapter checks the complete split
    result = mrp_shares.allocation_for(None, "X", "L", D(3), MON, lambda supplier, qty: supplier == "A")

    # Then sourcing receives all original shares with a stop
    assert result == {"revision": 3, "status": "stop", "parts": SHARES, "reason_code": "supplier_ineligible"}


def test_supply_due_for_a_later_need_is_pegged_there_before_rescheduling():
    # Given one Wednesday shortage and one Thursday demand with timely Thursday supply
    data = snapshot(need=WED)
    data["demands"].append({"ref": "D2", "item": "X", "qty": D(10), "need_on": THU, "project_code": None})
    data["supply"] = [supply(THU)]

    # When the planner nets all dates
    result = mrp.plan(data)

    # Then Thursday keeps its receipt and the purchase is pegged to Wednesday
    (line,) = result.lines
    assert (line["incoming"], line["reschedule_qty"], line["release_qty"]) == (D(10), D(0), D(10))
    assert line["pegs"] == [{"demand_ref": "D1", "project_code": None, "qty": D(10)}]
    assert result.exceptions == []


def test_quality_decision_keeps_the_reservation_wire_key(monkeypatch):
    from p2p.platform import routing, stock_api
    from p2p.receiving import quality

    # Given a quality decision that returned actual reservations
    done = quality.Decided(1, D(0), None, {"MR-1": {"X": D("2.125")}})
    monkeypatch.setattr(quality, "decide", lambda *args: done)

    # When the existing stock endpoint serializes the result
    got = stock_api.decide(
        1, {"to_usable": "2.125", "reason": "Inspected"}, None, routing.TenantContext("test", 1, "Store")
    )

    # Then the retained wire field carries the quantities
    assert got["reserved_now"] == {"MR-1": {"X": "2.125"}}
    assert "reservations" not in got
