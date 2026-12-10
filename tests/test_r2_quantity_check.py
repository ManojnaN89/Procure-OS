"""The quantity check counts only free supply: stock not set aside, and requests and orders for the same need or that look
like a repeat. Supply for another production order is never counted or mentioned (11 Dec)."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_duplicates import _make, _po
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture

from p2p.main import app
from p2p.platform import users
from p2p.requests import duplicates

client = TestClient(app)
D = Decimal
TODAY = date(2026, 11, 6)


def _need(db: Session, mr_no: str, qty: str, *, reserved: str = "0") -> int:
    """A material request for one production order, asking for `qty` of item A at WH-BLR. Returns its line id."""
    imp = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) values ('t', '{}', 1, 0, 0) returning id"
        )
    ).scalar_one()
    req = db.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, item_code, qty, unit, base_qty, need_by, "
            "location_code, import_id) values ('production_order', :o, 'A', 'A', :q, 'NOS', :q, :d, 'WH-BLR', :i) returning id"
        ),
        {"o": f"MO-{mr_no}", "q": qty, "d": TODAY, "i": imp},
    ).scalar_one()
    db.execute(
        text("insert into material_request (no, order_no, location_code, need_by) values (:m, :o, 'WH-BLR', :d)"),
        {"m": mr_no, "o": f"MO-{mr_no}", "d": TODAY},
    )
    line = db.execute(
        text(
            "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, need_qty, "
            "reserved_qty, need_by) values (:m, 1, :r, 'A', 'WH-BLR', 'NOS', :q, :res, :d) returning id"
        ),
        {"m": mr_no, "r": req, "q": qty, "res": reserved, "d": TODAY},
    ).scalar_one()
    db.commit()
    return int(line)


def _buys(db: Session, mr_line: int, request_no: str, qty: str) -> None:
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :r, 1, :q)"),
        {"l": mr_line, "r": request_no, "q": qty},
    )
    db.commit()


def _ordered_for(db: Session, po_no: str, request_no: str, qty: str, status: str = "sent") -> None:
    """An order whose only line was bought for line 1 of the request (which is then no longer open)."""
    _po(db, po_no, status, qty, "0")
    db.execute(
        text("update po_line set request_no = :r, request_line_no = 1 where po_no = :p"), {"r": request_no, "p": po_no}
    )
    db.execute(text("update request_line set status = 'ordered' where request_no = :r"), {"r": request_no})
    db.commit()


def _on_hand(db: Session, qty: str) -> None:
    db.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, unit_cost, as_of) values ('A', 'WH-BLR', :q, 10, '2026-01-01')"
        ),
        {"q": qty},
    )
    db.commit()


def test_two_production_orders_for_the_same_item_never_cover_each_other(db: Session) -> None:  # noqa: F811
    first = _make(db, "R-1", qty="100", status="approved")
    second = _make(db, "R-2", qty="200", status="draft")
    _buys(db, _need(db, "MR-1", "100"), first, "100")
    _buys(db, _need(db, "MR-2", "200"), second, "200")

    (c,) = duplicates.line_checks(db, second)
    (other,) = duplicates.line_checks(db, first)

    assert c.warning is None and c.counted == []
    assert (c.open_requests, c.open_po_balance, c.inbound) == (D(0), D(0), D(0))
    assert c.suggested_net_qty == D("200") and other.suggested_net_qty == D("100") and other.warning is None


def test_an_order_for_another_need_is_not_counted_even_when_it_is_on_the_way(db: Session) -> None:  # noqa: F811
    first = _make(db, "R-1", qty="100", status="approved")
    _buys(db, _need(db, "MR-1", "100"), first, "100")
    _ordered_for(db, "PO-1", first, "100")
    second = _make(db, "R-2", qty="200", status="draft")
    _buys(db, _need(db, "MR-2", "200"), second, "200")

    (c,) = duplicates.line_checks(db, second)

    assert c.warning is None and c.inbound == D(0) and c.suggested_net_qty == D("200")


def test_an_order_for_the_same_need_is_counted_and_named(db: Session) -> None:  # noqa: F811
    first = _make(db, "R-1", qty="60", status="approved")
    mr_line = _need(db, "MR-1", "100")
    _buys(db, mr_line, first, "60")
    _ordered_for(db, "PO-1", first, "60")
    second = _make(db, "R-2", qty="100", status="draft")  # a second request for the same production order
    _buys(db, mr_line, second, "100")

    (c,) = duplicates.line_checks(db, second)

    assert c.inbound == D("60") and c.suggested_net_qty == D("40")
    assert c.warning is not None and "PO-1" in c.warning and "60" in c.warning
    assert [(x["kind"], x["ref"], x["why"]) for x in c.counted] == [("order", "PO-1", "same need")]


def test_a_request_for_the_same_need_counts_and_the_one_being_checked_never_counts_itself(db: Session) -> None:  # noqa: F811
    mr_line = _need(db, "MR-1", "100")
    first = _make(db, "R-1", qty="30", status="approved")
    second = _make(db, "R-2", qty="100", status="draft")
    _buys(db, mr_line, first, "30")
    _buys(db, mr_line, second, "100")

    (c,) = duplicates.line_checks(db, second)

    assert (c.open_requests, c.suggested_net_qty) == (D("30"), D("70"))
    assert [x["ref"] for x in c.counted] == ["R-1"]  # not R-2


def test_a_typed_request_close_in_time_is_a_possible_repeat_not_covered(db: Session) -> None:  # noqa: F811
    _make(db, "R-1", qty="10", need="2026-11-20", status="approved")
    later = _make(db, "R-2", qty="10", need="2026-12-01", status="draft")  # 11 days apart, window 14

    (c,) = duplicates.line_checks(db, later)

    assert c.open_requests == D("10") and c.suggested_net_qty == D("0")
    assert c.warning is not None and "Possible repeat of R-1" in c.warning
    assert c.warning.startswith("Possible repeat of R-1 (10 ")  # a repeat is not "covered"


def test_a_typed_request_outside_the_window_is_quiet(db: Session) -> None:  # noqa: F811
    _make(db, "R-1", qty="10", need="2026-11-20", status="approved")
    later = _make(db, "R-2", qty="10", need="2026-12-05", status="draft")  # 15 days apart, window 14

    (c,) = duplicates.line_checks(db, later)

    assert c.warning is None and c.open_requests == D(0) and c.suggested_net_qty == D("10")


def test_a_typed_request_in_the_window_is_a_possible_repeat_of_a_line_bought_for_a_production_order(
    db: Session,
) -> None:  # noqa: F811
    _make(db, "R-1", qty="10", status="approved")  # typed by a person
    for_order = _make(db, "R-2", qty="10", status="draft")
    _buys(db, _need(db, "MR-2", "10"), for_order, "10")

    (c,) = duplicates.line_checks(db, for_order)

    assert c.warning is not None and c.warning.startswith("Possible repeat of R-1")
    assert [d.other_request for d in duplicates.find_duplicates(db, for_order)] == [
        "R-1"
    ]  # the same answer as the gate


def test_requests_created_far_apart_are_no_repeat_even_when_the_need_dates_are_close(db: Session) -> None:  # noqa: F811
    _make(db, "R-1", need="2026-11-20", days_ago=20, status="approved")
    later = _make(db, "R-2", need="2026-11-25", status="draft")

    assert duplicates.find_duplicates(db, later) == []
    assert duplicates.line_checks(db, later)[0].warning is None


def test_an_order_from_a_typed_request_follows_the_same_repeat_rule(db: Session) -> None:  # noqa: F811
    old = _make(db, "R-1", qty="10", need="2026-09-01", status="approved")
    _ordered_for(db, "PO-1", old, "10")
    later = _make(db, "R-2", qty="10", need="2026-11-20", status="draft")

    assert duplicates.line_checks(db, later)[0].warning is None  # needed months before
    db.execute(text("update request set need_by = '2026-11-15' where no = 'R-1'"))
    db.execute(text("update request_line set need_by = '2026-11-15' where request_no = 'R-1'"))
    db.execute(text("update request_line set status = 'ordered' where request_no = 'R-1'"))
    db.commit()
    (c,) = duplicates.line_checks(db, later)
    assert c.warning is not None and c.warning.startswith("Possible repeat of PO-1") and c.inbound == D("10")


def test_an_order_bought_for_no_request_counts_as_free_supply(db: Session) -> None:  # noqa: F811
    _po(db, "PO-1", "sent", "4", "0")
    no = _make(db, "R-1", qty="10", status="draft")

    (c,) = duplicates.line_checks(db, no)

    assert c.inbound == D("4") and c.suggested_net_qty == D("6") and c.counted[0]["ref"] == "PO-1"


def test_free_stock_counts_and_stock_set_aside_for_another_need_does_not(db: Session) -> None:  # noqa: F811
    _on_hand(db, "10")
    _need(db, "MR-9", "8", reserved="8")  # 8 of the 10 are set aside for another production order
    no = _make(db, "R-1", qty="10", status="draft")

    (c,) = duplicates.line_checks(db, no)

    assert (c.on_hand, c.free_stock, c.suggested_net_qty) == (D("10"), D("2"), D("8"))
    assert c.warning is not None and c.counted[0]["text"].startswith("2 ") and "free stock" in c.warning


def test_stock_all_set_aside_leaves_the_line_quiet_and_free_stock_covers_the_line(db: Session) -> None:  # noqa: F811
    _on_hand(db, "7")
    reserved = _need(db, "MR-9", "7", reserved="7")
    no = _make(db, "R-1", qty="10", status="draft")

    (c,) = duplicates.line_checks(db, no)

    assert c.free_stock == D(0) and c.warning is None and c.suggested_net_qty == D("10")
    db.execute(text("update material_request_line set reserved_qty = 0 where id = :i"), {"i": reserved})
    db.commit()
    (c,) = duplicates.line_checks(db, no)
    assert c.free_stock == D("7") and c.suggested_net_qty == D("3")


def test_the_requisition_page_carries_the_warning_and_what_was_counted_and_is_quiet_otherwise(db: Session) -> None:  # noqa: F811
    slug, sfx = db.info["slug"], db.info["sfx"]
    buyer = users.create_user(slug, f"b{sfx}@x.example", PASSWORD, "Buyer", "Buyer")
    h = _headers(slug, buyer, "Buyer")
    _make(db, "R-1", qty="10", need="2026-11-20", status="approved")
    later = _make(db, "R-2", qty="10", need="2026-11-25", status="draft")
    far = _make(db, "R-3", qty="10", need="2027-03-01", status="draft")

    (line,) = client.get(f"/api/requisitions/{later}", headers=h).json()["checks"]["lines"]
    assert line["warning"].startswith("Possible repeat of R-1")
    assert line["counted"][0]["ref"] == "R-1" and line["counted"][0]["qty"] == "10" and line["free_stock"] == "0"
    (quiet,) = client.get(f"/api/requisitions/{far}", headers=h).json()["checks"]["lines"]
    assert quiet["warning"] is None and quiet["counted"] == [] and quiet["suggested_net_qty"] == "10"


def test_a_line_for_a_net_mrp_requirement_takes_no_free_stock(db: Session) -> None:  # noqa: F811
    _on_hand(db, "7")
    mr_line = _need(db, "MR-1", "10")
    db.execute(text("update material_requirement set basis = 'net'"))
    no = _make(db, "R-1", qty="10", status="draft")
    _buys(db, mr_line, no, "10")

    (c,) = duplicates.line_checks(db, no)

    assert c.on_hand == D("7") and c.free_stock == D(0) and c.warning is None and c.suggested_net_qty == D("10")


# ---- orders bought for no request, stock rules, units, places and finished orders -------------------


def _free_order(
    db: Session, po_no: str, qty: str, need_by: str | None, *, status: str = "sent", loc: str = "WH-BLR"
) -> None:
    """An order whose line has no request at all (request_no NULL) and the given need date."""
    _po(db, po_no, status, qty, "0")
    db.execute(
        text("update po_line set request_no = null, request_line_no = null, need_by = :d where po_no = :p"),
        {"d": need_by, "p": po_no},
    )
    db.execute(text("update po set ship_to_location = :l where no = :p"), {"l": loc, "p": po_no})
    db.commit()


def test_an_order_with_no_request_counts_only_within_the_window_of_its_need_date(db: Session) -> None:  # noqa: F811
    no = _make(db, "R-1", qty="10", need="2026-11-20", status="draft")
    _free_order(db, "PO-1", "4", "2026-11-25")
    _free_order(db, "PO-2", "6", "2027-03-01")  # needed months later: for something else

    (c,) = duplicates.line_checks(db, no)

    assert [x["ref"] for x in c.counted] == ["PO-1"] and c.inbound == D("4") and c.suggested_net_qty == D("6")
    assert c.counted[0]["why"] == "free"


def test_an_order_with_no_request_and_no_need_date_counts(db: Session) -> None:  # noqa: F811
    no = _make(db, "R-1", qty="10", status="draft")
    _free_order(db, "PO-1", "4", None)

    assert duplicates.line_checks(db, no)[0].inbound == D("4")


def test_orders_and_stock_at_another_place_are_ignored(db: Session) -> None:  # noqa: F811
    db.execute(text("insert into location (code, name, is_stock_location) values ('WH-OTH', 'Other store', true)"))
    db.commit()
    _free_order(db, "PO-1", "4", None, loc="WH-OTH")
    db.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, unit_cost, as_of) values ('A', 'WH-OTH', 9, 10, '2026-01-01')"
        )
    )
    db.commit()
    no = _make(db, "R-1", qty="10", status="draft")

    (c,) = duplicates.line_checks(db, no)

    assert c.warning is None and c.on_hand == D(0) and c.suggested_net_qty == D("10")


def test_a_cancelled_or_closed_order_is_ignored(db: Session) -> None:  # noqa: F811
    no = _make(db, "R-1", qty="10", status="draft")
    _free_order(db, "PO-1", "4", None, status="cancelled")
    _free_order(db, "PO-2", "3", None, status="closed")

    assert duplicates.line_checks(db, no)[0].warning is None


def test_a_cancelled_source_of_an_order_line_does_not_share_its_quantity(db: Session) -> None:  # noqa: F811
    mine = _make(db, "R-9", qty="100", status="draft")
    mr_line = _need(db, "MR-1", "100")
    _buys(db, mr_line, mine, "100")
    mine_too = _make(db, "R-1", qty="100", status="approved")
    other = _make(db, "R-2", qty="40", status="approved")
    _buys(db, mr_line, mine_too, "100")
    _buys(db, _need(db, "MR-2", "40"), other, "40")
    _po(db, "PO-1", "sent", "100", "0")
    db.execute(text("update po_line set request_no = null, request_line_no = null where po_no = 'PO-1'"))
    for req, qty, status in (("R-1", "100", "open"), ("R-2", "40", "cancelled")):
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, status) "
                "values ('PO-1', 1, :r, 1, :q, :s)"
            ),
            {"r": req, "q": qty, "s": status},
        )
    db.commit()

    (c,) = duplicates.line_checks(db, mine)

    assert c.inbound == D("100")  # the whole order is for this need once the cancelled source is left out


def test_free_stock_in_another_unit_comes_back_in_the_line_unit(db: Session) -> None:  # noqa: F811
    _on_hand(db, "12")  # 12 pieces free
    no = _make(db, "R-1", qty="5", status="draft")  # five dozen
    db.execute(text("update request_line set base_qty = 60 where request_no = 'R-1'"))
    db.commit()

    (c,) = duplicates.line_checks(db, no)

    assert c.free_stock == D("12") and c.suggested_net_qty == D("4")  # 48 pieces still to ask for are four dozen


def test_two_lines_of_one_request_do_not_both_count_the_same_free_stock(db: Session) -> None:  # noqa: F811
    _on_hand(db, "10")
    no = _make(db, "R-1", qty="10", status="draft")
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, need_by, status) "
            "values ('R-1', 2, 'A', 10, 'NOS', 'C1', '2026-11-20', 'open')"
        )
    )
    db.commit()

    first, second = duplicates.line_checks(db, no)

    assert (first.free_stock, first.suggested_net_qty) == (D("10"), D("0"))
    assert (second.free_stock, second.suggested_net_qty, second.warning) == (D(0), D("10"), None)


def test_a_restock_line_takes_no_free_stock_again(db: Session) -> None:  # noqa: F811
    _on_hand(db, "5")
    no = _make(db, "R-1", qty="10", status="draft")
    db.execute(text("update request set source_ref = 'replenishment:2026-11-06:1' where no = 'R-1'"))
    db.commit()

    (c,) = duplicates.line_checks(db, no)

    assert c.on_hand == D("5") and c.free_stock == D(0) and c.suggested_net_qty == D("10") and c.warning is None


def test_a_line_already_ordered_or_received_is_checked_against_nothing(db: Session) -> None:  # noqa: F811
    _on_hand(db, "7")
    no = _make(db, "R-1", qty="10", status="approved")
    db.execute(text("update request_line set status = 'ordered' where request_no = 'R-1'"))
    db.commit()

    (c,) = duplicates.line_checks(db, no)

    assert c.warning is None and c.counted == [] and c.suggested_net_qty == D("10") and c.on_hand == D("7")


def test_a_source_reference_with_no_material_request_behind_it_does_not_hide_free_stock(db: Session) -> None:  # noqa: F811
    _on_hand(db, "5")
    no = _make(db, "R-1", qty="10", status="draft")
    db.execute(text("update request set source_ref = 'MR-404' where no = 'R-1'"))
    db.commit()

    assert duplicates.line_checks(db, no)[0].free_stock == D("5")
