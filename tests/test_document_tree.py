"""The Tracker tab: the documents of one buying case as a tree of requests, quotation requests and orders, in words.

The tree reads the order trace (`trace.chain`); these tests build the cases with plain rows, ask the API as different
people and check the shape: who is a root, what sits under what, which document is the page's own, and that no amount
and no link the reader may not open leaves the server.
"""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, _request, db  # noqa: F401 - the same small company

from p2p.main import app
from p2p.platform import users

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


def test_the_tree_never_carries_an_amount_and_unreadable_documents_have_no_link(db: Session) -> None:  # noqa: F811
    # Given the paid case
    _two_rfqs_and_a_contract_order(db)

    # When a buyer opens the request, and finance (who may open orders and invoices, not requests) opens the paid order
    buyer = _tree(db, "R-T1", "Buyer")
    finance = _tree(db, "PO-T1", "Finance")

    # Then no money field is in what the server sends; the invoice and the payment are words on the order
    for got in (buyer, finance):
        assert got.status_code == 200, got.text
        assert not {"amount", "total", "price", "value"} & set(_keys(got.json()))
        assert _nodes(got.json())["PO-T1"]["status"] == "Goods received · Paid"
    # and finance sees the request and the quotation requests as names only, the orders as links
    seen = _nodes(finance.json())
    assert [seen[no]["href"] for no in ("R-T1", "RFQ-T1", "RFQ-T2")] == [None, None, None]
    assert seen["PO-T1"]["href"] == "#/purchase-orders/PO-T1" and seen["PO-T1"]["current"] is True

    # and a person who may not open the document is told it does not exist
    assert _tree(db, "R-T1", "Finance").status_code == 404
    assert _tree(db, "R-T1", "Requester").status_code == 404
    assert _tree(db, "NOPE", "Buyer").status_code == 404


def _keys(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [*value, *(k for v in value.values() for k in _keys(v))]
    return [k for v in value for k in _keys(v)] if isinstance(value, list) else []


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
