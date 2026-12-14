"""E358: the award plan before round 2, and the screen before the final round (negotiation spec section 5, 'Before round 2').

Written from the spec alone, on the RFQ of the worked example after round 1 has been sent and answered (see E357). If the RFQ were
awarded now: copper to Shree, bearing to Pune, gasket to Deccan = three orders, 2,39,300.00 with freight (1,83,000.00 +
45,200.00 + 11,100.00). Leads: copper Shree 900.00 (24.84 above the target), bearing Pune 432.00 (8.70), gasket Deccan 19.20 (0.33);
saving if each lead reaches its target 4,968.00 + 870.00 + 165.00 = 6,003.00. Outcomes (Award / Can award / Drop) show only
after the final round: no lane has one now. After round 2 the same items show them (E357 holds the prices).

Everything is per unit, NET of discount and WITHOUT freight (owner, 14 Dec): the lead's gap is its quoted price minus the target
(900.00 - 875.16 = 24.84, not 915.00 with Shree's freight share), and Shree's copper at 900.00 is INSIDE the walk-away 900.90 (landed
it would be 915.00, above it), which is why the plan still gives the copper to Shree: 2,39,300.00 with the three freights counted once.
"""

from typing import Any

import negot as N
from g9 import Apex
from lib import Outcome

# --- routes and fields (all in evals/negot.py): AWARD_PLAN (the RFQ page's comparison.award_plan), F_REC, F_ORDERS, NEG_PAGE ---

ID = "E358"
TITLE = "The award plan before round 2: three orders, 2,39,300.00; leads, saving at target and no outcome badges yet"
REQUIREMENT = (
    "Negotiation spec s3-s5: before round 2 the plan is copper Shree, bearing Pune, gasket Deccan = 3 orders, 2,39,300.00; "
    "leads and their gaps; saving at target 6,003.00; outcomes show only after the final round"
)
PREFIX = "e358"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.spec_scene(co, box, 1)
    N.spec_oracle_selfcheck(sc, check)
    ln = sc.lines
    rec = N.read_plan(N.plan_answer(co, sc.rfq), N.F_REC)
    check(
        rec.total == N.SPEC_BEFORE_TOTAL,
        f"the plan before round 2 totals {rec.total}, the spec says {N.inr(N.SPEC_BEFORE_TOTAL)}",
    )
    got = {k: v["total"] for k, v in rec.orders.items()}
    want = {
        N.SHREE: N.D("183000.00"),
        N.PUNE: N.D("45200.00"),
        N.DECCAN: N.D("11100.00"),
    }
    check(
        got == want,
        f"the three orders are { ({k: str(v) for k, v in got.items()}) }, the spec's prices make { ({k: str(v) for k, v in want.items()}) } (freight once each)",
    )
    if rec.lines:
        check(
            rec.lines
            == {ln[N.COPPER]: N.SHREE, ln[N.BEARING]: N.PUNE, ln[N.GASKET]: N.DECCAN},
            f"items to suppliers {rec.lines}: the spec says copper Shree, bearing Pune, gasket Deccan",
        )
    # leads and their gaps: the lead is the cheapest NET unit price now; the gap is that price against the target (no freight in it)
    leads = {N.COPPER: N.SHREE, N.BEARING: N.PUNE, N.GASKET: N.DECCAN}
    gaps = {N.COPPER: N.D("24.84"), N.BEARING: N.D("8.70"), N.GASKET: N.D("0.33")}
    page = sc.page()
    for code, sup in leads.items():
        item = next(i for i in page["items"] if i["line"] == ln[code])
        lane = next((x for x in item["lanes"] if x.get("is_ask")), None)
        check(
            lane is not None and lane["supplier"] == sup,
            f"{code}: the lead is {lane and lane['supplier']}, the spec says {sup}",
        )
        if lane is not None:
            check(
                N.D(lane["now"]) <= N.D(item["plan"]["walk_away"]) or code != N.COPPER,
                f"{code}: Shree's copper {lane['now']} is inside the walk-away {item['plan']['walk_away']} on the net price (900.00 against 900.90)",
            )
            check(
                N.D(lane["now"]) == N.D(N.ROUND1[sup][code]),
                f"{code}: the lead's price on the page is {lane['now']}; its quote is {N.ROUND1[sup][code]} net of freight, and the page compares net unit prices",
            )
            check(
                lane.get("gap") is not None and N.D(lane["gap"]["gap"]) == gaps[code],
                f"{code}: the lead is {lane.get('gap') and lane['gap']['gap']} above the target; section 5 says {gaps[code]} (net unit price minus target, no freight)",
            )
        check(
            not any(x.get("outcome") for x in item["lanes"]),
            f"{code}: an outcome badge shows before the final round: {[x.get('outcome') for x in item['lanes']]}",
        )
    tile = page["tiles"].get("saving_at_target")
    check(
        tile is not None and N.D(tile) == N.SPEC_SAVING_AT_TARGET,
        f"saving if each lead reaches its target is {tile}, the spec says {N.SPEC_SAVING_AT_TARGET}",
    )
    out.metrics["plan before round 2"] = str(rec.total)
    out.metrics["orders"] = {k: str(v) for k, v in got.items()}
    out.metrics["checks"] = check.done
