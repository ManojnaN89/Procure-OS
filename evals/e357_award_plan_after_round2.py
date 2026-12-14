"""E357: the whole-RFQ award plan after round 2 (negotiation spec section 5, owner decisions of 14 December 2026).

Written from the spec alone. The RFQ of the worked example (copper winding wire 200 kg, a bearing 100 nos, a gasket set 500 nos;
three suppliers with freight 3,000 / 2,000 / 1,500 per order; first quote, round 1 and round 2 prices as in the spec) is made on
the main demo company; the Apex items RM-08, RM-09 and RM-07 stand in, renamed, and the last prices paid (858.00, 415.00,
18.50 at the plant) are planted as the owner. The set-up is gated on the spec's targets and walk-aways first.
After round 2 the plan the page recommends must be: copper to the first supplier, bearing and gasket to the third = two orders,
2,30,250.00; the orders 1,78,000.00 (the Manager approves, above Rs 1,00,000) and 52,250.00 (the buyer's award issues it); the
cheapest-per-item alternative 2,32,050.00 (three orders); no single supplier allowed. The oracle (`negot.best_plans`) tries every
assignment in whole paise and is checked against the spec's figures first. The recommended plan is then awarded and the orders read.
"""

from typing import Any

import negot as N
from g9 import Apex, js
from lib import Outcome

# --- names this eval assumes (all in evals/negot.py): AWARD_PLAN, F_REC, F_CHEAP, F_SINGLE, F_ALLOWED, F_ORDERS, F_APPROVER ---

