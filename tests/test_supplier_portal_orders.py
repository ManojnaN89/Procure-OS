"""Supplier portal: answering an order with promised dates, delivered status, and sending an invoice for an order."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from test_supplier_portal import PATH, START, _login, client, portal_world  # noqa: F401 - the fixture is reused

from p2p.invoices import reading
from p2p.orders import confirmation
from p2p.platform import ui_api

PDF = ("invoice-77.pdf", b"%PDF-1.4\nsynthetic invoice\n%%EOF", "application/pdf")


def _sent_order(co: Any, no: str = "PO-A", supplier: str = "A", status: str = "sent") -> None:
    co.db.execute(
        text("insert into location (code, name) values ('LOC', 'Synthetic receiving place') on conflict do nothing")
    )
    co.db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, version, sent_at) "
            "values (:no, :s, 'LOC', :st, 1, :sent)"
        ),
        {"no": no, "s": supplier, "st": status, "sent": START},
    )
    co.db.execute(
        text(
            "insert into po_version (po_no, version, made_by, snapshot, sent_at) "
            "values (:no, 1, 'fixture', '{\"lines\": []}', :sent)"
        ),
        {"no": no, "sent": START},
    )
    co.db.execute(
        text(
            "insert into po_line (po_no, line_no, qty, unit_price, gst_rate, taxable, source, need_by) "
            "values (:no, 1, 10, 100, 18, 1000, 'award', :day)"
        ),
        {"no": no, "day": START.date() + timedelta(days=4)},
    )
    co.db.commit()


ACCEPTANCE = {"name": "Synthetic Supplier", "designation": "Order Manager", "payment_terms": "As agreed"}


def test_signed_in_acceptance_records_who_accepted_and_the_promised_date(portal_world, monkeypatch):  # noqa: F811
    # Given a supplier signed in to the portal with a sent order needed on 10 Nov
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    _sent_order(co)
    monkeypatch.setattr("p2p.requests.material.after_event", lambda *args, **kwargs: None)
    path = f"{PATH}/orders/PO-A/answer"

    # When a decline carries promised dates it is refused; an acceptance promising the needed date is recorded
    declined = client.post(
        path,
        json={"po_version": 1, "answer": "decline", "reason": "No capacity",
              "promised_dates": [{"line_no": 1, "date": "2026-11-10"}]},
        headers={**headers, "Idempotency-Key": "decline"},
    )  # fmt: skip
    accepted = client.post(
        path,
        json={"po_version": 1, "answer": "accept", "acceptance": ACCEPTANCE,
              "promised_dates": [{"line_no": 1, "date": "2026-11-10"}]},
        headers={**headers, "Idempotency-Key": "accept"},
    )  # fmt: skip

    # Then the decline is refused, the acceptance names the person and the order shows it as accepted
    assert declined.status_code == 422
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    who = co.db.execute(
        text("select acceptor_name, acceptor_designation, source from po_supplier_acceptance where po_no = 'PO-A'")
    ).one()
    assert tuple(who) == ("Synthetic Supplier", "Order Manager", "portal")
    order = client.get(f"{PATH}/orders/PO-A", headers=headers).json()
    assert order["answer_status"] == "accepted"


def test_a_delivered_order_shows_as_delivered_to_the_supplier(portal_world):  # noqa: F811
    # Given a received order and a part-received one
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    _sent_order(co, "PO-R", status="received")
    _sent_order(co, "PO-P", status="part_received")

    # When the supplier lists its orders
    items = {row["no"]: row["status"] for row in client.get(f"{PATH}/orders", headers=headers).json()["items"]}

    # Then it sees what arrived, not "sent"
    assert items == {"PO-R": "received", "PO-P": "part_received"}


def test_supplier_sends_a_partial_dispatch_and_sees_remaining_quantities(
    portal_world: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # noqa: F811
    # Given a supplier's accepted order and a different supplier's signed-in session.
    make, _, sent = portal_world
    co = make()
    _sent_order(co)
    a, b = _login(co, sent), _login(co, sent, "B")  # type: ignore[no-untyped-call]
    path = f"{PATH}/orders/PO-A"
    monkeypatch.setattr("p2p.requests.material.after_event", lambda *args, **kwargs: None)
    accepted = client.post(
        path + "/answer",
        headers={**a, "Idempotency-Key": "accept-dispatch"},
        json={
            "po_version": 1,
            "answer": "accept",
            "acceptance": ACCEPTANCE,
        },
    )
    assert accepted.status_code == 200, accepted.text
    before = client.get(path, headers=a).json()
    assert before["can_dispatch"] and not before["dispatch_notes"]
    assert Decimal(before["dispatch_lines"][0]["qty"]) == Decimal("10")

    # When a dispatch note is posted and repeated with the same key.
    shipment = {
        "po_version": 1,
        "quantities": {"1": "4"},
        "shipped_on": START.date().isoformat(),
        "expected_on": (START.date() + timedelta(days=2)).isoformat(),
        "vehicle": "SYNTH-01",
        "lr_no": "LR-SYNTH",
    }
    assert client.post(path + "/dispatch", headers={**b, "Idempotency-Key": "ship"}, json=shipment).status_code == 404
    headers = {**a, "Idempotency-Key": "ship"}
    result = client.post(path + "/dispatch", headers=headers, json=shipment)
    assert result.status_code == 200, result.text
    assert client.post(path + "/dispatch", headers=headers, json=shipment).json() == result.json()

    # Then the notes and the balance agree, and only one audited write exists.
    record = client.get(path, headers=a).json()
    assert record["dispatched"] and record["dispatched_on"] == shipment["shipped_on"]
    assert record["expected_on"] == shipment["expected_on"]
    assert Decimal(record["dispatch_lines"][0]["qty"]) == Decimal("6")
    (note,) = record["dispatch_notes"]
    assert note["vehicle"] == "SYNTH-01" and note["lr_no"] == "LR-SYNTH"
    assert note["lines"][0]["qty"] == "4"
    assert co.db.execute(text("select count(*) from audit_event where action = 'po.dispatch_note'")).scalar_one() == 1


def test_supplier_sends_an_invoice_for_its_order_and_ap_gets_a_draft(portal_world, monkeypatch):  # noqa: F811
    # Given a signed-in supplier with an order, and another supplier's order; the document text cannot be read here
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    _sent_order(co)
    _sent_order(co, "PO-B", supplier="B")
    monkeypatch.setattr(reading, "extract_text", lambda data, name: (_ for _ in ()).throw(ValueError("no text")))
    monkeypatch.setattr(ui_api, "assistant_gateway", lambda: None)

    # When it sends a text file, an invoice for B's order, then a PDF for its own order (twice with the same key)
    wrong = client.post(f"{PATH}/orders/PO-A/invoices", headers={**headers, "Idempotency-Key": "txt"},
                        files={"file": ("invoice.txt", b"hello", "text/plain")})  # fmt: skip
    other = client.post(
        f"{PATH}/orders/PO-B/invoices", headers={**headers, "Idempotency-Key": "b"}, files={"file": PDF}
    )
    first = client.post(
        f"{PATH}/orders/PO-A/invoices", headers={**headers, "Idempotency-Key": "a"}, files={"file": PDF}
    )
    again = client.post(
        f"{PATH}/orders/PO-A/invoices", headers={**headers, "Idempotency-Key": "a"}, files={"file": PDF}
    )

    # Then only its own order takes the PDF; one draft waits for AP, audited with the order, and it is listed
    assert wrong.status_code == 422
    assert other.status_code == 404
    assert first.status_code == 201, first.text
    assert again.json() == first.json()
    draft = co.db.execute(text("select supplier_code, status, source from invoice_draft")).all()
    assert [tuple(row) for row in draft] == [("A", "needs_person", "upload")]
    assert co.db.execute(
        text("select after ->> 'po_no' from audit_event where action = 'supplier_portal.invoice_upload'")
    ).scalars().all() == ["PO-A"]
    listed = client.get(f"{PATH}/orders/PO-A/invoices", headers=headers).json()
    assert [(row["file"], row["status"]) for row in listed] == [("invoice-77.pdf", "with_accounts")]
    assert client.get(f"{PATH}/orders/PO-B/invoices", headers=headers).status_code == 404


@pytest.mark.parametrize(("stored", "shown"), [("910.0000", "910"), ("0.5000", "0.5"), ("1200", "1200")])
def test_a_supplier_change_keeps_the_old_value_in_plain_digits(stored, shown):
    # Given an order line price as stored; when it becomes a change's old value; then it reads as digits
    assert confirmation._old_value("price", {"unit_price": Decimal(stored)}) == shown
    assert confirmation._old_value("qty", {"qty": Decimal(stored)}) == shown


@pytest.mark.parametrize("status", ["sent", "acknowledged", "part_received"])
def test_supplier_asks_for_a_change_on_every_order_status_the_portal_offers_it(portal_world, monkeypatch, status):  # noqa: F811
    # Given a supplier signed in with an order the buyer has already recorded as confirmed (the portal shows it as sent)
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    _sent_order(co, status=status)
    co.db.execute(text("update po_version set acknowledged_at = :t where po_no = 'PO-A'"), {"t": START})
    co.db.commit()
    monkeypatch.setattr("p2p.requests.material.after_event", lambda *args, **kwargs: None)
    path = f"{PATH}/orders/PO-A"

    # When it asks for a later delivery date, and another supplier tries the same on that order
    asked = client.post(
        path + "/answer",
        headers={**headers, "Idempotency-Key": f"change-{status}"},
        json={"po_version": 1, "answer": "change", "reason": "Castings come five days later",
              "changes": [{"line_no": 1, "field": "delivery_on", "value": "2026-11-20"}]},
    )  # fmt: skip
    other = client.post(
        path + "/answer",
        headers={**_login(co, sent, "B"), "Idempotency-Key": f"other-{status}"},
        json={"po_version": 1, "answer": "decline", "reason": "Not mine"},
    )

    # Then the change reaches the buyer, and the other supplier's session cannot see the order
    assert asked.status_code == 200, asked.text
    assert asked.json()["status"] == "change_pending"
    assert co.db.execute(text("select count(*) from po_change where po_no = 'PO-A'")).scalar() == 1
    assert other.status_code == 404
