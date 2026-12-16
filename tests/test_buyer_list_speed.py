"""The buyer's lists load without doing work nobody sees: the menu badges are counted, not read from three full lists;
an awarded RFQ is not compared again; the top bar asks for the places without their stock."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _logins, _sent_rfq, _three_quotes, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.orders import quotes
from p2p.platform import sod
from p2p.requests import buying_list
from p2p.sourcing import route as buying_route
from p2p.sourcing import service as sourcing

client = TestClient(app)


def test_the_buyer_menu_counts_are_the_sizes_of_the_lists_with_a_request_to_source_and_a_quotation_to_award(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a quotation request whose three suppliers have all quoted, and another approved request nobody has sourced
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    _request(shop, "R-2", [("A", "3", None, "C1")])

    # When the buyer's menu badges are read
    counts = client.get("/api/buyer-menu-counts", headers=buyer).json()

    # Then each is the size of the list behind it
    rfqs = client.get("/api/rfqs", headers=buyer).json()
    ready = [r["id"] for r in rfqs if r["ready_to_award"]]
    assert ready == [rfq] and counts["ready_to_award"] == 1
    to_source = client.get("/api/requisitions?buying=true", headers=buyer).json()
    assert counts["to_source"] == len([r for r in to_source if r["stage"] == "sourcing"]) >= 1
    orders = client.get("/api/purchase-orders", headers=buyer).json()
    assert counts["late"] == len([o for o in orders if o["delivery"]["overdue"] or o["delivery"]["delayed"]])


def test_an_awarded_quotation_request_lists_what_it_was_awarded_for_without_comparing_its_quotes_again(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a quotation request awarded to its recommended supplier
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), as_of=TODAY)
    name = shop.execute(text("select coalesce(trade_name, legal_name) from supplier where code = 'S1'")).scalar_one()

    # When the list is read and a comparison would fail the test
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("an awarded request's quotes were compared again")

    monkeypatch.setattr(quotes, "comparison_as_shown", refuse)
    listed = next(r for r in client.get("/api/rfqs", headers=buyer).json() if r["id"] == rfq)

    # Then it shows the supplier and the value the award stored: 5 pieces at the net price of 180
    assert listed["status"] == "awarded"
    assert listed["best_quote"] == {"supplier": name, "total": "900.00"}


def test_a_split_award_lists_everything_awarded_not_only_the_larger_supplier(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a quotation request awarded to S1 (900.00) and, on the same line, a smaller part awarded to S2 (3 at 100)
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), as_of=TODAY)
    shop.execute(
        text(
            "insert into award (rfq_no, rfq_line_no, supplier_code, quote_no, qty, price, status) "
            "select :r, 1, 'S2', no, 3, 100, 'approved' from quote where rfq_no = :r and supplier_code = 'S2' limit 1"
        ),
        {"r": rfq},
    )
    shop.commit()
    name = shop.execute(text("select coalesce(trade_name, legal_name) from supplier where code = 'S1'")).scalar_one()

    # when the list and the page are read
    listed = next(r for r in client.get("/api/rfqs", headers=buyer).json() if r["id"] == rfq)
    page = client.get(f"/api/rfqs/{rfq}", headers=buyer).json()

    # then both show the value of the whole award, the larger supplier's name with the count of the others
    assert listed["best_quote"] == page["best_quote"] == {"supplier": f"{name} and 1 more", "total": "1200.00"}


def test_the_places_come_without_their_stock_when_the_top_bar_asks_for_only_the_places(
    shop: Session,
) -> None:
    # Given a signed-in buyer
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")

    # When the places are read the two ways
    full = client.get("/api/masters/locations", headers=buyer).json()
    light = client.get("/api/masters/locations?stock=false", headers=buyer).json()

    # Then the light list names the same places and leaves the stock figures out
    assert [p["code"] for p in light] == [p["code"] for p in full] != []
    assert all("items" in p and "on_hand_usably" in p for p in full)
    assert not any("items" in p or "on_hand_usably" in p for p in light)


def _bought(db: Session, item: str, supplier: str, price: str) -> None:
    """An order placed 17 days ago and five on-time deliveries of it: a safe reorder's history."""
    placed = datetime.combine(TODAY - timedelta(days=17), time(10), tzinfo=IST)
    promised = placed.date() + timedelta(days=2)
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, created_at) "
            "values ('PO-OLD-1', :s, 'WH-BLR', 'received', :at)"
        ),
        {"s": supplier, "at": placed},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "unit_price, gst_rate, taxable, promised_date, source, status) "
            "values ('PO-OLD-1', 1, 'OLD', 1, :i, 'old order', 100, 'NOS', :p, 18, 0, :promised, 'award', 'received')"
        ),
        {"i": item, "p": price, "promised": promised},
    )
    for n in range(5):
        arrived = datetime.combine(promised, time(11), tzinfo=IST)
        db.execute(
            text(
                "insert into goods_receipt (no, po_no, location_code, gate_entry_at, received_by, posted_by) "
                "values (:g, 'PO-OLD-1', 'WH-BLR', :at, 'U1', 'U1')"
            ),
            {"g": f"PO-OLD-1-GR{n}", "at": arrived},
        )
        db.execute(
            text(
                "insert into gr_line (gr_no, po_no, po_line_no, qty_received, qty_accepted, qty_rejected) "
                "values (:g, 'PO-OLD-1', 1, 10, 10, 0)"
            ),
            {"g": f"PO-OLD-1-GR{n}"},
        )
    db.commit()


