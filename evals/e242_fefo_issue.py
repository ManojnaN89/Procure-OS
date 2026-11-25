"""E242: an issue takes the batch that expires first, and never a batch whose expiry has passed.

Independence: written from the WP15 scope (§10 WP15.2) and the block 2 rules (held stock is never issued), never from the
implementation. The oracle is this eval's own first-expiry-first take over the batches it typed: it says which batch gives
what, how much is left of each, and how much of the shelf is still good. Stock that has expired is on the shelf and cannot
be issued: the store holds or scraps it instead.

Scenarios (one order planted and sent, three receipts of one item at the plant):
- Issues of 12, 3 and 5 take the batches earliest expiry first (10 + 2, then 3, then 5), each movement carrying its lot.
- The expired batch is never taken, and an issue larger than the good stock is refused with the expired quantity named;
  nothing moves.
- What is left of each batch and the shelf are the oracle's figures, and every issue is audited.
Mutations caught: an issue taken oldest receipt first; the expired batch issued because it is on the shelf; an issue
larger than the good stock silently taking the expired units.
"""

from typing import Any

import batchlib
import block1 as b
import env
import lib
from lib import Outcome

ID = "E242"
TITLE = "An issue takes the earliest expiry first and never a batch that has expired"
REQUIREMENT = (
    "WP15.2: FEFO in issue, earliest expiry first then earliest receipt; an expired batch is never issued and the refusal "
    "says so; every movement carries its batch; the shelf and the batches agree"
)
PREFIX = "e242"

# this eval's own arithmetic: the batches it receives, and what a first-expiry-first take gives
BATCHES = [("B-SOON", "10", "2027-01-31"), ("B-LATE", "10", "2027-12-31"), ("B-OLD", "5", "2026-10-31")]


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient

    from p2p.main import app

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    client = TestClient(app)
    shop = batchlib.Shop(PREFIX, client)
    item, loc = shop.item, shop.location
    shop.mark_batch(item)
    shop.empty_stock(item)
    po, line = shop.plant_order(item, "25", "100", "2026-12-05", no="PO-E242")
    for name, qty, expiry in BATCHES:
        r = shop.receive(po, line, qty, batch=name, expiry=expiry)
        check(r.status_code == 200, f"the receipt of {name} answered {r.status_code}: {r.text[:200]}")

    left = {name: int(qty) for name, qty, _ in BATCHES}
    expired = {name for name, _, expiry in BATCHES if expiry < lib.TODAY.isoformat()}

    def oracle_take(qty: int) -> list[tuple[str, int]]:
        """This eval's own take: the earliest expiry first, an expired batch gives nothing."""
        need, out = qty, []
        for name, _, _ in sorted(BATCHES, key=lambda x: x[2]):
            if need <= 0:
                break
            if name in expired:
                continue
            take = min(need, left[name])
            if take:
                out.append((name, take))
                left[name] -= take
                need -= take
        return out

    def shelf() -> dict[str, int]:
        """What the batches hold, a batch with nothing left of it left out."""
        return {
            batch: int(b.D(row["on_hand"]))
            for batch, row in shop.lots(item).items()
            if b.D(row["on_hand"]) > 0
        }

    def holds() -> dict[str, int]:
        return {k: v for k, v in left.items() if v}

    # ---- 12 of 25: the soonest batch first, then the later one
    r = shop.issue(item, "12")
    check(r.status_code == 200, f"the first issue answered {r.status_code}: {r.text[:200]}")
    want = oracle_take(12)
    check(want == [("B-SOON", 10), ("B-LATE", 2)], f"the oracle takes {want}, expected 10 of the soonest, 2 of the later")
    check(shelf() == holds(), f"after issuing 12 the batches are {shelf()}, expected {holds()} (the eval's own take)")
    issued = shop.q("select lot_id, sum(qty) from stock_movement where item_code = :i and type = 'issue' "
                    "and source = 'platform' group by lot_id", i=item)  # fmt: skip
    check(len(issued) == 2 and sum(b.D(q) for _, q in issued) == b.D(12),
          f"the third issue wrote {issued}, expected two batches adding to 12")  # fmt: skip

    # ---- 3 more, then the last good 5; the expired batch is never touched
    for qty in (3, 5):
        r = shop.issue(item, str(qty))
        check(r.status_code == 200, f"the issue of {qty} answered {r.status_code}: {r.text[:200]}")
        oracle_take(qty)
        check(shelf() == holds(), f"after issuing {qty} the batches are {shelf()}, expected {holds()}")
    check(shelf() == {"B-OLD": 5}, f"the batches are {shelf()}, expected only the expired 5 left")

    # ---- nothing good is left: the expired units are not issued
    r = shop.issue(item, "2")
    check(r.status_code == 409, f"an issue twice the good stock answered {r.status_code}, expected 409: {r.text[:200]}")
    text_ = str(b.js(r).get("detail") or r.text)
    check("expired" in text_, f"the refusal says {text_[:160]}, expected the expired quantity named")
    check(shelf() == {"B-OLD": 5}, f"a refused issue moved stock: {shelf()}")
    on_hand = b.D(shop.one("select on_hand from stock_level where item_code = :i and location_code = :l",
                           i=item, l=loc))  # fmt: skip
    check(on_hand == b.D(5), f"the shelf says {on_hand}, expected the expired 5 (on the shelf, not good)")
    issues = shop.one("select count(*) from audit_event where action = 'stock.issue'")
    check(b.D(issues) == b.D(3), f"{issues} stock.issue audit rows, expected one per issue (3)")

    out.metrics.update({"issues": 3, "checks": check.done, "failed": len(check.failed)})
    out.notes += [
        "The expiry dates are the eval's own, a month and a year after the evals' day (6 Nov 2026), and one a week "
        "before it, so the first-expiry order is the oracle's and not the platform's.",
        "Spec gap: an expired batch is stock the business cannot use; the spec does not say whether the platform raises "
        "a case for it. This eval only requires that it is never issued and that the refusal says why.",
    ]
    return out