ID = "E357"
TITLE = "The award plan after round 2: one plan for the whole RFQ, freight once per order, cheapest-per-item beside it"
REQUIREMENT = (
    "Negotiation spec s4-s5: after round 2 the recommended plan is copper to Shree, bearing and gasket to Deccan = 2 orders, "
    "2,30,250.00 (1,78,000.00 for the Manager, 52,250.00 issued by the buyer); the cheapest per item is 2,32,050.00; "
    "no single supplier is allowed"
)
PREFIX = "e357"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.spec_scene(co, box, 2)
    N.spec_oracle_selfcheck(sc, check)
    ln = sc.lines
    # the limits do not move after round 2 (the spec's outcomes are against the targets of round 2)
    for code, ask in N.SPEC_TARGET.items():
        plan = sc.item(code)["plan"]
        check(
            N.D(plan["target"]) == ask and N.D(plan["walk_away"]) == N.SPEC_WALK[code],
            f"{code}: after round 2 the target / walk-away are {plan['target']} / {plan['walk_away']}, the spec keeps {ask} / {N.SPEC_WALK[code]}",
        )
    r = N.call(co, "Buyer", "GET", N.AWARD_PLAN.format(rfq=sc.rfq), "AWARD_PLAN")
    check(r.status_code == 200, f"the award plan answered {r.status_code} {r.text[:200]}")
    answer = js(r)
    rec, cheap = N.read_plan(answer, N.F_REC), N.read_plan(answer, N.F_CHEAP)
    want_sup = {ln[N.COPPER]: N.SHREE, ln[N.BEARING]: N.DECCAN, ln[N.GASKET]: N.DECCAN}
    check(
        rec.total == N.SPEC_AFTER_TOTAL,
        f"recommended plan total {rec.total}, the spec says {N.inr(N.SPEC_AFTER_TOTAL)}",
    )
    check(
        {k: v["total"] for k, v in rec.orders.items()} == {N.SHREE: N.SPEC_SHREE_ORDER, N.DECCAN: N.SPEC_DECCAN_ORDER},
        f"recommended orders { ({k: str(v['total']) for k, v in rec.orders.items()}) }, the spec says Shree {N.SPEC_SHREE_ORDER} and Deccan {N.SPEC_DECCAN_ORDER} (freight once per order)",
    )
    if rec.lines:
        check(
            rec.lines == want_sup,
            f"recommended items to suppliers {rec.lines}, the spec says {want_sup}",
        )
    approvers = {k: v["approver"].lower() for k, v in rec.orders.items()}
    check(
        "manager" in approvers.get(N.SHREE, ""),
        f"the 1,78,000.00 order should be approved by the Manager (above Rs 1,00,000), the plan says {approvers.get(N.SHREE)!r}",
    )
    check(
        "buyer" in approvers.get(N.DECCAN, ""),
        f"the 52,250.00 order should be issued by the buyer's award, the plan says {approvers.get(N.DECCAN)!r}",
    )
    check(
        cheap.total == N.SPEC_CHEAPEST_TOTAL,
        f"cheapest-per-item total {cheap.total}, the spec says {N.inr(N.SPEC_CHEAPEST_TOTAL)}",
    )
    check(
        len(cheap.orders) == 3,
        f"cheapest per item should be three orders, the plan has {len(cheap.orders)}",
    )
    if cheap.lines:
        check(
            cheap.lines.get(ln[N.BEARING]) == N.PUNE,
            f"cheapest per item sends the bearing to {cheap.lines.get(ln[N.BEARING])}, the spec says Pune",
        )
    check(
        cheap.total - rec.total == N.D("1800.00"),
        f"the cheapest per item should cost 1,800.00 more than the plan, it costs {cheap.total - rec.total}",
    )
    single = answer.get(N.F_SINGLE)
    allowed = single.get(N.F_ALLOWED) if isinstance(single, dict) else single
    check(
        allowed is False,
        f"no single supplier is allowed here (Shree's bearing and gasket and Pune's copper and gasket are above the walk-away, Deccan has no copper); the plan says {single!r}",
    )
    text = N.deep_text(answer)
    check(
        N.SPEC_BEFORE_TOTAL - N.SPEC_AFTER_TOTAL == N.SPEC_SAVING_VS_BEFORE,
        "the eval's own saving figure is wrong",
    )
    check(
        N.figure(text, N.SPEC_SAVING_VS_BEFORE),
        "the saving against the plan before round 2 (9,050.00) is not on the plan",
        "low",
    )

    # the recommended plan awarded: two orders, one freight each, the right approvers
    r = co.award(sc.rfq, want_sup)
    check(
        r.status_code == 200,
        f"awarding the recommended plan answered {r.status_code} {r.text[:200]}",
    )
    co.work()
    orders = N.award_orders(co, sc.rfq)
    check(
        len(orders) == 2,
        f"the recommended plan should make two orders, the platform made {len(orders)}: {[o['no'] for o in orders]}",
    )
    by_sup = {o["supplier_code"]: o for o in orders}
    for sup, want in ((N.SHREE, N.SPEC_SHREE_ORDER), (N.DECCAN, N.SPEC_DECCAN_ORDER)):
        o = by_sup.get(sup)
        if o is None:
            check(False, f"no order for {sup}")
            continue
        check(
            want in N.order_figure(co, o),
            f"{o['no']} ({sup}): value before GST {sorted(map(str, N.order_figure(co, o)))}, the plan says {want}",
        )
    shree, deccan = by_sup.get(N.SHREE), by_sup.get(N.DECCAN)
    if shree:
        steps = co.qd(
            "select role, approver, status from po_approval_step where po_no = :p",
            p=shree["no"],
        )
        manager = any(
            co.people.get(str(s["approver"]), {}).get("designation") == "Manager" or "manager" in str(s["role"]).lower()
            for s in steps
        )
        check(
            manager and shree["status"] == "submitted",
            f"{shree['no']} should wait for the Manager: status {shree['status']}, steps {steps}",
        )
        refused = co.call(co.who("Buyer"), "POST", f"/api/purchase-orders/{shree['no']}/approve", {})
        check(
            refused.status_code in (403, 409),
            f"the buyer approving the Manager's order answered {refused.status_code}, expected a refusal",
        )
    if deccan:
        check(
            deccan["status"] not in ("draft", "submitted"),
            f"{deccan['no']}: the buyer's award should issue the 52,250.00 order, its status is {deccan['status']}",
        )
    out.metrics["plan total"] = str(rec.total)
    out.metrics["orders"] = {k: str(v["total"]) for k, v in rec.orders.items()}
    out.metrics["cheapest per item"] = str(cheap.total)
    out.metrics["checks"] = check.done
