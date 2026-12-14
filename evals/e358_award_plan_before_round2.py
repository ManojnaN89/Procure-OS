"""E358: the award plan before round 2, and the screen before the final round (negotiation spec section 5, 'Before round 2').

Written from the spec alone, on the RFQ of the worked example after round 1 has been sent and answered (see E357). If the RFQ were
awarded now: copper to Shree, bearing to Pune, gasket to Deccan = three orders, 2,39,300.00 with freight (1,83,000.00 +
45,200.00 + 11,100.00). Leads: copper Shree 900.00 (24.84 above the target), bearing Pune 432.00 (8.70), gasket Deccan 19.20 (0.33);
saving if each lead reaches its target 4,968.00 + 870.00 + 165.00 = 6,003.00. Outcomes (Award / Can award / Drop) show only
after the final round: no lane has one now. After round 2 the same items show them (E357 holds the prices).
"""

from typing import Any

import negot as N
from g9 import Apex, js
from lib import Outcome

# --- names this eval assumes (all in evals/negot.py): AWARD_PLAN, F_REC, F_ORDERS, F_ROLE ---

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
    r = N.call(co, "Buyer", "GET", N.AWARD_PLAN.format(rfq=sc.rfq), "AWARD_PLAN")
    check(r.status_code == 200, f"the award plan answered {r.status_code} {r.text[:200]}")
    rec = N.read_plan(js(r), N.F_REC)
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
            rec.lines == {ln[N.COPPER]: N.SHREE, ln[N.BEARING]: N.PUNE, ln[N.GASKET]: N.DECCAN},
            f"items to suppliers {rec.lines}: the spec says copper Shree, bearing Pune, gasket Deccan",
        )
    # leads and their gaps: the lead is the cheapest now (the gap is a unit price against the target; section 5 has no freight in it)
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
        if lane is not None and lane.get("gap") and N.D(lane["gap"]["gap"]) != gaps[code]:
            check(
                False,
                f"{code}: the lead is {lane['gap']['gap']} above the target; section 5 says {gaps[code]} (the header of the spec says 'landed', section 5 shows prices without freight)",
                "low",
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