def _route_world(db: Session) -> None:
    """Prices and history so each route is taken: A on contract, B a safe reorder and (emergency) a direct buy,
    D single-sourced, R and a free-text line to quotation."""
    _price(db, "S1", "A", "100")
    _price(db, "S2", "B", "38", contract=None)
    _price(db, "S3", "D", "50", contract=None)
    _bought(db, "B", "S2", "38")
    buying_route.mark_single_source(db, sod.user(1), "D", "S3", "only they make it")


def _route_set(db: Session, prefix: str) -> list[dict[str, Any]]:
    """Six approved requests, one per route; the heads `buying_list.summaries` is called with."""
    specs: list[tuple[list[tuple[str | None, str, str | None, str]], bool]] = [
        ([("A", "10", None, "C1")], False),
        ([("B", "10", None, "C1")], False),
        ([("D", "10", None, "C2")], False),
        ([("R", "10", None, "C3")], False),
        ([(None, "2", "Thing", "C1")], False),
        ([("B", "5", None, "C1")], True),
    ]
    heads: list[dict[str, Any]] = []
    for i, (lines, emergency) in enumerate(specs, start=1):
        no = f"{prefix}-{i}"
        _request(db, no, lines)
        if emergency:
            db.execute(text("update request set priority = 'emergency' where no = :n"), {"n": no})
            db.commit()
        heads.append(
            {
                "no": no,
                "status": "approved",
                "waiting_for": None,
                "priority": "emergency" if emergency else "normal",
                "source_ref": None,
                "requester_name": "Req",
            }
        )
    return heads


