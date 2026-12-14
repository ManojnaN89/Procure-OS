"""E357: the whole-RFQ award plan after round 2 (negotiation spec section 5, owner decisions of 14 December 2026).

Written from the spec alone. The RFQ of the worked example (copper winding wire 200 kg, a bearing 100 nos, a gasket set 500 nos;
three suppliers with freight 3,000 / 2,000 / 1,500 per order; first quote, round 1 and round 2 prices as in the spec) is made on
the main demo company; the Apex items RM-08, RM-09 and RM-07 stand in, renamed, and the last prices paid (858.00, 415.00,
18.50 at the plant) are planted as the owner. The set-up is gated on the spec's targets and walk-aways first.
After round 2 the plan the page recommends must be: copper to the first supplier, bearing and gasket to the third = two orders,
2,30,250.00; the orders 1,78,000.00 (the Manager approves, above Rs 1,00,000) and 52,250.00 (the buyer's award issues it); the
cheapest-per-item alternative 2,32,050.00 (three orders); no single supplier allowed. The oracle (`negot.best_plans`) tries every
assignment in whole paise and is checked against the spec's figures first. The recommended plan is then awarded and the orders read.
Prices, targets and walk-aways are per unit, net of discount, WITHOUT freight (owner, 14 Dec): after round 2 the outcomes are read on
the net quotes (Shree's copper 875.00 is an Award against 875.16; with its freight share added it would be 890.00 and only 'Can award').
The plan's approvers are read from the buyer's tier (`approval_limit` on the Negotiation page: an order above it goes up), then from the
orders the award really makes.
"""

from typing import Any

import negot as N
from g9 import Apex
from lib import Outcome

