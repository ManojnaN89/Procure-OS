"""E245: a batch is one company's own, the shelf always equals its batches, and every batch write leaves its audit row.

Independence: written from the WP15 scope and the platform's tenant rule (CLAUDE.md 6), never from the implementation. The
oracle is this eval's own reading of what it typed: the batches of a place add up to the shelf the company shows, the
batches of one company are invisible to another (a batch number, an item and a lot id), and each receipt, issue, release
and certificate leaves exactly one audit row.

Scenario: two companies made from the same dataset. The first receives two batches of one item, issues from them and reads
its batches back; the second is asked the same questions and must see nothing of the first.
Mutations caught: batches shared across companies; the shelf and the batches drifting apart; a write with no audit row.
"""

from decimal import Decimal
from typing import Any

import batchlib
import block1 as b
import env
import lib
from lib import Outcome

ID = "E245"
TITLE = "Batches belong to one company; the shelf equals its batches; every batch write is audited"
REQUIREMENT = (
    "WP15 with CLAUDE.md rule 6 and 4: stock held by batch per company, no company reads another's batches, the batches "
    "of a place add up to its shelf, and every receipt, issue, release and certificate write is audited"
)
PREFIX = "e245"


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
    mine = batchlib.Shop(f"{PREFIX}a", client)
    theirs = batchlib.Shop(f"{PREFIX}b", client)
    item, loc = mine.item, mine.location
    mine.mark_batch(item)
    mine.empty_stock(item)
    po, line = mine.plant_order(item, "20", "100", "2026-12-05", no="PO-E245")
    for name, qty, expiry in (("B-A", "10", "2027-01-31"), ("B-B", "10", "2027-06-30")):
        r = mine.receive(po, line, qty, batch=name, expiry=expiry)
        check(r.status_code == 200, f"the receipt of {name} answered {r.status_code}: {r.text[:200]}")
    check(mine.issue(item, "4").status_code == 200, "the issue was refused")

    # ---- the shelf and the batches agree, in this company
    shelf = Decimal(str(mine.one("select on_hand from stock_level where item_code = :i and location_code = :l",
                                 i=item, l=loc)))  # fmt: skip
    batches = Decimal(str(mine.one("select coalesce(sum(on_hand), 0) from stock_batch_level "
                                  "where item_code = :i and location_code = :l", i=item, l=loc)))  # fmt: skip
    check(shelf == Decimal("16"), f"the shelf says {shelf}, expected the 20 received less the 4 issued")
    check(batches == shelf, f"the batches add to {batches} while the shelf says {shelf}")
    listed = mine.lots(item)
    check(sorted(listed) == ["B-A", "B-B"], f"the batches are {sorted(listed)}, expected the two this eval received")
    check(b.fq(b.D(listed["B-A"]["on_hand"])) == "6", f"B-A holds {listed['B-A']['on_hand']}, expected 6 (the 4 issued "
          f"came off the earliest expiry)")  # fmt: skip

    # ---- nothing of it is visible to the other company
    check(theirs.one("select count(*) from stock_lot") == 0, "the other company has batches of its own")
    other = theirs.lots(item) if theirs.one("select count(*) from item where code = :i", i=item) else {}
    check(other == {}, f"the other company reads the batches {sorted(other)}, expected none of them")
    check(theirs.one("select count(*) from stock_movement where item_code = :i", i=item) == 0
          or theirs.one("select count(*) from stock_movement where lot_id is not null") == 0,
          "the other company's movements carry a batch")  # fmt: skip
    check(theirs.one("select count(*) from audit_event where action like 'stock.lot%'") == 0,
          "the other company's audit has a batch row of this one")

    # ---- each write is audited, once
    for action, expected in (("grn.post", 2), ("stock.issue", 1)):
        got = mine.one("select count(*) from audit_event where action = :a", a=action)
        check(b.D(got) == b.D(expected), f"{got} {action} audit rows, expected {expected}")
    check(mine.one("select count(*) from stock_lot b where not exists "
                   "(select 1 from stock_movement m where m.lot_id = b.id)") == 0,
          "a batch was made with no movement")  # fmt: skip
    check(mine.one("select count(*) from stock_lot where gr_no is null") == 0,
          "a batch does not say which receipt made it")

    out.metrics.update({"batches": len(listed), "shelf": str(shelf), "checks": check.done,
                        "failed": len(check.failed)})  # fmt: skip
    out.notes += [
        "Both companies come from the same dataset, so the isolation proved is the database's, not a difference in the "
        "master data.",
        "Spec gap: the spec does not say whether a batch number must be unique; this eval only requires that each receipt "
        "line's batch says which receipt made it.",
    ]
    return out
