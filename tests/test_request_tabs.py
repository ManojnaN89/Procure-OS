"""The Sourcing tab and the Approval & budget tab of the purchase requisition page: the map from each request line to its
RFQ, its purchase orders (a split line has one each) and what came in; who decided and the budget they decided against.
Same small company as test_sourcing."""

import json
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_request_page import _buyer, _page
from test_sourcing import _request, db  # noqa: F401 - db is the fixture

from p2p.formulas.budget import left_after
from p2p.main import app
from p2p.requests import request_tabs

D = Decimal
client = TestClient(app)


def _supplier(db: Session, code: str) -> None:
    db.execute(
        text("insert into supplier (code, legal_name, status) values (:c, :n, 'active') on conflict do nothing"),
        {"c": code, "n": f"Supplier {code}"},
    )


def _order(
    db: Session, po_no: str, supplier: str, request_no: str, line: int, qty: str, received: str, status: str
) -> None:
    _supplier(db, supplier)
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:p, :s, 'WH-BLR', :st, 100, 118)"
        ),
        {"p": po_no, "s": supplier, "st": status},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, unit_price, gst_rate, "
            "taxable, received_qty, source) values (:p, 1, :n, :l, null, :q, 'NOS', 10, 18, 100, :r, 'award')"
        ),
        {"p": po_no, "n": request_no, "l": line, "q": D(qty), "r": D(received)},
    )


def test_the_sourcing_map_gives_each_line_its_rfq_and_one_row_per_order_of_a_split_line(db: Session) -> None:
    # given a request of two lines: line 1 bought on one order, line 2 asked by RFQ and split 80 + 40 between suppliers
    no = _request(db, "R-MAP", [(None, "40", "Copper wire", "C1"), (None, "120", "Seal", "C1")])
    db.execute(
        text(
            "insert into rfq (no, request_no, category_code, status, due_date, delivery_location) values ('RFQ-MAP', :n, 'C1', 'awarded', '2026-11-15', 'WH-BLR')"
        ),
        {"n": no},
    )
    db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, qty) values ('RFQ-MAP', 1, :n, 2, 120)"
        ),
        {"n": no},
    )
    _order(db, "PO-MAP-1", "S1", no, 1, "40", "40", "received")
    _order(db, "PO-MAP-2", "S1", no, 2, "80", "20", "part_received")
    _order(db, "PO-MAP-3", "S2", no, 2, "40", "0", "sent")
    _order(db, "PO-MAP-X", "S2", no, 2, "5", "0", "cancelled")  # a cancelled order is not on the map
    db.commit()

    # when the map is read
    wire, seal = request_tabs.sourcing_map(db, no)

    names = {code: name for code, name in db.execute(text("select code, legal_name from supplier"))}
    # then line 1 has no RFQ and one order, line 2 has the RFQ and its two live orders with the quantity each carries
    assert wire["rfq"] is None
    assert [(o["po_no"], o["qty"], o["received"]) for o in wire["orders"]] == [("PO-MAP-1", "40", "40")]
    assert seal["rfq"] == {"no": "RFQ-MAP", "status": "awarded"}
    assert [(o["po_no"], o["supplier"], o["qty"], o["received"], o["status"]) for o in seal["orders"]] == [
        ("PO-MAP-2", names["S1"], "80", "20", "part_received"),
        ("PO-MAP-3", names["S2"], "40", "0", "sent"),
    ]
    # and each order says what is still to come and what was rejected, the figures the order page uses too
    assert [(o["to_come"], o["rejected"]) for o in seal["orders"]] == [("60", "0"), ("40", "0")]


def test_a_combined_order_line_shows_only_this_requests_part_of_it(db: Session) -> None:
    # given one order line of 100 that carries 60 for this request and 40 for another
    no = _request(db, "R-COMB", [(None, "60", "Seal", "C1")])
    other = _request(db, "R-OTHER", [(None, "40", "Seal", "C1")])
    _order(db, "PO-COMB", "S1", no, 1, "100", "50", "sent")
    for request, qty, received in ((no, "60", "30"), (other, "40", "20")):
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, received_qty) "
                "values ('PO-COMB', 1, :r, 1, :q, :v)"
            ),
            {"r": request, "q": D(qty), "v": D(received)},
        )
    db.commit()

    # when the map of this request is read
    (line,) = request_tabs.sourcing_map(db, no)

    # then the order shows this request's 60 and the 30 received against it, once
    assert [(o["po_no"], o["qty"], o["received"]) for o in line["orders"]] == [("PO-COMB", "60", "30")]
    assert [(o["to_come"], o["rejected"]) for o in line["orders"]] == [("30", "0")]


def _invoice(db: Session, no: str, po_no: str, status: str, kind: str = "invoice") -> None:
    db.execute(
        text(
            "insert into invoice (no, type, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_at, "
            "received_on, channel, taxable, cgst, sgst, igst, cess, round_off, total, status, payment_block, kind, issuer) "
            "values (:n, :t, 'S1', :n, :n, '2026-12-05', '2026-27', '2026-12-05', '2026-12-05', 'upload', 100, 9, 9, 0, 0, 0, "
            "118, :s, 'none', 'po', 'supplier')"
        ),
        {"n": no, "t": kind, "s": status},
    )
    db.execute(
        text(
            "insert into invoice_line (invoice_no, line_no, po_no, po_line_no, qty, unit_price, discount, taxable, gst_rate, "
            "cgst, sgst, igst, free_line) values (:n, 1, :p, 1, 10, 10, 0, 100, 18, 9, 9, 0, false)"
        ),
        {"n": no, "p": po_no},
    )


