"""What the Finance invoice record reads: the flags with the match's own figures, the amount against the order, who a
held invoice waits for, and the clean timeline."""

from typing import Any

from fastapi.testclient import TestClient
from test_invoices import _goods, _headers, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.main import app
from p2p.platform import users

client = TestClient(app)


def test_a_price_hold_flags_the_percent_over_and_the_tolerance_and_waits_for_the_supplier(
    ledger: Any, outbox: Outbox
) -> None:  # noqa: F811
    # Given an invoice at 1060 against an order price of 1000 for 10 units (6% over; the tolerance is 2%)
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP Clerk", "AP")
    po_no, _ = _goods(ledger, qty="10", price="1000")
    held = _invoice(ledger, po_no, "10", "1060", number="INV-PRICE")
    headers = _headers(slug, ap, "AP")

    # When Finance opens the record and the register
    record = client.get(f"/api/invoices/{held.no}", headers=headers).json()
    row = next(r for r in client.get("/api/invoices", headers=headers).json() if r["id"] == held.no)

    # Then the flag carries the server's percent and tolerance, the amount is 600 above the order, and the hold waits
    # for the buyer in words
    assert [f["text"] for f in record["flags"]] == ["Price above the order by 6% (allowed 2%)"]
    assert record["flags"][0]["tone"] == "red" and record["order_difference"] == "600.00"
    # it sits in the buyer's queue, not Finance's On hold (owner 9 Dec; w4 leftovers)
    assert row["queue"] == "buyer" and row["block_why"]["words"] == "Price above the order"
    assert row["block_why"]["waiting_for"] == "Buyer"  # a price hold is the buyer's (owner 11 Dec)


def test_a_clean_invoice_has_no_flags_and_sits_in_neither_queue(ledger: Any, outbox: Outbox) -> None:  # noqa: F811
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP Clerk", "AP")
    po_no, _ = _goods(ledger, qty="11", price="100")
    clean = _invoice(ledger, po_no, "11", "100", number="INV-CLEAN")
    headers = _headers(slug, ap, "AP")

    record = client.get(f"/api/invoices/{clean.no}", headers=headers).json()
    row = next(r for r in client.get("/api/invoices", headers=headers).json() if r["id"] == clean.no)

    assert record["flags"] == [] and record["order_difference"] == "0.00"
    assert row["queue"] == "other" and row["block_why"] is None


def test_the_timeline_reads_entered_then_held_with_who_did_it(ledger: Any, outbox: Outbox) -> None:  # noqa: F811
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP Clerk", "AP")
    po_no, _ = _goods(ledger, qty="10", price="1000")
    held = _invoice(ledger, po_no, "10", "1060", number="INV-PRICE")

    events = client.get(f"/api/invoices/{held.no}/timeline", headers=_headers(slug, ap, "AP")).json()["events"]

    assert [e["what"] for e in events] == ["Invoice entered by hand", "Held: Price above the order"]
    assert all(e["who"] and not e["automated"] for e in events)
