"""E241: a batch receipt names the batch, its manufacturing date and its expiry date, and that batch is the stock.

Independence: written from the WP15 scope (owner question 16 and `phase1-onboarding-to-pr-review.md` §10 WP15.1) and the
block 9 receipt rules, never from the implementation. The oracle is this eval's own arithmetic: the batches it typed are
the batches it expects, the shelf is their sum, the order of the list is the earliest expiry first, and an item that is
not kept by batch may carry no batch at all.

Scenarios (a company made from the dataset's masters and stock, one order planted and sent):
- An item flagged `batch_controlled` refuses a receipt without its batch number or its expiry date, and one with an
  expiry before its manufacturing date; nothing is written.
- Two receipts of the same item with different expiries make two batches with their own dates and quantities; what is left
  of each is the sum of its own movements; the batches of a place are listed earliest expiry first.
- An item that is not kept by batch refuses a batch number on a receipt (the flag is per item, not per company).
- The stock of the place is the sum of the batches; the receipt is audited with the batches it made.
Mutations caught: the batch and its dates not kept on the receipt line; a batch item accepted without a batch; the batches
listed in the order they were received rather than by expiry.
"""

from typing import Any

import batchlib
import block1 as b
import env
import lib
from lib import Outcome

ID = "E241"
TITLE = "A batch receipt keeps the batch, its manufacturing and expiry dates; the batches are the stock"
REQUIREMENT = (
    "WP15.1: stock held by batch with manufacturing and expiry dates, on a generic per-item flag; the receipt captures "
    "the batch and its dates; what is left of a batch is the sum of its own movements; an item not flagged may not "
    "carry a batch"
)
PREFIX = "e241"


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

    po, line = shop.plant_order(item, "30", "100", "2026-12-05", no="PO-E241")

    # ---- the batch is part of the receipt, and nothing is written without it
    before = shop.one("select count(*) from goods_receipt")
    for body, why in (
        ({"line_no": line, "qty_received": "10"}, "no batch number"),
        ({"line_no": line, "qty_received": "10", "batch_no": "B-1"}, "no expiry date"),
        ({"line_no": line, "qty_received": "10", "batch_no": "B-1", "mfg_date": "2027-02-01",
          "expiry_date": "2027-01-01"}, "an expiry before the manufacturing date"),  # fmt: skip
    ):
        r = shop.call("Store", "POST", f"/api/purchase-orders/{po}/receive", {"lines": [body]})
        check(r.status_code in (409, 422), f"a receipt with {why} answered {r.status_code}: {r.text[:160]}")
    check(shop.one("select count(*) from goods_receipt") == before, "a refused receipt wrote a goods receipt")
    check(shop.one("select count(*) from stock_lot") == 0, "a refused receipt wrote a batch")

    # ---- two batches of one item, each with its own dates and quantity
    first = shop.receive(po, line, "10", batch="B-1", mfg="2026-02-01", expiry="2027-01-31")
    check(first.status_code == 200, f"the first receipt answered {first.status_code}: {first.text[:200]}")
    second = shop.receive(po, line, "10", batch="B-2", mfg="2026-03-01", expiry="2026-12-31")
    check(second.status_code == 200, f"the second receipt answered {second.status_code}: {second.text[:200]}")

    r = shop.lots(item)
    want = {
        "B-1": ("2026-02-01", "2027-01-31", "10"),
        "B-2": ("2026-03-01", "2026-12-31", "10"),
    }
    got = {
        batch: (
            str(row["mfg_date"])[:10],
            str(row["expiry_date"])[:10],
            b.fq(b.D(row["on_hand"])),
        )
        for batch, row in r.items()
    }
    check(got == want, f"the batches are {got}, expected each with its own dates and 10 (this eval's own figures)")
    listed = [str(row["batch_no"]) for row in
              shop.call("Store", "GET", f"/api/inventory/batches?item_code={item}").json()["batches"]]  # fmt: skip
    check(listed == ["B-2", "B-1"], f"the batches are listed {listed}, expected the earliest expiry first")
    on_hand = b.D(shop.one("select on_hand from stock_level where item_code = :i and location_code = :l",
                           i=item, l=loc))  # fmt: skip
    check(on_hand == b.D(20), f"the shelf says {on_hand}, expected the 20 the two batches hold")
    per_lot = shop.q("select lot_id, sum(qty) from stock_movement where item_code = :i and source = 'platform' "
                     "group by lot_id", i=item)  # fmt: skip
    check(len(per_lot) == 2 and all(b.D(q) == b.D(10) for _, q in per_lot),
          f"the movements of the two receipts carry {per_lot}, expected one batch of 10 each")  # fmt: skip
    receipt_line = shop.q("select batch_no, mfg_date, expiry_date, lot_id from gr_line where po_no = :p", p=po)
    check(len(receipt_line) == 2 and all(r[0] and r[1] and r[2] and r[3] for r in receipt_line),
          f"the receipt lines keep {receipt_line}, expected a batch, both dates and its lot on every line")  # fmt: skip
    after = shop.one("select after::text from audit_event where action = 'grn.post' order by id limit 1")
    check("B-1" in str(after), "the grn.post audit row does not name the batches it made", "medium")

    # ---- the flag is per item: an item not kept by batch may not carry one
    plain = b.D(shop.one("select count(*) from item where batch_controlled"))
    check(plain == b.D(1), f"{b.fq(plain)} items are kept by batch, expected the one this eval flagged")
    other = shop.one("select code from item where not batch_controlled and stocked order by code limit 1")
    po2, line2 = shop.plant_order(str(other), "5", "10", "2026-12-05", no="PO-E241B")
    r = shop.receive(po2, line2, "5", batch="X-1", expiry="2027-01-31")
    check(r.status_code in (409, 422), f"a batch on an item not kept by batch answered {r.status_code}, expected a "
          f"refusal: {r.text[:160]}")  # fmt: skip
    plain_receipt = shop.receive(po2, line2, "5")
    check(plain_receipt.status_code == 200, f"the plain receipt answered {plain_receipt.status_code}: "
          f"{plain_receipt.text[:200]}")  # fmt: skip
    check(shop.one("select count(*) from stock_lot where item_code = :i", i=str(other)) == 0,
          "a receipt of an item not kept by batch made a batch")  # fmt: skip

    out.metrics.update({"batches": len(want), "checks": check.done, "failed": len(check.failed)})
    out.notes += [
        "The order is planted (a sent order and the request line it came from), as the earlier evals plant the dataset's "
        "own orders: walking request to order would buy nothing E06 and E33 do not already prove.",
        "Spec gap: whether an item kept by batch must also be inspected is not said; this eval keeps RM-* free of "
        "inspection so the receipt puts its units into usable stock at once.",
    ]
    return out