def _count_summaries(db: Session, heads: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    engine = db.get_bind()
    n = [0]

    def tally(*args: object) -> None:
        n[0] += 1

    event.listen(engine, "before_cursor_execute", tally)
    try:
        out = buying_list.summaries(db, heads, TODAY, routes=True)
        return n[0], out
    finally:
        event.remove(engine, "before_cursor_execute", tally)


def test_the_buying_list_is_byte_for_byte_the_same_batched_as_read_line_by_line(
    shop: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given approved requests whose lines preview to every route (contract, reorder, single source, emergency, RFQ)
    _route_world(shop)
    _route_set(shop, "M-A")
    _route_set(shop, "M-B")
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")

    # When the buyer's list is read with the batched preview and then with the preview reading line by line
    batched = client.get("/api/requisitions?buying=true", headers=buyer)
    assert batched.status_code == 200, batched.text
    monkeypatch.setattr(buying_route.Router, "preload", lambda self, lines: None)
    line_by_line = client.get("/api/requisitions?buying=true", headers=buyer)
    assert line_by_line.status_code == 200, line_by_line.text

    # Then the two responses are byte for byte the same, and the preview really decided every kind
    words = {row["route_words"] for row in batched.json() if row.get("route_words")}
    assert {"will be: 1 contract", "will be: 1 direct", "will be: 1 single source", "will be: 1 by RFQ"} <= words
    assert any("emergency" in w for w in words), words
    assert line_by_line.text == batched.text


def test_the_preview_reads_each_kind_once_whatever_the_number_of_lines(
    shop: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given the same six previewed lines, then twelve of them (the same items, categories and place again)
    _route_world(shop)
    six = _route_set(shop, "M-A")
    twelve = six + _route_set(shop, "M-B")

    # When the summaries are built batched for both sizes, and line by line for the larger one
    batched_six, _ = _count_summaries(shop, six)
    batched_twelve, batched_out = _count_summaries(shop, twelve)
    monkeypatch.setattr(buying_route.Router, "preload", lambda self, lines: None)
    line_by_line_twelve, plain_out = _count_summaries(shop, twelve)

    # Then the batched count does not grow with the lines, the line-by-line one does, and both decide the same
    assert batched_twelve <= batched_six + 4, (batched_six, batched_twelve)
    assert line_by_line_twelve > batched_twelve + 10, (line_by_line_twelve, batched_twelve)
    assert plain_out == batched_out


def test_a_price_record_without_a_price_is_left_out_the_same_batched_and_line_by_line(
    shop: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given the route world, plus a contract price record for A and a price-list record for B with no price on them
    _route_world(shop)
    _price(shop, "S2", "A", "1")
    _price(shop, "S1", "B", "1", contract=None)
    shop.execute(
        text("update price_record set price = null where (supplier_code, item_code) in (('S2', 'A'), ('S1', 'B'))")
    )
    shop.commit()
    _route_set(shop, "M-N")
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")

    # When the buyer's list is read batched and line by line
    batched = client.get("/api/requisitions?buying=true", headers=buyer)
    monkeypatch.setattr(buying_route.Router, "preload", lambda self, lines: None)
    line_by_line = client.get("/api/requisitions?buying=true", headers=buyer)

    # Then neither fails on the empty price, they are the same, and only priced records count either way
    assert batched.status_code == 200, batched.text
    assert line_by_line.status_code == 200, line_by_line.text
    assert line_by_line.text == batched.text
    plain = sourcing.contract_options(shop, "A", "NOS", TODAY, "WH-BLR")
    assert [(o.supplier_code, o.price) for o in plain] == [("S1", Decimal("100"))]
    batch = buying_route.load_batch(shop, [{"item_code": "A"}, {"item_code": "B"}], TODAY)
    assert [(o.supplier_code, o.price) for o in batch.contract_options("A", "NOS", "WH-BLR")] == [
        ("S1", Decimal("100"))
    ]
    assert batch.on_file_price("S1", "B", "NOS", Decimal("10"), "WH-BLR") is None
    assert buying_route.Router(shop, TODAY).price_on_file("S1", "B", "NOS", Decimal("10"), "WH-BLR") is None


def test_contracts_that_apply_elsewhere_are_named_in_the_same_order_batched_and_line_by_line(shop: Session) -> None:
    # Given two contract prices for A that apply only at another place, codes that sort differently by locale
    shop.execute(text("insert into location (code, name, is_stock_location) values ('WH-PUN', 'Pune store', true)"))
    shop.execute(
        text(
            "insert into contract (code, supplier_code, type, valid_from, valid_to, status) values "
            "('K-b', 'S2', 'rate_contract', '2026-01-01', '2026-12-31', 'active'), "
            "('K-C', 'S3', 'rate_contract', '2026-01-01', '2026-12-31', 'active')"
        )
    )
    shop.commit()
    _price(shop, "S2", "A", "90", contract="K-b")
    _price(shop, "S3", "A", "95", contract="K-C")
    shop.execute(text("update price_record set location_code = 'WH-PUN' where contract_code in ('K-b', 'K-C')"))
    shop.commit()

    # When the contracts that apply somewhere else are named for Bengaluru, batched and line by line
    batched = buying_route.load_batch(shop, [{"item_code": "A"}], TODAY).scoped_out(shop, "A", "NOS", "WH-BLR")
    plain = sourcing.scoped_out(shop, "A", "NOS", TODAY, "WH-BLR")

    # Then both name both, in the same order
    assert len(plain) == 2 and plain == batched
