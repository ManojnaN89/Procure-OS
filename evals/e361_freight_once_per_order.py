"""E361: freight is counted once per supplier order, in full, in the plan and on the order (negotiation spec section 4).

Written from the spec alone. Two items of 100 each (last paid 100.00, walk-away 105.00). Supplier A quotes both at 100.00 with
freight 1,000.00; supplier B quotes only the second at 90.00 with freight 500.00. One supplier (A for both) costs 21,000.00; the mix
(A the first item, B the second) costs 10,000 + 1,000 + 9,000 + 500 = 20,500.00, a saving of 2.38%, so the mix is recommended.
A wins only one of the two items it quoted and is still charged its FULL 1,000.00 once (a share of it, 500.00, would give 20,000.00,
and counting it per item 21,500.00). The plan says A's order 11,000.00 and B's 9,500.00; once the plan is awarded the orders carry
exactly one freight charge each: 1,000.00 and 500.00.
A third supplier quotes both at 105.00 (the walk-away) with freight 600.00. Its mix with B (first item to it, second to B) would cost
10,500 + 600 + 9,000 + 500 = 20,600.00, so it does not tie with the 20,500.00 mix (at freight 500.00 it would tie).
"""

from typing import Any

import negot as N
from g9 import Apex
from lib import Outcome

# --- routes and fields (all in evals/negot.py): AWARD_PLAN (the RFQ page's comparison.award_plan), F_REC, F_ORDERS, F_FREIGHT (the order's `charges`) ---

ID = "E361"
TITLE = "Freight once per order: a supplier winning some of its quoted items is charged its full freight once"
REQUIREMENT = "Negotiation spec s4: freight is counted once per supplier order, in the plan and on the order"
PREFIX = "e361"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    items = [(N.BEARING, 100, "100.00"), (N.GASKET, 100, "100.00")]
    sc = N.make_rfq(co, items, [N.SHREE, N.PUNE, N.DECCAN], box=box)
    first, second = sc.lines[N.BEARING], sc.lines[N.GASKET]
    offers = {
        N.SHREE: N.Offer({first: N.D("100.00"), second: N.D("100.00")}, N.D("1000.00")),
        N.PUNE: N.Offer({second: N.D("90.00")}, N.D("500.00")),
    }
    N.enter_ok(co, sc, N.SHREE, {N.BEARING: "100.00", N.GASKET: "100.00"}, "1000.00")
    N.enter_ok(co, sc, N.PUNE, {N.GASKET: "90.00"}, "500.00")
    N.enter_ok(co, sc, N.DECCAN, {N.BEARING: "105.00", N.GASKET: "105.00"}, "600.00")
    N.gate_limits(sc, target=False)
    qty, walk = sc.qty, sc.walk()
    offers[N.DECCAN] = N.Offer(
        {first: N.D("105.00"), second: N.D("105.00")}, N.D("600.00")
    )
    plan, single, mix = N.recommend(offers, qty, walk)
    assert plan and single and mix
    check(
        plan.orders == {N.SHREE: N.D("11000.00"), N.PUNE: N.D("9500.00")}
        and plan.total == N.D("20500.00"),
        f"the eval's own plan is {plan.orders}",
    )
    check(
        (single.total - mix.total) * 100 >= single.total * 2,
        "the eval's own case is not a 2% saving",
    )
    answer = N.plan_answer(co, sc.rfq)
    rec = N.read_plan(answer, N.F_REC)
    got = {k: v["total"] for k, v in rec.orders.items()}
    check(
        got == plan.orders,
        f"the plan's orders are { ({k: str(v) for k, v in got.items()}) }, expected { ({k: str(v) for k, v in plan.orders.items()}) }: freight in full, once, per order",
    )
    check(
        rec.total == plan.total, f"the plan totals {rec.total}, expected {plan.total}"
    )
    freight = {
        k: v["freight"] for k, v in rec.orders.items() if v["freight"] is not None
    }
    if freight:
        check(
            freight == {N.SHREE: N.D("1000.00"), N.PUNE: N.D("500.00")},
            f"the plan's freight per order is { ({k: str(v) for k, v in freight.items()}) }, expected 1,000.00 and 500.00",
        )

    done = co.award(sc.rfq, {first: N.SHREE, second: N.PUNE})
    check(
        done.status_code == 200,
        f"awarding the plan answered {done.status_code} {done.text[:200]}",
    )
    co.work()
    orders = {o["supplier_code"]: o for o in N.award_orders(co, sc.rfq)}
    check(
        set(orders) == {N.SHREE, N.PUNE},
        f"orders for {sorted(orders)}, expected one each for Shree and Pune",
    )
    for sup, want in ((N.SHREE, "1000.00"), (N.PUNE, "500.00")):
        o = orders.get(sup)
        if o is None:
            continue
        charges = co.qd(
            "select type, amount from po_charge where po_no = :p", p=o["no"]
        )
        freight_rows = [c for c in charges if c["type"] == "freight"]
        check(
            len(freight_rows) == 1 and N.D(freight_rows[0]["amount"]) == N.D(want),
            f"{o['no']} ({sup}): freight charges {[(c['type'], str(c['amount'])) for c in charges]}, expected one freight charge of {want}",
        )
    out.metrics["plan orders"] = {k: str(v) for k, v in got.items()}
    out.metrics["checks"] = check.done
