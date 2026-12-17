"""The Tracker tab: the documents of one buying case as a tree of requests, quotation requests and orders, in words,
and the whole chain as steps from requisition to payment.

The tree reads the order trace (`trace.chain`); these tests build the cases with plain rows, ask the API as different
people and check the shape: who is a root, what sits under what, which document is the page's own, and that no link
the reader may not open and no amount the reader may not read leaves the server.
"""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, _request, db  # noqa: F401 - the same small company

from p2p.main import app
from p2p.platform import routing, tenants, users

client = TestClient(app)
X = "insert into {} ({}) values ({})"


def _insert(db: Session, table: str, **row: Any) -> None:
    columns = ", ".join(row)
    values = ", ".join(f":{k}" for k in row)
    db.execute(text(X.format(table, columns, values)), row)


def _rfq(db: Session, no: str, request_no: str, status: str, line: int, asked: int = 3, quoted: int = 0) -> None:
    _insert(db, "rfq", no=no, request_no=request_no, due_date="2026-12-12", status=status, delivery_location="WH-BLR")
    _insert(db, "rfq_line", rfq_no=no, line_no=1, request_no=request_no, request_line_no=line, qty=1)
    for code in ("S1", "S2", "S3", "S4")[:asked]:
        _insert(db, "rfq_supplier", rfq_no=no, supplier_code=code)
    for n, code in enumerate(("S1", "S2", "S3", "S4")[:quoted]):
        _insert(db, "quote", no=f"{no}-Q{n}", rfq_no=no, supplier_code=code, revision=1, received_on="2026-12-01",
                channel="portal", received_at="2026-12-01")  # fmt: skip


def _order(db: Session, no: str, supplier: str, serves: dict[str, int], status: str, *, rfq: str | None = None,
           contract: str | None = None, due: str = "2026-12-15") -> None:  # fmt: skip
    _insert(db, "po", no=no, supplier_code=supplier, ship_to_location="WH-BLR", rfq_no=rfq, contract_code=contract,
            status=status)  # fmt: skip
    _insert(db, "po_line", po_no=no, line_no=1, qty=10, unit_price=100, gst_rate=18, taxable=1000, cgst=90, sgst=90,
            igst=0, need_by=due, status="open", source="award")  # fmt: skip
    for request_no, line in serves.items():  # each request line is on one order
        _insert(db, "po_line_source", po_no=no, po_line_no=1, request_no=request_no, request_line_no=line, qty=5,
                received_qty=0, invoiced_qty=0, status="open")  # fmt: skip


def _invoice(db: Session, no: str, po_no: str, status: str) -> None:
    _insert(db, "invoice", no=no, type="invoice", supplier_code="S2", supplier_invoice_no=no, dedupe_key=no,
            invoice_date="2026-12-05", fy="2026-27", received_at="2026-12-05", received_on="2026-12-05",
            channel="upload", taxable=1000, cgst=90, sgst=90, igst=0, cess=0, round_off=0, total=1180, status=status,
            payment_block="none", kind="po", issuer="supplier")  # fmt: skip
    _insert(db, "invoice_line", invoice_no=no, line_no=1, po_no=po_no, po_line_no=1, qty=10, unit_price=100,
            discount=0, taxable=1000, gst_rate=18, cgst=90, sgst=90, igst=0, free_line=False)  # fmt: skip


def _receipt(db: Session, no: str, po_no: str, *, accepted: str = "10") -> None:
    _insert(
        db, "goods_receipt", no=no, po_no=po_no, location_code="WH-BLR", gate_entry_at="2026-12-10",
        received_by="U1", posted_by="U1", inspection_status="passed", accepted_on="2026-12-10", status="posted",
    )  # fmt: skip
    _insert(
        db, "gr_line", gr_no=no, po_no=po_no, po_line_no=1, qty_received=accepted, qty_accepted=accepted,
        qty_rejected=0, qty_excess=0,
    )  # fmt: skip


def _payment(
    db: Session, no: str, run_no: str, invoice_no: str, po_no: str, *, amount: str = "1180", paid_on: str = "2026-12-20"
) -> None:  # fmt: skip
    _insert(db, "payment_run", no=run_no, run_date=paid_on, proposed_by="U9", approved_by="U9", status="paid",
            total=amount)  # fmt: skip
    _insert(
        db, "payment", no=no, run_no=run_no, type="invoice", supplier_code="S2", po_no=po_no, amount=amount,
        tds_amount=0, msme_interest=0, mode="neft", utr=f"UTR-{no}", paid_on=paid_on, status="settled",
        recorded_by="U9",
    )  # fmt: skip
    _insert(db, "payment_allocation", payment_no=no, invoice_no=invoice_no, amount=amount, discount=0)


