"""The MRP run page reads, for each buy line, its estimate, the buying route the versioned rule gives it, the likely
suppliers and the last price paid; for the run, how it started, why it waits, its orders and a summary from the figures.
Same small pump plan as test_mrp_service."""

from decimal import Decimal

from sqlalchemy import text
from test_mrp_service import (  # noqa: F401 - company and world are the fixtures
    LOC,
    ORDER,
    PART_A,
    PART_B,
    SHARED,
    World,
    _guard_setting,
    company,
    world,
)

from p2p.mrp import service
from p2p.platform import audit
from p2p.receiving.stock import post_count

D = Decimal


def _line(detail: dict[str, object], item: str) -> dict[str, object]:
    return next(ln for ln in detail["lines"] if ln["item_code"] == item)  # type: ignore[attr-defined, index]


def test_the_page_estimates_routes_and_prices_each_buy_line(world: World) -> None:
    # given the planner runs MRP by hand
    run = service.run(world.db, world.actor)

    # when the page reads the run
    detail = service.run_detail(world.db, str(run["no"]))

    # then it says a person started it, by hand
    assert detail["started"] == {"by": detail["by"], "mode": "manual"}
    assert detail["hold"] is None  # automatic release is off: nothing is held, the planner releases
    # the shared part was never bought: no last price, estimated at its standard price, an RFQ to one supplier because
    # no price was paid recently (its value is under the reorder limit)
    shared = _line(detail, SHARED)
    assert shared["last_paid"] is None
    assert shared["estimate_source"] == "standard price"
    assert D(str(shared["estimate_value"])) == D(str(shared["planned_qty"])) * 100
    route = shared["route"]
    assert route["kind"] == "rfq" and route["quotes"] == 1  # type: ignore[index]
    assert route["label"] == "RFQ to 1 supplier"  # type: ignore[index]
    assert route["reason"].startswith("under Rs 25,000; a direct reorder needs a price paid in the last")  # type: ignore[index]
    assert shared["no_recent_price"] is True
    # part A was ordered before at Rs 100: that is its last price and its estimate
    part_a = _line(detail, PART_A)
    assert D(str(part_a["last_paid"])) == 100
    assert str(part_a["estimate_source"]).startswith("last price paid on PO-T-")
    # the run's figures add up the lines, on the server
    buying = detail["buying"]
    values = [D(str(ln["estimate_value"])) for ln in detail["lines"] if "route" in ln]  # type: ignore[attr-defined, union-attr]
    assert len(values) == buying["lines"] == 3  # type: ignore[index]
    assert D(buying["total"]) == sum(values)  # type: ignore[index]
    # parts A and B were bought on the supplier's order here, and the loaded history of the old system gives that supplier
    # a delivery record: both are safe direct reorders; only the shared part, with no price paid, goes to quotation
    assert buying["direct"]["lines"] == 2 and buying["direct"]["value"] == "5200.00"  # type: ignore[index]
    assert buying["rfq"]["lines"] == 1 and buying["rfq"]["count"] == 1  # type: ignore[index]
    assert {ln["item_code"]: ln["route"]["kind"] for ln in detail["lines"] if "route" in ln} == {  # type: ignore[index, attr-defined, union-attr]
        PART_A: "reorder",
        PART_B: "reorder",
        SHARED: "rfq",
    }
    assert buying["rfq"]["basis"] == "one RFQ per category, as sourcing groups them"  # type: ignore[index]
    # the one order carries all three parts and their whole value
    (order,) = detail["run_orders"]  # type: ignore[misc]
    assert order["order_no"] == ORDER and order["parts"] == 3 and D(order["value"]) == sum(values)
    # the summary is written from the figures and names the part with no recent price
    summary = detail["summary"]
    assert "3 to buy" in summary["text"]  # type: ignore[index]
    assert any("Shared bought part C" in a["detail"] for a in summary["attention"])  # type: ignore[index]
    assert world.db.execute(text("select count(*) from audit_event where action like 'sourcing.%'")).scalar_one() == 0

    # and a run the background job starts says it started automatically
    automatic = service.run(world.db, audit.SYSTEM)
    assert service.run_detail(world.db, str(automatic["no"]))["started"]["mode"] == "automatic"  # type: ignore[index]


def test_the_quote_bands_hold_at_exactly_25000_and_200000(world: World) -> None:
    # given ten usable of the shared part: 30 needed + 5 safety - 10 = 25 to buy, never bought before
    post_count(world.db, world.uid("store"), SHARED, LOC, D(10), "usable stock for the band test")
    run = service.run(world.db, world.actor)
    assert D(str(_line(service.run_detail(world.db, str(run["no"])), SHARED)["planned_qty"])) == 25

    # when its standard price puts the line just under, exactly on, and just over each band
    for price, quotes, reason in (
        ("999.96", 1, "under Rs 25,000;"),  # Rs 24,999
        ("1000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 25,000
        ("8000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 2,00,000
        ("8000.04", 3, "value above Rs 2 lakh needs 3 competing quotes"),  # Rs 2,00,001
    ):
        world.db.execute(text("update item set standard_price = :p where code = :c"), {"p": D(price), "c": SHARED})
        world.db.commit()
        line = _line(service.run_detail(world.db, str(run["no"])), SHARED)

        # then the route asks for the quotes the rule's band says, read from the rule version in force
        assert D(str(line["estimate_value"])) == D(price) * 25
        assert line["route"]["quotes"] == quotes, price  # type: ignore[index]
        assert reason in line["route"]["reason"], price  # type: ignore[index]
        assert line["route_rule"] == "buying_route v1"


def test_a_held_run_says_why_in_words(world: World) -> None:
    # given automatic release on and a buy value above the Rs 5,00,000 limit
    _guard_setting(world)
    world.db.execute(text("update item set standard_price = 25000 where code = :c"), {"c": SHARED})
    world.db.commit()
    run = service.run(world.db, world.actor)
    assert run["release_guard"]["status"] == "held"  # type: ignore[index]

    # when the page reads it
    detail = service.run_detail(world.db, str(run["no"]))

    # then the reason gives the estimate and the limit in words, and the estimate is the page's own total
    total = D(detail["buying"]["total"])  # type: ignore[index]
    assert total > 500000
    assert detail["hold"] == (
        f"Waits because the estimate, Rs {_rupees(total)}, is above the Rs 5,00,000 automatic release limit"
    )
    assert detail["controls"]["auto_release"] is True  # type: ignore[index]
    assert detail["controls"]["release_limit_words"] == "Rs 5 lakh"  # type: ignore[index]
    down = detail["downstream"]
    assert (down["requests"], down["rfqs"], down["pos"]) == ([], [], [])  # type: ignore[index]
    assert down["quality"]["quality"] == {"done": False, "lines": ["Not started"]}  # type: ignore[index]


def _rupees(value: Decimal) -> str:
    from p2p.formulas.money import format_inr  # noqa: PLC0415

    return format_inr(value, symbol=False).removesuffix(".00")