# --- routes and fields (all in evals/negot.py): AWARD_PLAN (the RFQ page's comparison.award_plan), F_REC, F_CHEAP, F_SINGLE, F_ORDERS, NEG_PAGE ---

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
    # The limits after round 2 (spec section 1): the walk-away is last paid + 5% and does not move; the target is the lowest of last
    # paid + 2% and the best OTHER quote as quoted (net), so the bearing's target falls to Deccan's 420.00 once Pune is the lead at 418.00.
    for code in N.SPEC_TARGET:
        plan = sc.item(code)["plan"]
        quotes = [N.D(p[code]) for p in N.ROUND2.values() if p.get(code)]
        want = N.target_with_quotes(sc.last_paid[ln[code]], quotes)
        check(
            N.D(plan["target"]) == want and N.D(plan["walk_away"]) == N.SPEC_WALK[code],
            f"{code}: after round 2 the target / walk-away are {plan['target']} / {plan['walk_away']}, the spec's rules give {want} / {N.SPEC_WALK[code]}",
        )
    answer = N.plan_answer(co, sc.rfq)
    rec, cheap = N.read_plan(answer, N.F_REC), N.read_plan(answer, N.F_CHEAP)
    want_sup = {ln[N.COPPER]: N.SHREE, ln[N.BEARING]: N.DECCAN, ln[N.GASKET]: N.DECCAN}
    check(
        rec.total == N.SPEC_AFTER_TOTAL,
        f"recommended plan total {rec.total}, the spec says {N.inr(N.SPEC_AFTER_TOTAL)}",
    )
    check(
        {k: v["total"] for k, v in rec.orders.items()}
        == {N.SHREE: N.SPEC_SHREE_ORDER, N.DECCAN: N.SPEC_DECCAN_ORDER},
        f"recommended orders { ({k: str(v['total']) for k, v in rec.orders.items()}) }, the spec says Shree {N.SPEC_SHREE_ORDER} and Deccan {N.SPEC_DECCAN_ORDER} (freight once per order)",
    )
    if rec.lines:
        check(
            rec.lines == want_sup,
            f"recommended items to suppliers {rec.lines}, the spec says {want_sup}",
        )
    # who approves: the API names no approver per order (the screen works it out); it gives the buyer's tier on the Negotiation page
    limit = sc.page().get("approval_limit")
    check(
        limit is not None and N.D(limit) == N.D("100000.00"),
        f"the buyer's tier on the Negotiation page is {limit!r}, the spec says orders up to Rs 1,00,000 are issued by the buyer's award",
    )
    if limit is not None:
        orders = {k: v["total"] for k, v in rec.orders.items()}
        check(
            orders.get(N.SHREE, N.D(0)) > N.D(limit),
            f"the 1,78,000.00 order should be above the buyer's tier ({limit}), so the Purchase manager approves it: {orders.get(N.SHREE)}",
        )
        check(
            orders.get(N.DECCAN, N.D("1e9")) <= N.D(limit),
            f"the 52,250.00 order should be inside the buyer's tier ({limit}), so the buyer's award issues it: {orders.get(N.DECCAN)}",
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
    check(
        not N.single_allowed(answer),
        f"no single supplier is allowed here (Shree's bearing and gasket and Pune's copper and gasket are above the walk-away, Deccan has no copper); the plan says {answer.get(N.F_SINGLE)!r}",
    )
    # the outcomes of the final round, per supplier per item, on the net quotes (spec section 5): none of the lanes may be landed
    page = sc.page()
    want_outcome = {
        N.COPPER: {N.SHREE: "award", N.PUNE: "drop"},
        N.BEARING: {N.PUNE: "award", N.DECCAN: "award", N.SHREE: "drop"},
        N.GASKET: {N.DECCAN: "award", N.SHREE: "drop", N.PUNE: "drop"},
    }
    for code, per in want_outcome.items():
        item = next(i for i in page["items"] if i["line"] == ln[code])
        got = {
            x["supplier"]: (x.get("outcome") or {}).get("kind")
            for x in item["lanes"]
            if x.get("eligible")
        }
        check(
            got == per,
            f"{code}: after round 2 the outcomes are {got}, the spec says {per} (target {item['plan']['target']}, walk-away {item['plan']['walk_away']}, net prices)",
        )
        for x in item["lanes"]:
            quoted = (
                N.D(N.ROUND2[x["supplier"]][code])
                if N.ROUND2[x["supplier"]].get(code)
                else None
            )
            if x.get("eligible") and quoted is not None:
                check(
                    N.D(x["now"]) == quoted,
                    f"{code}: {x['supplier']}'s price on the page is {x['now']}; the quote is {quoted} net, and the page compares net unit prices without freight",
                )
    text = N.deep_text(answer) + " " + N.deep_text(page)
    check(
        N.SPEC_BEFORE_TOTAL - N.SPEC_AFTER_TOTAL == N.SPEC_SAVING_VS_BEFORE,
        "the eval's own saving figure is wrong",
    )
    check(
        N.figure(text, N.SPEC_SAVING_VS_BEFORE),
        "the saving against the plan before round 2 (9,050.00) is not on the plan or the Negotiation page (not a requirement of the spec; informational)",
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
            co.people.get(str(s["approver"]), {}).get("designation") == "Manager"
            or "manager" in str(s["role"]).lower()
            for s in steps
        )
        check(
            manager and shree["status"] == "submitted",
            f"{shree['no']} should wait for the Manager: status {shree['status']}, steps {steps}",
        )
        refused = co.call(
            co.who("Buyer"), "POST", f"/api/purchase-orders/{shree['no']}/approve", {}
        )
        check(
            refused.status_code in (403, 409),
            f"the buyer approving the Manager's order answered {refused.status_code}, expected a refusal",
        )
    if deccan:
        _issue_as_buyer(co, check, deccan["no"])
    out.metrics["plan total"] = str(rec.total)
    out.metrics["orders"] = {k: str(v["total"]) for k, v in rec.orders.items()}
    out.metrics["cheapest per item"] = str(cheap.total)
    out.metrics["checks"] = check.done


def _issue_as_buyer(co: Apex, check: Any, po: str) -> None:
    """The 52,250.00 order (the buyer's tier) is not touchless, so the system does not issue it by itself. Its bearing price is far above
    the request's estimate (the stand-in item's standard price): it is first held for a price variance that the Manager accepts (a
    proposal), then it waits for a person who did not make it (rule PO-02: never the buyer who made it); once approved, the buyer
    issues (sends) it."""
    row = co.qd("select status, hold_reason, hold_proposal_id from po where no = :n", n=po)[0]
    if row["status"] == "draft" and row["hold_reason"] and row["hold_proposal_id"]:
        ok = co.call(co.who("Manager"), "POST", f"/api/admin/proposals/{row['hold_proposal_id']}/approve", {})
        co.work()
        check(ok.status_code == 200, f"{po}: the Manager accepting the price variance answered {ok.status_code} {ok.text[:200]}")
    steps = co.qd("select approver from po_approval_step where po_no = :p and status = 'pending'", p=po)
    seen = co.qd("select status, decision_reason from po where no = :n", n=po)[0]
    if seen["status"] == "submitted" and steps:
        r = co.call(str(steps[0]["approver"]), "POST", f"/api/purchase-orders/{po}/approve", {"comment": "E357"})
        co.work()
        check(r.status_code == 200, f"{po}: the approver's approval answered {r.status_code} {r.text[:200]}")
    r = co.call(co.who("Buyer"), "POST", f"/api/purchase-orders/{po}/send", {})
    co.work()
    now = co.qd("select status from po where no = :n", n=po)[0]["status"]
    check(
        now in ("sent", "acknowledged"),
        f"{po}: the 52,250.00 order should be issued once approved, its status is {now} (was {seen}; send answered {r.status_code} {r.text[:200]})",
    )
