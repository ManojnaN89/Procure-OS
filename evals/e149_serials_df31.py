"""E149: a rejected serial no longer blocks its replacement (block 9 R7, task 4.2 / DF-31), on Brightwave.

The IT services company buys 2 laptops (LP-01, serialised) at 62,000.00 with 18%. The store receives both on 7 Dec and
rejects BWL-0002 at the gate ("cracked screen"); the repaired unit comes back on 10 Dec with the same serial. On the old
primary key `(item_code, serial)` that replacement was impossible for ever; block 9 keeps a status per serial instead.

Mutations this eval must catch: a rejected unit's serial still blocking the replacement; a rejected serial written as
`received`, so the same laptop could enter stock twice.
"""

from datetime import date

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E149"
TITLE = "Serials of rejected units are freed for the replacement (DF-31)"
REQUIREMENT = (
    "Block 9 (3.4, DF-31): a serial is unique per item only among received rows; a gate or inspection rejection names the "
    "serials it rejects, and a replacement unit with one of those serials is received as a new row"
)
BW = lib.ROOT / "data" / "datasets" / "brightwave-v1"


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/receipts/{no}/inspect",
    ):
        return out
    out.notes.append("mutation it must catch: a rejected serial still blocks its replacement")
    out.notes.append("mutation it must catch: the rejected unit's serial kept as `received`")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 12, 7))
    world = lib.build_world("e149", dataset=BW)
    db = world.db
    if not b.columns_present(out, db, "serial_number", "status"):
        return out
    client = TestClient(app)
    item = next(i for i in b.master("item", BW) if i["serialised"] == "true")
    sup = next(c["supplier_code"] for c in b.master("supplier_category", BW) if c["category_code"] == item["category_code"])
    rate = D(item["gst_rate_before"] or 18)
    price = D(item["standard_price"] or "62000.00")
    po = b.plant_order(
        world,
        supplier_code=sup,
        lines=[{"item": item["code"], "qty": 2, "price": str(price), "rate": rate}],
        dataset=BW,
    )

    class Raised:
        """What a route that raised instead of refusing looks like to the eval."""

        status_code = 500

        def __init__(self, exc: Exception) -> None:
            self.text = f"raised {exc!r}"

    def send(lines: list[dict], **extra) -> Any:
        try:
            return b.receive(client, world, po, lines, **extra)
        except Exception as exc:  # noqa: BLE001 - the route's unhandled error is the finding
            out.find("high", f"a receipt refusal escaped as an unhandled error: {exc!r} (409 or 422 is due)")
            return Raised(exc)

    first = send([{"line": 1, "qty": 2, "serials": ["BWL-0001", "BWL-0002"], "rejected": 1,
                   "rejected_serials": ["BWL-0002"], "reason": "cracked screen"}])
    if first.status_code != 200:  # the platform may take the serials as one comma-separated field
        first = send([{"line": 1, "qty": 2, "serials": "BWL-0001, BWL-0002", "rejected": 1,
                       "rejected_serials": ["BWL-0002"], "reason": "cracked screen"}])
    if first.status_code != 200:
        out.find("high", f"a receipt of 2 serialised laptops with one rejected at the gate was refused: {first.status_code} {first.text[:200]}")
        return out
    db.expire_all()
    got = {
        r[0]: r[1]
        for r in b.all_rows(world, "select serial, status from serial_number where item_code = :i", i=item["code"])
    }
    out.metrics["serials after the gate"] = got
    if got.get("BWL-0001") != "received":
        out.find("high", f"BWL-0001 is {got.get('BWL-0001')}, not received")
    # the gate return is dispatched with the delivery, so the unit is rejected and then returned the same day
    if got.get("BWL-0002") not in ("rejected", "returned"):
        out.find("high", f"the rejected unit's serial is {got.get('BWL-0002')}, neither rejected nor returned")
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != D(1):
        out.find("high", "the line did not count exactly the one unit not rejected")

    # a rejection of a serialised unit must name the serial
    unnamed = send([{"line": 1, "qty": 1, "serials": ["BWL-0003"], "rejected": 1, "reason": "no serial named"}])
    if unnamed.status_code != 422:
        out.find("high", f"rejecting a serialised unit without naming its serial answered {unnamed.status_code} (422 is due)")

    b.at(date(2026, 12, 10))
    replacement = send([{"line": 1, "qty": 1, "serials": ["BWL-0002"]}])
    if replacement.status_code != 200:
        replacement = send([{"line": 1, "qty": 1, "serials": "BWL-0002"}])
    if replacement.status_code != 200:
        out.find("high", f"the repaired unit BWL-0002 was refused: {replacement.status_code} {replacement.text[:200]}")
        return out
    db.expire_all()
    rows = b.all_rows(
        world, "select status, count(*) from serial_number where item_code = :i and serial = 'BWL-0002' group by 1",
        i=item["code"],
    )
    states = {r[0]: int(r[1]) for r in rows}
    out.metrics["BWL-0002 rows by status"] = states
    gone = states.get("rejected", 0) + states.get("returned", 0)
    if states.get("received") != 1 or gone != 1:
        out.find("high", f"BWL-0002's rows are {states}; one gone (rejected or returned) and one received is due")
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != D(2):
        out.find("high", "after the replacement the line has not counted 2")

    # the serial check needs a line that is still open, so the second laptop arrives on its own order
    po2 = b.plant_order(
        world,
        supplier_code=sup,
        lines=[{"item": item["code"], "qty": 1, "price": str(price), "rate": rate}],
        dataset=BW,
    )
    twice = b.receive(client, world, po2, [{"line": 1, "qty": 1, "serials": ["BWL-0001"]}])
    if twice.status_code != 409:
        out.find("high", f"a laptop already received was received again: {twice.status_code} {twice.text[:160]}")
    elif "already received" not in twice.text:
        out.find("medium", f"the duplicate serial refusal does not say so: {twice.text[:160]}")
    return out
