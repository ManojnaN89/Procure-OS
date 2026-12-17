"""What the order page says about each line: the price variance against a named reference (the contract price, else the
last price paid before the order, else the estimate), the delivery schedule with what was received into it, and the
documents grouped for the Documents tab."""

from datetime import date
from decimal import Decimal as D

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.main import app

client = TestClient(app)


def _order(store: Session) -> tuple[str, dict[str, str]]:
    po_no, logins = _sent(store, qty="10", price="100")
    pin_today(date(2026, 12, 8))
    store.execute(text("update po_line set need_by = '2026-11-20', price_record_id = null, est_price = 90"))
    store.commit()
    return po_no, _headers(store.info["slug"], logins["buyer"], "Buyer")


def _line(store: Session, po_no: str, headers: dict[str, str]) -> dict:
    reply = client.get(f"/api/purchase-orders/{po_no}", headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["lines"][0]


def test_with_no_earlier_purchase_the_variance_is_against_the_estimate(store: Session, outbox: Outbox) -> None:
    # Given an order line at 100.00 whose request estimated 90.00, with nothing bought before
    po_no, headers = _order(store)

    # When the buyer reads the line
    variance = _line(store, po_no, headers)["variance"]

    # Then the reference is the estimate and the variance is (100 - 90) x 10 = 100.00, 11.1 percent
    assert variance["kind"] == "estimate" and variance["reference_on"] is None
    assert (D(variance["per_unit"]), D(variance["amount"]), variance["pct"]) == (
        D("10"),
        D("100.00"),
        "11.1",
    )


def test_the_last_price_paid_before_the_order_beats_the_estimate_and_names_its_date(
    store: Session, outbox: Outbox
) -> None:
    # Given an earlier purchase of the item at 95.00 for the same place, and a later one that must not count
    po_no, headers = _order(store)
    place = store.execute(text("select ship_to_location from po")).scalar_one()
    for number, day, price in (
        ("OLD-1", "2026-10-01", "95"),
        ("LATE-1", "2026-12-20", "50"),
    ):
        store.execute(
            text(
                "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price) "
                "values (:n, 1, 'A', :l, :d, 5, 'NOS', :p)"
            ),
            {"n": number, "l": place, "d": day, "p": price},
        )
    store.commit()

    variance = _line(store, po_no, headers)["variance"]

    assert (variance["kind"], variance["reference_on"], D(variance["reference_price"])) == (
        "last_paid", "2026-10-01", D("95")
    )  # fmt: skip
    assert D(variance["amount"]) == D("50.00")


def test_the_contract_price_the_line_was_bought_at_is_the_reference_when_there_is_one(
    store: Session, outbox: Outbox
) -> None:
    # Given the same order bought on a contract price record of 100.00
    po_no, headers = _order(store)
    store.execute(
        text("update po_line set price_record_id = (select id from price_record order by id limit 1)"),
    )
    store.commit()
    listed = store.execute(
        text("select pr.price from po_line l join price_record pr on pr.id = l.price_record_id")
    ).scalar_one()

    variance = _line(store, po_no, headers)["variance"]

    assert variance["kind"] == "contract" and D(variance["reference_price"]) == D(listed)


def test_a_receipt_short_of_the_promised_date_shows_in_the_schedule_and_the_total_variance_follows(
    store: Session, outbox: Outbox
) -> None:
    # Given 6 of 10 received against a line promised for 20 Nov, with today 8 Dec
    po_no, headers = _order(store)
    _receive(store, po_no, "6")

    # When the buyer reads the order
    order = client.get(f"/api/purchase-orders/{po_no}", headers=headers).json()
    (slot,) = order["lines"][0]["schedule"]

    # Then the slot is short by 4 with the receipt named, and the order's total variance is the line's
    assert (slot["on"], D(slot["qty"]), slot["state"], D(slot["short"])) == (
        "2026-11-20",
        D("10"),
        "short",
        D("4"),
    )
    assert [(r["ref"].startswith("GRN"), D(r["qty"])) for r in slot["received"]] == [(True, D("6"))]
    assert D(order["variance_total"]["amount"]) == D(order["lines"][0]["variance"]["amount"])
    assert order["request_nos"]


def test_the_documents_are_grouped_with_the_receipt_and_the_version_with_who_and_when(
    store: Session, outbox: Outbox
) -> None:
    po_no, headers = _order(store)
    _receive(store, po_no, "6")

    reply = client.get(f"/api/purchase-orders/{po_no}/documents", headers=headers)

    assert reply.status_code == 200, reply.text
    groups = reply.json()
    assert [(v["version"], v["current"], v["has_file"]) for v in groups["versions"]] == [(1, True, True)]
    assert groups["versions"][0]["note"] == "As first sent"
    (receipt,) = groups["receipts"]
    assert receipt["no"].startswith("GRN") and receipt["note"].endswith("6 of 10") and receipt["by"]
    assert groups["acknowledgements"] == [] and groups["dispatch_notes"] == []


def test_the_trail_names_how_the_request_was_approved_or_that_it_needed_no_approval(
    store: Session, outbox: Outbox
) -> None:
    from p2p.approvals import outcome
    from p2p.platform import audit, sod
    from p2p.platform.sod import Actor

    # Given an order whose request has no approval on record: it needed none, so there is no Approved step
    po_no, headers = _order(store)
    request_no = store.execute(text("select request_no from po where no = :n"), {"n": po_no}).scalar_one()
    assert client.get(f"/api/purchase-orders/{po_no}", headers=headers).json()["record"]["request_approval"] is None

    # When a person approves it, the step names them and the day is the approval's own audit row
    approver = store.execute(text("select code, name from org_user order by code limit 1")).one()
    store.execute(
        text(
            "insert into approval_step (request_no, round, step, role, approver, status, acted_by, acted_at) "
            "values (:n, 1, 1, 'manager', :a, 'approved', :a, now())"
        ),
        {"n": request_no, "a": approver.code},
    )
    audit.record(store, sod.user(1), "request.approved", "request", request_no)
    store.commit()
    given = client.get(f"/api/purchase-orders/{po_no}", headers=headers).json()["record"]["request_approval"]
    assert (given["kind"], given["name"]) == ("person", approver.name) and given["at"]

    # And a request the value rule approved is "automatic" with no name
    audit.record(store, Actor("rule", "R1"), "request.auto_approve", "request", "R-AUTO")
    store.commit()
    automatic = outcome.of_request(store, "R-AUTO")
    assert automatic is not None and (automatic["kind"], automatic["name"]) == ("automatic", None)
    assert outcome.of_request(store, "R-NO-SUCH-REQUEST") is None
    assert outcome.of_request(store, None) is None


def test_a_draft_order_never_sent_is_not_described_as_first_sent(store: Session, outbox: Outbox) -> None:
    # Given an order whose first version was never sent to the supplier
    po_no, headers = _order(store)
    store.execute(text("update po_version set sent_at = null where po_no = :n"), {"n": po_no})
    store.commit()

    # When the buyer reads its documents
    groups = client.get(f"/api/purchase-orders/{po_no}/documents", headers=headers).json()

    # Then the first version says it is a draft that was not sent
    assert groups["versions"][0]["note"] == "Draft, not sent yet"