def _approval(db: Session, request_no: str) -> None:
    """One approved step under rule REQ-TRK v1, by a named approver, on the request's latest round."""
    db.execute(
        text(
            "insert into org_user (code, name, email, active) values ('U-TRK', 'Asha Approver', :e, true) "
            "on conflict (code) do nothing"
        ),
        {"e": f"asha{db.info['sfx']}@x.example"},
    )
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "location_code, spend_type, approver_chain, version, effective_from) values "
            "('REQ-TRK', 'request', 15000.01, 100000, 'ANY', 'ANY', 'ANY', 'opex', 'manager', 1, '2026-01-01') "
            "on conflict do nothing"
        )
    )
    db.execute(
        text(
            "update request set approval_round = 1, rule_code = 'REQ-TRK', rule_version = 1, "
            "decision_reason = 'Approved by Asha Approver under rule REQ-TRK v1', decided_at = '2026-12-02' "
            "where no = :n"
        ),
        {"n": request_no},
    )
    _insert(
        db, "approval_step", request_no=request_no, round=1, step=1, role="manager", approver="U-TRK",
        status="approved", acted_by="U-TRK", acted_at="2026-12-02", rule_code="REQ-TRK", rule_version=1,
    )  # fmt: skip


def _steps(tree: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {step["key"]: step["documents"] for step in tree["steps"]}


def _as(db: Session, role: str) -> dict[str, str]:
    slug, sfx = db.info["slug"], db.info["sfx"]
    logins = db.info.setdefault("logins", {})
    if role not in logins:
        logins[role] = users.create_user(slug, f"{role.lower()}{sfx}@x.example", PASSWORD, role, role)
    return _headers(slug, logins[role], role)


def _tree(db: Session, no: str, role: str = "Buyer") -> Any:
    return client.get(f"/api/trace/tree/{no}", headers=_as(db, role))


def _shape(node: dict[str, Any]) -> tuple[Any, ...]:
    return node["no"], [_shape(c) for c in node["children"]]


def _two_rfqs_and_a_contract_order(db: Session) -> None:
    _request(
        db, "R-T1", [("A", "1", None, "C1"), ("B", "1", None, "C1"), ("D", "1", None, "C2"), ("B", "1", None, "C1")]
    )
    _rfq(db, "RFQ-T1", "R-T1", "awarded", 1, quoted=3)
    _rfq(db, "RFQ-T2", "R-T1", "sent", 4, asked=3, quoted=2)
    _order(db, "PO-T1", "S2", {"R-T1": 1}, "received", rfq="RFQ-T1")
    _order(db, "PO-T2", "S3", {"R-T1": 2}, "sent", rfq="RFQ-T1", due="2026-12-15")
    _order(db, "PO-T3", "S1", {"R-T1": 3}, "acknowledged", contract="K-ACTIVE")
    _invoice(db, "INV-T1", "PO-T1", "paid")
    db.commit()


def test_a_request_with_two_quotation_requests_and_a_contract_order_is_one_tree(db: Session) -> None:  # noqa: F811
    # Given a request whose lines went to two quotation requests (one awarded to two suppliers) and a contract order
    _two_rfqs_and_a_contract_order(db)

    # When the buyer opens the Tracker tab of the request
    got = _tree(db, "R-T1")

    # Then the request is the one root, the awarded RFQ holds its two orders and the contract order hangs on the request
    assert got.status_code == 200, got.text
    tree = got.json()
    (root,) = tree["roots"]
    assert _shape(root) == ("R-T1", [("RFQ-T1", [("PO-T1", []), ("PO-T2", [])]), ("RFQ-T2", []), ("PO-T3", [])])
    assert tree["summary"] == "1 PR → 2 RFQs → 3 POs · 1 received · 1 paid"
    assert (
        root["label"] == "Bearing and 3 more" and root["status"] == "Being bought"
    )  # RFQ-T2 is still out, as the header words it
    rfq1, rfq2, contract = root["children"]
    assert rfq1["status"] == "Awarded" and rfq2["status"] == "Waiting for quotes (2 of 3)"
    assert [(o["label"], o["status"]) for o in rfq1["children"]] == [
        ("Bravo Supplies", "Goods received · Paid"),
        ("Charlie Works", "Sent"),
    ]
    assert rfq1["children"][1]["next"] == {"label": "due", "date": "2026-12-15"}
    assert (contract["label"], contract["status"]) == ("Alpha Traders (contract)", "Acknowledged")
    assert [n["current"] for n in (root, rfq1, rfq2, contract)] == [True, False, False, False]
    assert root["href"] == "#/requisitions/R-T1" and contract["href"] == "#/purchase-orders/PO-T3"


def test_an_rfq_awarded_to_two_suppliers_starts_at_its_request_and_marks_itself(db: Session) -> None:  # noqa: F811
    # Given the same case
    _two_rfqs_and_a_contract_order(db)

    # When the buyer opens the Tracker tab of the awarded RFQ
    tree = _tree(db, "RFQ-T1").json()

    # Then the tree starts at the request, the whole case is there and the RFQ is the highlighted node
    (root,) = tree["roots"]
    assert root["no"] == "R-T1" and tree["summary"].startswith("1 PR → 2 RFQs → 3 POs")
    marked = [n["no"] for n in [root, *root["children"]] if n["current"]]
    assert marked == ["RFQ-T1"]


def test_an_order_serving_two_requests_shows_each_request_as_a_root(db: Session) -> None:  # noqa: F811
    # Given one order that serves two requests, and a second order that serves only the first
    _request(db, "R-U1", [("A", "1", None, "C1"), ("B", "1", None, "C1")])
    _request(db, "R-U2", [("B", "1", None, "C1")])
    _order(db, "PO-U1", "S1", {"R-U1": 1, "R-U2": 1}, "sent", contract="K-ACTIVE")
    _order(db, "PO-U2", "S2", {"R-U1": 2}, "approved")
    db.commit()

    # When the buyer opens the Tracker tab of the shared order
    tree = _tree(db, "PO-U1").json()

    # Then both requests are roots and the order is under each, highlighted; the other order is under the first only
    assert [_shape(r) for r in tree["roots"]] == [("R-U1", [("PO-U1", []), ("PO-U2", [])]), ("R-U2", [("PO-U1", [])])]
    assert tree["summary"] == "2 PRs → 2 POs"
    assert [n["current"] for r in tree["roots"] for n in r["children"]] == [True, False, True]

    # and from the first request alone the order is its own child, never "line 1"
    alone = _tree(db, "R-U1").json()
    assert [r["no"] for r in alone["roots"]] == ["R-U1"] and "Line" not in str(alone)


def _nodes(tree: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    todo = list(tree["roots"])
    while todo:
        node = todo.pop()
        found[node["no"]] = node
        todo.extend(node["children"])
    return found


def test_the_roots_carry_no_amount_and_only_order_or_invoice_readers_see_step_amounts(db: Session) -> None:  # noqa: F811
    # Given the paid case
    _two_rfqs_and_a_contract_order(db)

    # When a buyer opens the request, and finance (who may open orders and invoices, not requests) opens the paid order
    buyer = _tree(db, "R-T1", "Buyer")
    finance = _tree(db, "PO-T1", "Finance")

    # Then the tree nodes carry no money field and the invoice is still a word on the order, while the invoice step
    # shows its amount to both (each may read the order's amount, and finance the invoice's own)
    for got in (buyer, finance):
        assert got.status_code == 200, got.text
        for node in _nodes(got.json()).values():
            assert not {"amount", "total", "price", "value"} & set(node)
        assert _nodes(got.json())["PO-T1"]["status"] == "Goods received · Paid"
        (invoice,) = _steps(got.json())["invoice"]
        assert invoice["no"] == "INV-T1" and invoice["amount"] == "1180.00" and invoice["amount_restricted"] is False
    # and finance sees the request and the quotation requests as names only, the orders as links
    seen = _nodes(finance.json())
    assert [seen[no]["href"] for no in ("R-T1", "RFQ-T1", "RFQ-T2")] == [None, None, None]
    assert seen["PO-T1"]["href"] == "#/purchase-orders/PO-T1" and seen["PO-T1"]["current"] is True

    # and a person who may not open the document is told it does not exist
    assert _tree(db, "R-T1", "Finance").status_code == 404
    assert _tree(db, "R-T1", "Requester").status_code == 404
    assert _tree(db, "NOPE", "Buyer").status_code == 404

    # and the requester who raised it sees the invoice as a document, but not its amount
    _as(db, "Requester")
    db.execute(
        text("insert into org_user (code, name, email, active) values ('U-OWN', 'Owner', :e, true)"),
        {"e": f"requester{db.info['sfx']}@x.example"},
    )
    db.execute(text("update request set requester = 'U-OWN' where no = 'R-T1'"))
    db.commit()
    (invoice,) = _steps(_tree(db, "R-T1", "Requester").json())["invoice"]
    assert invoice["no"] == "INV-T1" and invoice["amount"] is None and invoice["amount_restricted"] is True


def test_whoever_can_open_a_documents_page_sees_its_tree_and_nobody_else_does(db: Session) -> None:  # noqa: F811
    # Given the paid case, and a requester who raised the request
    _two_rfqs_and_a_contract_order(db)
    _as(db, "Requester")
    db.execute(
        text("insert into org_user (code, name, email, active) values ('U-OWN', 'Owner', :e, true)"),
        {"e": f"requester{db.info['sfx']}@x.example"},
    )
    db.execute(text("update request set requester = 'U-OWN' where no = 'R-T1'"))
    db.commit()
    pages = {"R-T1": "/api/requisitions/R-T1", "RFQ-T1": "/api/rfqs/RFQ-T1", "PO-T1": "/api/purchase-orders/PO-T1"}

    # When each person asks for the page of each document and for its tree
    # Then the tree answers exactly where the page does
    for role in ("Buyer", "Approver", "Finance", "Store", "Requester", "Manager", "Admin"):
        for no, page in pages.items():
            opened = client.get(page, headers=_as(db, role)).status_code == 200
            assert (_tree(db, no, role).status_code == 200) is opened, (role, no)

    # and the requester who raised the request sees the whole case as names, with a link only on the request
    seen = _nodes(_tree(db, "R-T1", "Requester").json())
    assert seen["R-T1"]["href"] == "#/requisitions/R-T1"
    assert seen["PO-T1"]["href"] is None and seen["RFQ-T1"]["href"] is None
    # and an approver, who may open orders but not requests, gets the order's tree
    assert _tree(db, "PO-T1", "Approver").status_code == 200


def _closed_request_on_one_order(db: Session, no: str, order_status: str) -> None:
    _request(db, no, [("A", "1", None, "C1")], status="closed")
    db.execute(text("update request_line set status = 'ordered' where request_no = :n"), {"n": no})
    _order(db, f"PO-{no}", "S2", {no: 1}, order_status, contract="K-ACTIVE")
    db.commit()


def test_a_request_is_worded_in_the_tracker_as_it_is_in_its_header_and_the_list(db: Session) -> None:  # noqa: F811
    # Given requests whose every line is on an order that is sent, received and closed
    words = {"sent": "Sent", "received": "Received", "closed": "Closed"}
    for n, order_status in enumerate(words, start=1):
        _closed_request_on_one_order(db, f"R-W{n}", order_status)

    for n, (order_status, word) in enumerate(words.items(), start=1):
        # When the buyer reads the request's page (header status) and the root of its Tracker tab
        header = client.get(f"/api/requisitions/R-W{n}", headers=_as(db, "Buyer")).json()["status"]
        root = _tree(db, f"R-W{n}").json()["roots"][0]

        # Then both say the order's state in the same word: a request whose orders are all closed is Closed
        assert header == order_status and root["status"] == word, order_status


def test_a_request_with_every_line_on_an_order_not_yet_read_is_ordered_in_the_tracker(db: Session) -> None:  # noqa: F811
    # Given a closed request whose line is on an order that is still a draft
    _closed_request_on_one_order(db, "R-W5", "draft")

    # When the buyer opens its Tracker tab
    root = _tree(db, "R-W5").json()["roots"][0]

    # Then the request is Ordered, as the list says
    assert root["status"] == "Ordered"


def _full_chain(db: Session) -> None:
    """One request through approval, an awarded RFQ, an order, a receipt, a paid invoice and its payment."""
    _request(db, "R-F1", [("A", "10", None, "C1")], status="approved")
    _approval(db, "R-F1")
    _rfq(db, "RFQ-F1", "R-F1", "awarded", 1, quoted=3)
    _order(db, "PO-F1", "S2", {"R-F1": 1}, "received", rfq="RFQ-F1")
    _receipt(db, "GRN-F1", "PO-F1", accepted="10")
    _invoice(db, "INV-F1", "PO-F1", "paid")
    _payment(db, "PAY-F1", "RUN-F1", "INV-F1", "PO-F1")
    db.commit()


def test_a_request_through_payment_shows_every_step_in_order(db: Session) -> None:  # noqa: F811
    # Given the whole chain: approved request, awarded RFQ, order, receipt, invoice and payment
    _full_chain(db)

    # When the buyer opens the Tracker tab of the request
    got = _tree(db, "R-F1")
    assert got.status_code == 200, got.text
    tree = got.json()

    # Then the existing tree is unchanged, and the steps are the chain in order, each with its documents
    (root,) = tree["roots"]
    assert _shape(root) == ("R-F1", [("RFQ-F1", [("PO-F1", [])])])
    assert [(step["key"], step["label"]) for step in tree["steps"]] == [
        ("request", "Requisition"), ("approval", "Approval"), ("rfq", "RFQ"), ("po", "Purchase orders"),
        ("goods_receipt", "Receipts"), ("invoice", "Invoices"), ("payment", "Payment"),
    ]  # fmt: skip
    steps = _steps(tree)
    assert [d["number"] for d in steps["request"]] == ["R-F1"]
    (approval,) = steps["approval"]
    assert approval["who"] == "Asha Approver" and approval["status"] == "Approved"
    assert approval["date"].startswith("2026-12-02") and approval["rule_code"] == "REQ-TRK"
    assert approval["rule_label"] == "REQ-TRK v1 (Above ₹15,000 up to ₹1,00,000)"
    assert [d["number"] for d in steps["rfq"]] == ["RFQ-F1"]
    (order,) = steps["po"]
    assert order["number"] == "PO-F1" and order["label"] == "Bravo Supplies"
    (receipt,) = steps["goods_receipt"]
    assert receipt["number"] == "GRN-F1" and receipt["po_no"] == "PO-F1"
    assert receipt["date"].startswith("2026-12-10") and receipt["quantity_accepted"] == "10"
    (invoice,) = steps["invoice"]
    assert invoice["number"] == "INV-F1" and invoice["status"] == "Paid" and invoice["amount"] == "1180.00"
    assert invoice["po_no"] == "PO-F1" and invoice["date"].startswith("2026-12-05")
    (payment,) = steps["payment"]
    assert payment["number"] == "PAY-F1" and payment["run_no"] == "RUN-F1" and payment["status"] == "Paid"
    assert payment["amount"] == "1180.00" and payment["payment_reference"] == "UTR-PAY-F1"
    assert payment["date"].startswith("2026-12-20")

    # and the same chain is read from the order, as its own page's Tracker tab would ask
    from_order = _steps(_tree(db, "PO-F1").json())
    assert [d["number"] for d in from_order["payment"]] == ["PAY-F1"]


def test_a_system_made_request_shows_no_approval_needed(db: Session) -> None:  # noqa: F811
    # Given a request the system made and approved at once, with no approval step at all
    _request(db, "R-SYS", [("A", "1", None, "C1")], status="approved")
    db.execute(
        text(
            "update request set approval_round = 1, decision_reason = "
            "'No approval needed: made by the system from a stock check.', decided_at = '2026-12-03' where no = 'R-SYS'"
        )
    )
    _order(db, "PO-SYS", "S1", {"R-SYS": 1}, "sent", contract="K-ACTIVE")
    db.commit()
    assert db.execute(text("select count(*) from approval_step where request_no = 'R-SYS'")).scalar_one() == 0

    # When the buyer opens its Tracker tab
    (approval,) = _steps(_tree(db, "R-SYS").json())["approval"]

    # Then the approval step says, in the decision's own words, that nobody had to approve it
    assert approval["status"] == "No approval needed: made by the system from a stock check"
    assert "No approval needed: made by the system" in approval["status"]
    assert approval["who"] == "System" and approval["date"].startswith("2026-12-03")


def test_a_request_number_of_another_company_is_refused(db: Session) -> None:  # noqa: F811
    # Given a request with a distinctive number in another company, and no such request in this one
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as theirs:
            theirs.execute(text("insert into location (code, name) values ('LOCB', 'Elsewhere')"))
            theirs.execute(
                text(
                    "insert into request (no, ship_to_location, type, channel, status, justification) "
                    "values ('R-OTHER-1', 'LOCB', 'goods', 'form', 'draft', 'their private words')"
                )
            )
            theirs.commit()

        # When this company's buyer asks for that number's tracker
        got = _tree(db, "R-OTHER-1", "Buyer")

        # Then it is refused as not found here, and nothing of the other company comes back
        assert got.status_code == 404
        assert "their private words" not in got.text and "R-OTHER-1" not in got.text
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)
