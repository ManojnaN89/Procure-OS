"""E363: a mix of suppliers is recommended only when it saves at least 2% over the best single supplier (negotiation spec section 4).

Written from the spec alone, in exact paise with freight included. Two items of 100 each (last paid 100.00, walk-away 105.00). Supplier A
quotes both at 100.00 with freight 1,000.00: the best single supplier costs 21,000.00. Supplier B quotes only the second item at a price
p (no freight). The mix (A the first, B the second) costs 10,000 + 1,000 + 100 p:
  p 96.00  -> 20,600.00 saves 400.00  = 1.90%  one supplier (A)
  p 95.82  -> 20,582.00 saves 418.00  = 1.99%  one supplier (A), the paisa under the boundary
  p 95.80  -> 20,580.00 saves 420.00  = 2.00%  the mix: exactly 2%, (single - mix) x 100 = single x 2
  p 95.00  -> 20,500.00 saves 500.00  = 2.38%  the mix
Each is entered as a revision of B's quote and the plan read. The eval proves its own boundary in Decimal first.
"""

from typing import Any

import negot as N
from g9 import Apex, js
from lib import Outcome

# --- names this eval assumes (all in evals/negot.py): AWARD_PLAN, F_REC, F_SINGLE, F_ALLOWED ---

ID = "E363"
TITLE = "The 2% rule: a mix saving under 2% gives one supplier; 2.00% or more gives the mix"
REQUIREMENT = "Negotiation spec s4: one supplier for everything unless a mix of suppliers (at most 3) saves at least 2% over the best single supplier"
PREFIX = "e363"
CASES = [("96.00", False), ("95.82", False), ("95.80", True), ("95.00", True)]


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    items = [(N.BEARING, 100, "100.00"), (N.GASKET, 100, "100.00")]
    sc = N.make_rfq(co, items, [N.SHREE, N.PUNE, N.DECCAN], box=box)
    x, y = sc.lines[N.BEARING], sc.lines[N.GASKET]
    N.enter_ok(co, sc, N.SHREE, {N.BEARING: "100.00", N.GASKET: "100.00"}, "1000.00")
    N.enter_ok(co, sc, N.DECCAN, {N.BEARING: "105.00", N.GASKET: "105.00"}, "1000.00")  # dearer than A: never the best
    N.enter_ok(co, sc, N.PUNE, {N.GASKET: "96.00"}, "0.00")
    N.gate_limits(sc, target=False)
    single = N.D("21000.00")
    shown: dict[str, str] = {}
    for price, mix_wanted in CASES:
        offers = {
            N.SHREE: N.Offer({x: N.D("100.00"), y: N.D("100.00")}, N.D("1000.00")),
            N.PUNE: N.Offer({y: N.D(price)}),
            N.DECCAN: N.Offer({x: N.D("105.00"), y: N.D("105.00")}, N.D("1000.00")),
        }
        plan, best_single, mix = N.recommend(offers, sc.qty, sc.walk())
        assert plan and best_single and mix
        saving = best_single.total - mix.total
        check(
            best_single.total == single,
            f"p {price}: the eval's own best single is {best_single.total}",
        )
        check(
            ((saving * 100) >= (best_single.total * 2)) == mix_wanted,
            f"p {price}: the eval's own boundary is wrong (saving {saving} of {best_single.total})",
        )
        check(
            (len(plan.orders) > 1) == mix_wanted,
            f"p {price}: the eval's own plan has {len(plan.orders)} orders",
        )
        if price == "95.80":
            check(
                saving * 100 == best_single.total * 2,
                "the 2.00% boundary is not exact in the eval's own figures",
            )
        N.enter_ok(co, sc, N.PUNE, {N.GASKET: price}, "0.00")
        r = N.call(co, "Buyer", "GET", N.AWARD_PLAN.format(rfq=sc.rfq), "AWARD_PLAN")
        check(
            r.status_code == 200,
            f"p {price}: the award plan answered {r.status_code} {r.text[:200]}",
        )
        rec = N.read_plan(js(r), N.F_REC)
        got = {k: str(v["total"]) for k, v in rec.orders.items()}
        want = {k: str(v) for k, v in plan.orders.items()}
        check(
            rec.total == plan.total and got == want,
            f"p {price} (saving {saving} of {best_single.total}, {saving * 100 / best_single.total:.4f}%): the plan is {rec.total} {got}, expected {plan.total} {want} ({'a mix' if mix_wanted else 'one supplier'})",
        )
        shown[price] = "mix" if len(rec.orders) > 1 else "one supplier"
    out.metrics["recommended by Pune's price"] = shown
    out.metrics["checks"] = check.done
