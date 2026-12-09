"""The Requests to buy list says in one line how a request's lines are bought (before approval, the route the rule would
give them), and every trail after the order reads goods received, quality check and accepted into stock from the
receipts, the inspection and the returns."""

from dataclasses import replace
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixture
from test_receiving import TODAY, _receive, _sent, store  # noqa: F401 - fixtures
from test_request_page import _buyer
from test_sourcing import Outbox, _price, _request, db, outbox  # noqa: F401 - fixtures

from p2p.main import app
from p2p.receiving import goods
from p2p.receiving.goods import Decision
from p2p.receiving.quality_steps import LineCheck, for_requests, steps
from p2p.requests.buying_list import asked_by, kind_of, route_words

D = Decimal
client = TestClient(app)


# ---- the route line --------------------------------------------------------------------------------------------


def test_the_route_line_counts_lines_by_way_of_buying_and_names_the_rfqs_only_when_lines_share_them() -> None:
    assert route_words(["contract", "contract", *["rfq"] * 13], 5) == "2 contract · 13 by RFQ (5 RFQs)"
    assert route_words(["rfq"], 1) == "1 by RFQ"
    assert route_words(["rfq", "rfq", "manual", "open"], 1) == "2 by RFQ (1 RFQ) · 1 buyer to source · 1 not routed"
    assert route_words(["reorder", "single_source"], 0) == "1 direct · 1 single source"
    assert [kind_of("best_vendor", "direct"), kind_of(None, "contract"), kind_of("reorder", "manual")] == [
        "reorder",
        "contract",
        "manual",
    ]
    # who asked: the MRP release, the automatic reorder run, else the screen names the person
    assert asked_by({"source_ref": "x"}, True) == "MRP release"
    assert asked_by({"source_ref": "replenishment:2026-11-06", "requester_name": None}, False) == "Automatic reorder"
    assert asked_by({"source_ref": "replenishment:2026-11-06", "requester_name": "Asha"}, False) is None


def test_the_list_previews_the_route_before_approval_and_shows_the_stored_one_after(db: Session) -> None:  # noqa: F811
    # given a request waiting for approval: bearings under contract, seals nobody has a price for
    headers = _buyer(db)
    _price(db, "S1", "A", "100")
    no = _request(db, "R-MIX", [("A", "1", None, "C1"), ("B", "5", None, "C1")], status="submitted")
    db.execute(text("update request_line set est_price = 1000 where request_no = :n"), {"n": no})
    db.commit()

    def row() -> dict[str, str]:
        listed = client.get("/api/requisitions?buying=true", headers=headers)
        assert listed.status_code == 200, listed.text
        return next(r for r in listed.json() if r["id"] == no)  # type: ignore[no-any-return]

    # when the buyer lists it, the route is what the rule would give it, and it waits for its approver
    assert row()["route_words"] == "will be: 1 contract · 1 by RFQ"
    assert row()["asked_by"] is None  # a person's request: the screen shows their name
    assert row()["next_step"] == "Waiting for approval"

    # when it is approved and sourced, the line reads the stored decisions and the RFQ waits to be sent
    db.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
    db.commit()
    assert client.post(f"/api/requisitions/{no}/source", headers=headers).status_code == 200
    assert row()["route_words"] == "1 contract · 1 by RFQ"
    assert row()["next_step"] == "Send 1 RFQ"
    # and the buyer's columns: the lines' quantities in line order, the RFQ waiting to be sent, no order yet
    listed: Any = row()
    assert [q["qty"] for q in listed["line_quantities"]] == ["1", "5"]
    assert "requester_name" in listed
    assert (listed["quotes"]["draft"], listed["quotes"]["in"], listed["quotes"]["ready"]) == (1, 0, 0)
    assert listed["orders"] == []


# ---- the quality steps -----------------------------------------------------------------------------------------


def _line(ordered: str, uom: str = "KGS", returned_to: str | None = None, **qty: str) -> LineCheck:
    """An order line with what came in: received, waiting, passed, rejected and accepted."""
    line = LineCheck("PO-1", 1, uom, D(ordered), returned_to=returned_to, return_sent=True)
    return replace(line, **{k: D(v) for k, v in qty.items()})


