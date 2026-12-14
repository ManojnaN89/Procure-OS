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

# --- routes and fields (all in evals/negot.py): EX_WORKS_REASON; the benchmark API is GET/POST /api/benchmarks (rows carry `counts` and `why`) ---

ID = "E364"
TITLE = "An ex-works benchmark does not set the target; it is shown with the reason"
REQUIREMENT = "Negotiation spec s1: only benchmarks on the delivered basis count; an ex-works benchmark is shown as not counting, with the reason"
PREFIX = "e364"


def run(ctx: Any) -> Outcome:
    return N.run_eval(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: Any, box: Any) -> None:
    sc = N.make_rfq(
        co, [(N.BEARING, 100, "100.00")], [N.SHREE, N.PUNE, N.DECCAN], box=box
    )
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
            raise N.Setup(
                f"entering the {basis} benchmark answered {r.status_code} {r.text[:200]}"
            )
        bid = int(js(r)["id"])
        if verify:
            v = co.call(
                co.who("Manager"),
                "POST",
                f"/api/benchmarks/{bid}/verify",
                {"note": "E364"},
            )
            if v.status_code != 200:
                raise N.Setup(
                    f"verifying benchmark {bid} answered {v.status_code} {v.text[:200]}"
                )
        co.work()
        return bid

    def plan() -> dict[str, Any]:
        return sc.item(N.BEARING)["plan"]  # type: ignore[no-any-return]

    def shown() -> list[dict[str, Any]]:
        """This eval's benchmarks as the benchmark screen lists them: whether each counts, and why not."""
        got = co.call(
            co.who("Buyer"), "GET", "/api/benchmarks", params={"item": N.BEARING}
        )
        return [
            b
            for b in js(got).get("benchmarks", [])
            if str(b.get("source_name", "")).startswith("E364")
        ]

    bench("80.00", "ex_works", True, "2026-11-02")
    p = plan()
    check(
        N.D(p["target"]) == N.D("102.00") and p.get("target_basis") == "last_paid",
        f"with only an ex-works benchmark of 80.00 the target is {p['target']} (basis {p.get('target_basis')}); expected 102.00, last paid (80.00 + 2% = 81.60 must not set it)",
    )
    ex = [b for b in shown() if b.get("basis") == "ex_works"]
    check(
        len(ex) == 1
        and ex[0].get("counts") is False
        and ex[0].get("why") == N.EX_WORKS_REASON,
        f"the ex-works benchmark should be listed as not counting with the reason '{N.EX_WORKS_REASON}': {[(b.get('counts'), b.get('why')) for b in ex]}",
    )
    check(
        bool(ex) and N.D(ex[0]["price"]) == N.D("80.00"),
        "the ex-works benchmark's price (80.00) is not shown",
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
        N.D(p["target"]) == N.target_of(N.D("97.00")) == N.D("98.94")
        and p.get("target_basis") == "market",
        f"with a verified delivered benchmark of 97.00 the target is {p['target']} (basis {p.get('target_basis')}); expected 98.94, market",
    )
    check(
        N.D(p["walk_away"]) == N.D("105.00"),
        f"the walk-away moved to {p['walk_away']}; it is last paid + 5% = 105.00 whatever the target",
    )
    rows = shown()
    ex = [b for b in rows if b.get("basis") == "ex_works"]
    delivered = {str(N.D(b["price"]).quantize(N.D("0.01"))): b for b in rows if b.get("basis") == "delivered"}
    check(
        len(ex) == 1
        and ex[0].get("counts") is False
        and ex[0].get("why") == N.EX_WORKS_REASON,
        "once a delivered benchmark counts the ex-works one is still shown as not counting, with its reason",
    )
    check(
        delivered.get("97.00", {}).get("counts") is True
        and delivered.get("90.00", {}).get("counts") is False,
        f"the verified delivered benchmark (97.00) should count and the unverified one (90.00) not: { {k: v.get('counts') for k, v in delivered.items()} }",
    )
    out.metrics["target by step"] = "102.00, 102.00, 98.94"
    out.metrics["checks"] = check.done
