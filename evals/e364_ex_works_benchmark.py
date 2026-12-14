"""E364: an ex-works benchmark does not set the target; it is shown, with the reason (negotiation spec section 1).

Written from the spec alone. One item (bearing, 100 nos, last paid 100.00: target 102.00, walk-away 105.00), three suppliers.
1. A verified ex-works benchmark of 80.00 (effective 2 Nov 2026, in the plant's region; the others 3 and 4 Nov): the target stays 102.00, basis last paid
   (not 80.00 + 2% = 81.60); the page shows the benchmark as not counting, with the reason
   "ex works: not comparable with a delivered price".
2. An unverified delivered benchmark of 90.00: still not counting, the target stays 102.00.
3. A verified delivered benchmark of 97.00: the lowest counting benchmark + 2% = 98.94 is below last paid + 2%: the target is 98.94,
   basis market; the walk-away (last paid + 5%) stays 105.00. The ex-works 80.00 still does not count.
"""

from typing import Any

import negot as N
from g9 import Apex, js
from lib import Outcome

# --- names this eval assumes (all in evals/negot.py): EX_WORKS_REASON (the words on the page); the benchmark API exists ---

ID = "E364"
TITLE = "An ex-works benchmark does not set the target; it is shown with the reason"
REQUIREMENT = "Negotiation spec s1: only benchmarks on the delivered basis count; an ex-works benchmark is shown as not counting, with the reason"
PREFIX = "e364"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.make_rfq(co, [(N.BEARING, 100, "100.00")], [N.SHREE, N.PUNE, N.DECCAN], box=box)
    for sup, price in ((N.SHREE, "110.00"), (N.PUNE, "111.00"), (N.DECCAN, "112.00")):
        N.enter_ok(co, sc, sup, {N.BEARING: price})
    N.gate_limits(sc)
    uom = co.one("select uom from rfq_line where rfq_no = :r", r=sc.rfq)

    def bench(price: str, basis: str, verify: bool, day: str) -> int:
        body = {
            "item_code": N.BEARING, "price": price, "uom": uom, "basis": basis, "effective_date": day, "region_code": "MH",
            "source_kind": "market_survey", "source_name": f"E364 {basis} list", "source_ref": "eval", "note": "synthetic, E364",
        }  # fmt: skip
        r = co.call(co.who("Buyer"), "POST", "/api/benchmarks", body)
        if r.status_code not in (200, 201) or not js(r).get("id"):
            raise N.Setup(f"entering the {basis} benchmark answered {r.status_code} {r.text[:200]}")
        bid = int(js(r)["id"])
        if verify:
            v = co.call(
                co.who("Manager"),
                "POST",
                f"/api/benchmarks/{bid}/verify",
                {"note": "E364"},
            )
            if v.status_code != 200:
                raise N.Setup(f"verifying benchmark {bid} answered {v.status_code} {v.text[:200]}")
        co.work()
        return bid

    def plan() -> dict[str, Any]:
        return sc.item(N.BEARING)["plan"]  # type: ignore[no-any-return]

    bench("80.00", "ex_works", True, "2026-11-02")
    p = plan()
    check(
        N.D(p["target"]) == N.D("102.00") and p.get("target_basis") == "last_paid",
        f"with only an ex-works benchmark of 80.00 the target is {p['target']} (basis {p.get('target_basis')}); expected 102.00, last paid (80.00 + 2% = 81.60 must not set it)",
    )
    page_text = N.deep_text(sc.page())
    check(
        N.EX_WORKS_REASON in page_text,
        f"the page does not show the ex-works benchmark with the reason '{N.EX_WORKS_REASON}'",
    )
    check(
        "80.00" in page_text or "80" in page_text,
        "the ex-works benchmark's price is not on the page",
    )
    bench("90.00", "delivered", False, "2026-11-03")
    p = plan()
    check(
        N.D(p["target"]) == N.D("102.00"),
        f"an unverified delivered benchmark of 90.00 moved the target to {p['target']}",
    )
    bench("97.00", "delivered", True, "2026-11-04")
    p = plan()
    check(
        N.D(p["target"]) == N.target_of(N.D("97.00")) == N.D("98.94") and p.get("target_basis") == "market",
        f"with a verified delivered benchmark of 97.00 the target is {p['target']} (basis {p.get('target_basis')}); expected 98.94, market",
    )
    check(
        N.D(p["walk_away"]) == N.D("105.00"),
        f"the walk-away moved to {p['walk_away']}; it is last paid + 5% = 105.00 whatever the target",
    )
    check(
        N.EX_WORKS_REASON in N.deep_text(sc.page()),
        "once a delivered benchmark counts the ex-works one is no longer shown as not counting",
    )
    out.metrics["target by step"] = "102.00, 102.00, 98.94"
    out.metrics["checks"] = check.done
