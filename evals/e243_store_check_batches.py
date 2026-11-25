"""E243: the store check leaves out the batches that cannot serve its need, with the reason on the line, and sets aside
only what lasts.

Independence: written from the WP15 scope (§10 WP15.3) and the store-check rules (D-4, block 1), never from the
implementation. The oracle is this eval's own reading of the three batches it received: what a need on 5 December 2026 may
take (the batches whose expiry is on or after that day, today's date included), what it may not (a batch already expired,
a batch that expires before the need), and the cover that follows from them. The cover arithmetic itself is unchanged:
uncovered = need - what was set aside.

Scenario (one order planted and received in three batches, one production order needing 50 by 5 December):
- Nothing is set aside before the storekeeper confirms.
- The check's line shows 60 usable, 30 set aside, 20 short, 30 left out with the reason (10 expired, 20 too short a
  shelf life); the isolated stock is never bought and never set aside.
- Confirming sets aside exactly the 30 that last, and the draft request buys exactly the 20 that is short.
- A second check sets aside and buys nothing more.
Mutations caught: the cover counting a batch that expires before the need; the line short without saying why; the
excluded stock bought again by a second check.
"""

from typing import Any

import batchlib
import block1 as b
import env
import lib
from lib import Outcome

ID = "E243"
TITLE = "The store check leaves out expired and short-shelf-life batches, says why, and sets aside only what lasts"
REQUIREMENT = (
    "WP15.3: the store check excludes expired, short-shelf-life and under-inspection stock with the reason shown per line, "
    "the cover arithmetic unchanged; only the batches that last to the need date are set aside"
)
PREFIX = "e243"

BATCHES = [("B-SOON", "20", "2026-11-15"), ("B-LONG", "30", "2027-06-30"), ("B-OLD", "10", "2026-11-01")]
NEED_BY = "2026-12-05"
NEED = 50


def good(batches: list[tuple[str, str, str]], need_by: str) -> tuple[int, int, int]:
    """(what a need on `need_by` may take, what expired, what is too short lived) — this eval's own arithmetic."""
    usable = expired = short = 0
    for _, qty, expiry in batches:
        usable += int(qty)
        if expiry < lib.TODAY.isoformat():
            expired += int(qty)
        elif expiry < need_by:
            short += int(qty)
    return usable, expired, short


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
    po, line = shop.plant_order(item, "60", "100", NEED_BY, no="PO-E243")
    for name, qty, expiry in BATCHES:
        r = shop.receive(po, line, qty, batch=name, expiry=expiry)
        check(r.status_code == 200, f"the receipt of {name} answered {r.status_code}: {r.text[:200]}")

    usable, expired, short = good(BATCHES, NEED_BY)
    lasts = usable - expired - short
    shop.orders({"MO-1": (NEED_BY, [(item, str(NEED))])})
    checks = shop.store_check()
    check(len(checks) == 1, f"{len(checks)} store checks are waiting, expected one")
    if not checks:
        return out
    head = checks[0]
    row = next((ln for ln in head["lines"] if ln["item_code"] == item), None)
    check(row is not None, f"the check has no line for {item}: {head['lines']}")
    if row is None:
        return out

    check(b.D(row["usable"]) == b.D(usable), f"the line shows {row['usable']} usable, expected {usable}")
    check(b.D(row["from_stock"]) == b.D(lasts), f"the line sets aside {row['from_stock']}, expected {lasts}")
    check(b.D(row["uncovered"]) == b.D(NEED - lasts), f"the line is short {row['uncovered']}, expected {NEED - lasts}")
    check(b.D(row["excluded_qty"]) == b.D(expired + short),
          f"the line leaves out {row['excluded_qty']}, expected {expired + short}")  # fmt: skip
    reason = str(row.get("excluded_reason") or "")
    check("expired" in reason and "shelf life" in reason,
          f"the line's reason is {reason!r}, expected the expired and the too-short-shelf-life quantities named")
    check(b.D(shop.one("select sum(reserved_qty) from material_request_line")) == 0,
          "the check set stock aside before a person confirmed it")  # fmt: skip

    done = shop.confirm(str(head["no"]))
    check(done.status_code == 200, f"confirming answered {done.status_code}: {done.text[:200]}")
    made = list(b.js(done).get("requests") or [])
    reserved = b.D(shop.one("select sum(reserved_qty) from material_request_line"))
    check(reserved == b.D(lasts), f"{reserved} is set aside, expected {lasts} (only the batches that last)")
    bought = b.D(shop.one("select coalesce(sum(qty), 0) from request_line where request_no = any(:n)", n=made)) if (
        made) else b.D(0)  # fmt: skip
    check(bought == b.D(NEED - lasts),
          f"the request {made} buys {bought}, expected the {NEED - lasts} that is short")  # fmt: skip

    # ---- a second check buys and sets aside nothing more
    shop.store_check()
    pending = [c for c in shop.store_check() if c["lines"]]
    if pending:
        again = shop.confirm(str(pending[0]["no"]))
        check(again.status_code in (200, 409), f"the second confirmation answered {again.status_code}")
    check(b.D(shop.one("select sum(reserved_qty) from material_request_line")) == b.D(lasts),
          "a second check changed what is set aside")  # fmt: skip
    check(b.D(shop.one("select coalesce(sum(qty), 0) from request_line where request_no = any(:n)", n=made))
          == b.D(NEED - lasts), "a second check bought the excluded stock again")  # fmt: skip

    out.metrics.update({"usable": usable, "set_aside": lasts, "short": NEED - lasts,
                        "excluded": expired + short, "checks": check.done, "failed": len(check.failed)})  # fmt: skip
    out.notes += [
        "The three batches are the eval's own: one a week before the evals' day (expired), one ten days after it and "
        "before the need, one half a year after the need.",
        "Spec gap: the spec says the reason is shown per line; it does not fix its words, so this eval requires the two "
        "quantities to be named, not a sentence.",
    ]
    return out
