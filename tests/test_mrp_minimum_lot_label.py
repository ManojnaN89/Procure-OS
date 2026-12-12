"""A material line MRP planned only to reach the item's minimum lot says so: the line with no production order behind it
carries the minimum lot the run used, on the material request and on its stock check; every other line carries none."""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from test_mrp_service import LOC, PART_A, SHARED, World, _run, company, world  # noqa: F401 - fixtures

from p2p.mrp import service
from p2p.requests import material, stock_check

D = Decimal


def test_the_minimum_lot_top_up_line_names_the_minimum_lot(world: World) -> None:
    # given the shared part needs 29 net for the pump order and its minimum lot is 100
    world.db.execute(text("update item set lot_size_min = 100 where code = :c"), {"c": SHARED})
    world.db.commit()

    # when the plan runs and is released to the store
    run = _run(world)
    out = service.release(world.db, str(run["no"]), world.actor)

    # then the 29 the order needs and the 71 that reaches the lot of 100 are separate lines; only the top-up is labelled
    (mr,) = out["material_requests"]
    (request,) = material.listing(world.db, no=mr)
    assert request["location_code"] == LOC
    assert _split(request["lines"]) == (D(29), D(71), {"100"})
    assert any(ln["item_code"] == PART_A for ln in request["lines"])
    assert all(ln["minimum_lot"] is None for ln in request["lines"] if ln["item_code"] != SHARED)

    # and the stock check shows the same label on the same lines
    check = stock_check.detail(world.db, str(out["checks"][0]))
    assert check is not None
    assert _split(check["lines"]) == (D(29), D(71), {"100"})
    assert all(ln["minimum_lot"] is None for ln in check["lines"] if ln["item_code"] != SHARED)


def _split(lines: list[dict[str, Any]]) -> tuple[Decimal, Decimal, set[str]]:
    """The shared part's quantity the order needs, its top-up to the minimum lot, and the labels the top-up carries."""
    shared = [ln for ln in lines if ln["item_code"] == SHARED]
    needed = sum((D(str(ln["need_qty"])) for ln in shared if ln["minimum_lot"] is None), D(0))
    topped = [ln for ln in shared if ln["minimum_lot"] is not None]
    return needed, sum((D(str(ln["need_qty"])) for ln in topped), D(0)), {ln["minimum_lot"] for ln in topped}