def test_nothing_received_leaves_every_step_not_started() -> None:
    shown = steps([_line(ordered="40")])
    assert [shown[k] for k in ("received", "quality", "stock")] == [{"done": False, "lines": ["Not started"]}] * 3
    assert steps([])["quality"]["lines"] == ["Not started"]


def test_all_received_and_accepted_finishes_all_three_steps() -> None:
    shown = steps([_line(ordered="40", received="40", passed="40", accepted="40")])
    assert shown["received"] == {"done": True, "lines": ["40 of 40 kg received"]}
    assert shown["quality"] == {"done": True, "lines": ["Accepted 40 kg"]}
    assert shown["stock"] == {"done": True, "lines": ["40 of 40 kg accepted"]}


def test_a_rejected_part_keeps_the_line_open_until_the_accepted_quantity_covers_the_order() -> None:
    no_return = steps([_line(ordered="40", received="22", passed="20", rejected="2", accepted="20")])
    assert no_return["quality"] == {"done": False, "lines": ["Accepted 20 kg · rejected 2 kg"]}
    assert no_return["stock"] == {"done": False, "lines": ["20 of 40 kg accepted · 20 to come"]}
    # everything ordered has come in, but 2 went back: received is done, stock is not
    returned = steps(
        [_line(ordered="40", received="40", passed="38", rejected="2", accepted="38", returned_to="Vantara")]
    )
    assert returned["received"]["done"] is True
    assert returned["quality"] == {"done": True, "lines": ["Accepted 38 kg", "Rejected 2 kg · returned to Vantara"]}
    assert returned["stock"] == {"done": False, "lines": ["38 of 40 kg accepted · 2 to come"]}


def test_goods_waiting_for_inspection_hold_the_quality_check() -> None:
    shown = steps([_line(ordered="22", received="22", waiting="22")])
    assert shown["received"]["done"] is True
    assert shown["quality"] == {"done": False, "lines": ["Waiting for inspection: 22 kg"]}
    assert shown["stock"] == {"done": False, "lines": ["0 of 22 kg accepted · 22 to come"]}
    # two units: counted per unit, and the lines done in full
    two = steps([_line(ordered="10", received="10", passed="10", accepted="10"), _line(ordered="5", uom="NOS")])
    assert two["stock"]["lines"] == ["1 of 2 lines accepted in full"]


def test_the_steps_read_the_receipts_the_inspection_and_the_return(store: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order of 10 bearings from Alpha, 4 rejected at the gate and sent back with the delivery
    po_no, logins = _sent(store)
    _receive(store, po_no, "10", rejected="4", reason="Cracked housings")
    store.commit()

    (line,) = for_requests(store, ["R-A-10"])
    assert (line.received, line.passed, line.rejected, line.accepted, line.waiting) == (D(10), D(6), D(4), D(6), D(0))
    shown = steps([line])
    assert shown["quality"]["lines"] == ["Accepted 6 pcs", "Rejected 4 pcs · returned to Alpha"]
    assert shown["stock"] == {"done": False, "lines": ["6 of 10 pcs accepted · 4 to come"]}
    assert shown["receipts"] == list(line.receipts) and len(line.receipts) == 1

    # given seals that need inspection, received and not yet inspected
    store.execute(text("update item set inspection_required = true where code = 'B'"))
    store.commit()
    seals, _ = _sent(store, item="B", logins=logins)
    done = _receive(store, seals, "10")
    store.commit()
    assert steps(for_requests(store, ["R-B-10"]))["quality"]["lines"] == ["Waiting for inspection: 10 pcs"]

    # when they are inspected, the quality check is done and all ten are in stock
    goods.inspect(store, done.no, [Decision(1, D("10"), D("0"))], logins["director"], as_of=TODAY)
    store.commit()
    checked = steps(for_requests(store, ["R-B-10"]))
    assert checked["quality"] == {"done": True, "lines": ["Accepted 10 pcs"]}
    assert checked["stock"]["done"] is True
