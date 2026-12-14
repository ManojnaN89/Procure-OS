"""E360: an award above the walk-away needs a reason and the Manager, never silent (negotiation spec section 4).

Written from the spec alone. A two-item RFQ (bearing 100 nos, last paid 415.00, walk-away 435.75; gasket set 500 nos, last paid
18.50, walk-away 19.43), three suppliers. Bearing: Shree 435.75 (exactly the walk-away) and the cheapest; gasket: Pune 19.44 (one paisa
above the walk-away) and the cheapest. The buyer awards bearing to Shree and gasket to Pune:
- with no reason: refused, nothing awarded, no proposal;
- with a reason: an award is ONE decision, so the whole award (both lines) waits as one proposal for the Manager, with the gasket
  (one paisa above the walk-away) named as the reason and the bearing (exactly the walk-away) NOT named as above it; marked
  'Above walk-away · needs Manager' on the page; an audit row keeps the reason;
- the buyer cannot approve the proposal; the Manager can, and then both lines are awarded: bearing to Shree, gasket to Pune.
The walk-away is the item's net unit price limit (last paid + 5%, no freight): 435.75 and 19.43 are compared with the quoted unit price.
"""

from typing import Any

import negot as N
from g9 import Apex, js
from lib import Outcome

# --- routes and fields (all in evals/negot.py): AWARD_PREVIEW (above_walk_away, decider), the proposal rows, ABOVE_WALK_AWAY, NEEDS_MANAGER ---

ID = "E360"
TITLE = "An award above the walk-away: refused without a reason; with one it waits for the Manager, never silent"
REQUIREMENT = (
    "Negotiation spec s4: a price above the walk-away may be awarded only with a written reason, and that award needs the "
    "Manager's approval (a proposal), marked 'Above walk-away · needs Manager'; exactly the walk-away needs neither"
)
PREFIX = "e360"
REASON = "E360: Pune is the only supplier who can deliver the gaskets this week"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    items = [(N.BEARING, 100, "415.00"), (N.GASKET, 500, "18.50")]
    sc = N.make_rfq(co, items, [N.SHREE, N.PUNE, N.DECCAN], box=box)
    quotes = {
        N.SHREE: {N.BEARING: "435.75", N.GASKET: "19.45"},
        N.PUNE: {N.BEARING: "440.00", N.GASKET: "19.44"},
        N.DECCAN: {N.BEARING: "450.00", N.GASKET: "19.60"},
    }
    for sup, prices in quotes.items():
        N.enter_ok(co, sc, sup, prices, "0.00")
    N.gate_limits(sc)
    walk = sc.walk()
    check(
        walk[sc.lines[N.BEARING]] == N.D("435.75")
        and walk[sc.lines[N.GASKET]] == N.D("19.43"),
        "the eval's own walk-aways are wrong",
    )
    bearing, gasket = sc.lines[N.BEARING], sc.lines[N.GASKET]
    choices = {bearing: N.SHREE, gasket: N.PUNE}

    def pending() -> list[int]:
        return [
            r[0]
            for r in co.q(
                "select id from proposal where status = 'pending' and payload::text like :r",
                r=f"%{sc.rfq}%",
            )
        ]

    before = set(pending())

    # ---- the preview, before anything is awarded --------------------------------------------------------------------------
    preview = js(
        N.call(
            co,
            "Buyer",
            "POST",
            N.AWARD_PREVIEW.format(rfq=sc.rfq),
            "AWARD_PREVIEW",
            {"choices": choices},
        )
    )
    above = preview.get("above_walk_away") or []
    check(
        len(above) == 1
        and "19.44" in str(above[0])
        and str(preview.get("decider", "")).lower() == "manager",
        f"the preview should name the gasket (19.44 above 19.43) and the Manager as the decider: {above} / {preview.get('decider')!r}",
    )

    # ---- no reason: refused, nothing written -----------------------------------------------------------------------------
    r = co.award(sc.rfq, choices)
    check(
        r.status_code in (409, 422),
        f"an award with a price above the walk-away and no reason answered {r.status_code}, expected a refusal",
    )
    check(not co.awards(sc.rfq), f"a refused award left rows: {co.awards(sc.rfq)}")
    check(set(pending()) == before, "a refused award opened a proposal")

    # ---- with a reason: the gasket waits for the Manager ---------------------------------------------------------------------
    r = co.award(sc.rfq, choices, reason=REASON)
    check(
        r.status_code in (200, 202),
        f"the award with a reason answered {r.status_code} {r.text[:200]}",
    )
    awards = {a["rfq_line_no"]: a["supplier_code"] for a in co.awards(sc.rfq)}
    check(
        not awards,
        f"a line above the walk-away (the gasket at 19.44 against 19.43) was awarded without the Manager, the award is one decision: {awards}",
    )
    new = sorted(set(pending()) - before)
    check(
        len(new) == 1,
        f"the gasket above the walk-away should open exactly one proposal, {len(new)} opened ({new})",
    )
    reasons = (
        co.one("select summary from proposal where id = :i", i=new[0]) if new else ""
    ) or ""
    check(
        "19.44" in reasons and "19.43" in reasons and "435.75" not in reasons,
        f"the proposal should name the gasket (19.44 above the walk-away 19.43) as the reason and not the bearing at exactly its walk-away (435.75): {reasons!r}",
    )
    # The words 'Above walk-away · needs Manager' are drawn by the screen only (browser test); the API carries no such text.
    # Before the Manager decides, the written reason is on the proposal (its summary or payload, or the proposal.create row).
    if new:
        held = co.one(
            "select count(*) from proposal where id = :i and (summary like :r or payload::text like :r)",
            i=new[0],
            r=f"%{REASON}%",
        ) or co.one(
            "select count(*) from audit_event where action = 'proposal.create' and entity_id = :i and after::text like :r",
            i=str(new[0]),
            r=f"%{REASON}%",
        )
        check(int(held or 0) >= 1, "the written reason is not on the proposal the Manager decides")

    # ---- who may approve it ----------------------------------------------------------------------------------------------
    if new:
        refused = co.call(
            co.who("Buyer"), "POST", f"/api/admin/proposals/{new[0]}/approve", {}
        )
        check(
            refused.status_code == 403,
            f"the buyer approving an above-walk-away award answered {refused.status_code}, only the Manager may",
        )
        check(
            not co.awards(sc.rfq),
            "the buyer's refused approval still awarded something",
        )
        ok = co.call(
            co.who("Manager"), "POST", f"/api/admin/proposals/{new[0]}/approve", {}
        )
        co.work()
        check(
            ok.status_code == 200,
            f"the Manager's approval answered {ok.status_code} {ok.text[:200]}",
        )
        done = {a["rfq_line_no"]: a["supplier_code"] for a in co.awards(sc.rfq)}
        check(
            done == {bearing: N.SHREE, gasket: N.PUNE},
            f"after the Manager's approval both lines should be awarded (bearing to Shree, gasket to Pune): {done}",
        )
        kept = co.one(
            "select count(*) from audit_event where action = 'rfq.award' and reason like :r",
            r=f"%{REASON}%",
        )
        check(int(kept or 0) >= 1, "no rfq.award audit row keeps the written reason after the Manager approved")
    out.metrics["awards before the Manager"] = awards
    out.metrics["checks"] = check.done
