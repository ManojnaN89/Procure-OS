"""E156: a bill that may be the same as an earlier one is asked about, inside seven days (block 10 D4, FR33, OP-9).

After Sahyadri's bill of 17,700.00 dated 23 Nov, another of the same supplier, category and total dated 30 Nov is exactly
seven days later and must be refused with the earlier bill named; 1 Dec is eight days later and is not asked. A reason
enters it and records what it may be a copy of. An invoice with an order is never asked: its quantity is bounded by what
was received.

Mutations this eval must catch: the window exclusive at seven days; an invoice with an order asked the same question.
"""

from datetime import date, timedelta

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E156"
TITLE = "A possible duplicate bill is asked about within the window, and only bills are asked"
REQUIREMENT = (
    "Block 10 (10.6.5, FR33, OP-9): same supplier, category and total within non_po_duplicate_window_days (both ends "
    "included) and another key is a question with a reason, recorded and audited; invoices with an order are never asked"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    window = int(b.setting("non_po_duplicate_window_days", "7"))
    first_on = date(2026, 11, 23)
    inside, outside = first_on + timedelta(days=window), first_on + timedelta(days=window + 1)
    out.metrics["window / the two dates"] = f"{window} days / {inside} and {outside}"
    if window != 7:
        out.find("medium", f"the dataset's window is {window} days; the spec's default is 7")
    if not b.interface(out, "POST /api/invoices", "GET /api/invoices/{no}"):
        return out
    out.notes.append("mutation it must catch: the window exclusive at its last day")
    out.notes.append("mutation it must catch: an invoice with an order asked the same question")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e156")
    db = world.db
    if not b.columns_present(out, db, "invoice", "suspect_of", "not_duplicate_reason"):
        return out
    if not b.block10_data(out, world):
        return out
    client = TestClient(app)
    copy = b.upload(client, world, "bill.pdf")

    def bill(number: str, on: date, *, reason: str | None = None, total: str = "15000.00") -> Any:
        b.at(on)  # an invoice cannot be dated after the business day
        body: dict = {
            "kind": "non_po", "supplier_code": "SUP-010", "number": number, "date": str(on),
            "irn": b.irn_for("SUP-010", number, on),
            "category_code": "UTL", "cost_centre_code": "CC-ADM", "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "internet", "qty": "1", "unit_price": total, "gst_rate": "18"}],
        }
        if reason:
            body["not_duplicate_reason"] = reason
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    def number_of(resp: Any) -> str | None:
        no = (resp.json() if resp.status_code in (200, 201) else {}).get("invoice")
        return no.get("no") if isinstance(no, dict) else no

    original = bill("SNL/2627/0458", first_on)
    if original.status_code not in (200, 201):
        out.find("high", f"the first bill was refused: {original.status_code} {original.text[:200]}")
        return out
    first_no = number_of(original)
    later = bill("SNL/2627/0462", outside)
    if later.status_code not in (200, 201):
        out.find("high", f"a bill {window + 1} days later was still asked about: {later.status_code} {later.text[:160]}")

    with_reason = bill("SNL/2627/0463", inside, reason="a second connection, a different service")
    if with_reason.status_code not in (200, 201):
        out.find("high", f"a disputed bill with a reason was refused: {with_reason.status_code} {with_reason.text[:160]}")
    else:
        db.expire_all()
        suspect, reason = b.all_rows(
            world, "select suspect_of, not_duplicate_reason from invoice where no = :n", n=number_of(with_reason)
        )[0]
        if suspect != first_no:
            out.find(
                "high",
                f"the bill with a reason names {suspect}; the spec expects the earlier bill {first_no} (23 Nov), "
                "not the later 1 Dec one",
            )
        if not reason:
            out.find("high", "the reason the AP gave was not kept")
        if b.audit_rows(world, "invoice.not_duplicate") < 1:
            out.find("high", "entering a disputed bill wrote no audit row")

    asked = bill("SNL/2627/0461", inside)
    if asked.status_code != 409:
        out.find("high", f"a same-total bill {window} days later was taken: {asked.status_code} {asked.text[:160]}")
    else:
        earlier = ("SNL/2627/0458", "SNL/2627/0462", "SNL/2627/0463")
        if first_no and first_no not in asked.text and not any(n in asked.text for n in earlier):
            out.find("high", f"the question does not name an earlier bill: {asked.text[:200]}")
        if "17,700" not in asked.text:
            out.find("medium", f"the question does not show the earlier total: {asked.text[:200]}")
        if not any(d in asked.text for d in ("23 Nov 2026", "2026-11-23", "1 Dec 2026", "27 Nov 2026")):
            out.find("medium", f"the question does not show the earlier bill's date: {asked.text[:200]}")

    # an invoice with an order is bounded by the goods, so it is never asked
    po = b.plant_order(
        world, supplier_code="SUP-001", lines=[{"item": "RM-05", "qty": 10, "price": "180.00", "rate": 5}]
    )
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    b.at(first_on)
    po_invoice = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2627/0901", on=str(first_on),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "180.00", "gst_rate": 5}],
    )
    b.at(inside)
    po_again = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2627/0902", on=str(inside),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "180.00", "gst_rate": 5}],
    )
    if po_invoice.status_code in (200, 201) and po_again.status_code == 409 and "same bill" in po_again.text:
        out.find("high", "an invoice with an order was asked the possible-duplicate question")
    return out