def test_each_order_says_where_its_supplier_invoices_stand(db: Session) -> None:
    # given three orders for one request: one invoiced and paid, one invoiced and on hold, one not invoiced yet
    no = _request(db, "R-INV", [(None, "10", "Seal", "C1"), (None, "10", "Wire", "C1"), (None, "10", "Box", "C1")])
    _order(db, "PO-INV-1", "S1", no, 1, "10", "10", "received")
    _order(db, "PO-INV-2", "S1", no, 2, "10", "10", "received")
    _order(db, "PO-INV-3", "S1", no, 3, "10", "0", "sent")
    _invoice(db, "INV-PAID", "PO-INV-1", "paid")
    _invoice(db, "INV-HOLD", "PO-INV-2", "blocked")
    _invoice(db, "INV-OFF", "PO-INV-3", "cancelled")  # a cancelled invoice does not count
    db.commit()

    # when the map is read
    paid, held, open_ = request_tabs.sourcing_map(db, no)

    # then each order carries the Tracker's words for its invoices, and an order with none says nothing
    assert [o["invoice"] for o in paid["orders"]] == ["Paid"]
    assert [o["invoice"] for o in held["orders"]] == ["Invoiced"]
    assert [o["invoice"] for o in open_["orders"]] == [""]


def test_a_line_with_nothing_bought_yet_has_no_rfq_and_no_orders_in_the_page(db: Session) -> None:
    # given an approved request nothing has been done for
    no = _request(db, "R-NONE", [(None, "5", "Seal", "C1")])

    # when the buyer opens the page
    page = _page(db, no, _buyer(db))

    # then its sourcing row is empty, ready to show a dash
    (line,) = page["sourcing"]
    assert (line["line_no"], line["qty"], line["rfq"], line["orders"]) == (1, "5", None, [])


def test_the_budget_at_approval_adds_up_and_old_checks_count_everything_as_committed() -> None:
    # given a stored check with spent and held figures, and one stored before spent was kept apart
    stored = {
        "budget": "4000000.00", "spent": "2285000.00", "held_by_requests": "40000.00", "held_by_orders": "900000.00",
        "committed": "3225000.00", "requested": "102720.00", "cost_centre_names": ["Production"], "status": "ok",
    }  # fmt: skip
    old = {"budget": "1000.00", "committed": "400.00", "requested": "100.00", "cost_centres": ["CC9"], "status": "ok"}

    # when the rows are made
    new_row, old_row = request_tabs.budget_rows([stored, old, {"budget": None, "committed": "0", "requested": "5"}])

    # then each shows what is left once the request counts, and a check without a budget is left out
    assert (new_row["spent"], new_row["committed"], new_row["available_after"]) == (
        "2285000.00",
        "940000.00",
        "672280.00",
    )
    assert (old_row["spent"], old_row["committed"], old_row["available_after"]) == ("0.00", "400.00", "500.00")
    assert new_row["cost_centre"] == "Production"


def test_what_is_left_of_a_budget_can_be_negative_and_is_exact_to_the_paisa() -> None:
    assert left_after(D("100"), D("0"), D("0"), D("100")) == D("0.00")  # exactly used up
    assert left_after(D("100"), D("0.01"), D("0"), D("100")) == D("-0.01")  # one paisa over
    assert left_after(D("1000.50"), D("200.25"), D("300.10"), D("0.15")) == D("500.00")


def test_a_request_the_system_approved_shows_the_stored_reason_and_the_budget_it_was_checked_against(
    db: Session,
) -> None:
    # given an approved request with a stored reason and the budget check stored when it was decided
    no = _request(db, "R-AUTO", [(None, "5", "Seal", "C1")])
    check = [{"budget": "50000.00", "spent": "1000.00", "held_by_requests": "0.00", "held_by_orders": "9000.00",
              "committed": "10000.00", "requested": "2000.00", "gl_code": "G1", "cost_centres": ["CC1"], "status": "ok", "level": "cost_centre"}]  # fmt: skip
    db.execute(
        text(
            "update request set decision_reason = 'Approved within the automatic limit', decided_at = now(), budget_check = cast(:b as jsonb) where no = :n"
        ),
        {"b": json.dumps(check), "n": no},
    )
    db.commit()

    # when the page reads it
    approval: dict[str, Any] = _page(db, no, _buyer(db))["approval"]

    # then the reason is the stored one, and the budget is the one stored at the decision (not today's)
    assert approval["reason"] == "Approved within the automatic limit"
    assert approval["budget"]["as_of"] == "approval"
    (row,) = approval["budget"]["rows"]
    assert (row["budget"], row["spent"], row["committed"], row["this_request"], row["available_after"]) == (
        "50000.00", "1000.00", "9000.00", "2000.00", "38000.00",
    )  # fmt: skip


def test_the_history_names_the_system_as_an_automated_action_and_shows_no_rule_codes(db: Session) -> None:
    # given a request the system approved by its value rule
    no = _request(db, "R-HIST", [(None, "5", "Seal", "C1")])
    db.execute(
        text("update request set decided_at = now(), rule_code = 'REQ-1', rule_version = 3 where no = :n"),
        {"n": no},
    )
    db.execute(
        text(
            "insert into request_version (request_no, version, status, digest, snapshot, decided_by) "
            "values (:n, 1, 'approved', 'fixture', '{}', 'rule REQ-1 v3')"
        ),
        {"n": no},
    )
    db.execute(text("update request set version = 1 where no = :n"), {"n": no})
    db.commit()

    # when the page reads its history
    history = _page(db, no, _buyer(db))["history"]

    # then the approval is by an automated action, and nobody is called Autopilot or a rule
    approved = next(event for event in history if event["title"] == "Approved automatically")
    assert approved["by"] == "Automated action"
    assert not any("Autopilot" in str(event["by"]) or "REQ-1" in str(event) for event in history)
