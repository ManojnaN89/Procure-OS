"""E362: a plan that breaks a supplier's minimum order value or its all-items-or-none is not offered (negotiation spec section 4).

Written from the spec alone. Two items of 100 each (last paid 100.00, walk-away 105.00), no freight. Supplier A quotes both at 100.00.
The oracle (`negot.best_plans`) works the allowed plans out in whole paise; each step is checked to be a case where the limit changes
the answer (the unconstrained best plan differs), so a platform that ignores the limit is caught.
 1. B quotes only the first item at 95.00 with a minimum order value of 10,000.00 (goods 9,500.00 is short): B cannot win it alone.
    Not offered: B for the first and A for the second (19,500.00). Offered: A for both, 20,000.00.
 2. B's minimum becomes exactly 9,500.00 (the boundary: it is met): the mix B + A, 19,500.00 (a 2.50% saving), is offered.
 3. C quotes both (104.00 and 90.00) with all items or none: the mix B first + C second would give C only one of its two items:
    not offered; C for both (19,400.00) is. An award of the forbidden mix is refused, even with a reason; the allowed mix
    (B first, A second) awards.
"""

from typing import Any

import negot as N
from g9 import Apex
from lib import Outcome

# --- routes and fields (all in evals/negot.py): AWARD_PLAN (the RFQ page's comparison.award_plan), F_REC, Q_MIN_ORDER, Q_ALL_OR_NONE ---

ID = "E362"
TITLE = "A plan that breaks a minimum order value or all-items-or-none is not offered (and cannot be awarded)"
REQUIREMENT = "Negotiation spec s4: a quote may carry a minimum order value and/or 'all items or none'; a plan that breaks one is not allowed"
PREFIX = "e362"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    items = [(N.BEARING, 100, "100.00"), (N.GASKET, 100, "100.00")]
    sc = N.make_rfq(co, items, [N.SHREE, N.PUNE, N.DECCAN], box=box)
    x, y = sc.lines[N.BEARING], sc.lines[N.GASKET]
    A, B, C = N.SHREE, N.PUNE, N.DECCAN
    N.enter_ok(co, sc, A, {N.BEARING: "100.00", N.GASKET: "100.00"})
    N.enter_ok(co, sc, B, {N.BEARING: "95.00"}, extra={N.Q_MIN_ORDER: "10000.00"})
    N.enter_ok(
        co, sc, C, {N.BEARING: "106.00", N.GASKET: "106.00"}
    )  # parked above every walk-away until step 3
    N.gate_limits(sc, target=False)
    qty, walk = sc.qty, sc.walk()
    D = N.D

    def plan_is(
        label: str,
        offers: dict[str, N.Offer],
        want_total: str,
        want_orders: dict[str, str],
        differs: bool = True,
    ) -> None:
        plain = {s: N.Offer(o.prices, o.freight) for s, o in offers.items()}
        best = N.recommend(offers, qty, walk)[0]
        free = N.recommend(plain, qty, walk)[0]
        check(
            not differs
            or (best is not None and free is not None and best.total != free.total),
            f"{label}: the eval's own case does not tell a limit from none",
        )
        check(
            best is not None
            and best.total == D(want_total)
            and {k: str(v) for k, v in best.orders.items()} == want_orders,
            f"{label}: the eval's own plan is {best and best.orders}",
        )
        answer = N.plan_answer(co, sc.rfq)
        rec = N.read_plan(answer, N.F_REC)
        got = {k: str(v["total"]) for k, v in rec.orders.items()}
        check(
            rec.total == D(want_total) and got == want_orders,
            f"{label}: the plan is {rec.total} {got}, expected {want_total} {want_orders}",
        )
        text = N.deep_text(answer.get(N.F_REC))
        if differs and free is not None:
            check(
                not N.figure(text, free.total),
                f"{label}: the plan offers {free.total}, the plan that breaks the limit",
            )

    # ---- 1: B's minimum order value is not met by what it would win ----------------------------------------------------------
    offers = {
        A: N.Offer({x: D("100.00"), y: D("100.00")}),
        B: N.Offer({x: D("95.00")}, min_order=D("10000.00")),
        C: N.Offer({x: D("106.00"), y: D("106.00")}),
    }
    plan_is(
        "step 1 (minimum order value 10,000.00 against goods of 9,500.00)",
        offers,
        "20000.00",
        {A: "20000.00"},
    )
    # ---- 2: exactly met ------------------------------------------------------------------------------------------------------
    N.enter_ok(co, sc, B, {N.BEARING: "95.00"}, extra={N.Q_MIN_ORDER: "9500.00"})
    offers[B] = N.Offer({x: D("95.00")}, min_order=D("9500.00"))
    plan_is(
        "step 2 (minimum order value exactly 9,500.00)",
        offers,
        "19500.00",
        {B: "9500.00", A: "10000.00"},
        differs=False,
    )
    # ---- 3: all items or none ------------------------------------------------------------------------------------------------
    N.enter_ok(
        co,
        sc,
        C,
        {N.BEARING: "104.00", N.GASKET: "90.00"},
        extra={N.Q_ALL_OR_NONE: True},
    )
    offers[C] = N.Offer({x: D("104.00"), y: D("90.00")}, all_or_none=True)
    plan_is("step 3 (C all items or none)", offers, "19400.00", {C: "19400.00"})
    # the forbidden mixes cannot be awarded, even with a reason; the allowed one can
    r = co.award(sc.rfq, {x: B, y: C}, reason="E362: cheapest on paper")
    check(
        r.status_code in (409, 422),
        f"awarding B + C (C all items or none) answered {r.status_code}, expected a refusal",
    )
    check(not co.awards(sc.rfq), f"a refused award left rows: {co.awards(sc.rfq)}")
    r = co.award(sc.rfq, {x: B, y: A}, reason="E362: the buyer prefers the mix")
    check(
        r.status_code in (200, 202),
        f"awarding the allowed mix B + A answered {r.status_code} {r.text[:200]}",
    )
    out.metrics["checks"] = check.done
