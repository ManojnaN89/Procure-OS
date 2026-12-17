"""Each invited supplier is asked only for the RFQ lines it can supply (a price record, an order line or an approved
source for the item); a supplier with nothing for any line is asked for all of them."""

import io
from decimal import Decimal
from types import SimpleNamespace

import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import TODAY, Outbox, _auto_send, _headers, _price, _request, _source, db, outbox  # noqa: F401

from p2p.formulas.calendar import business_now
from p2p.formulas.sourcing import line_scope
from p2p.main import app
from p2p.orders import quotes
from p2p.platform import sod, users
from p2p.sourcing import line_scope as scope
from p2p.sourcing import replies, rfq_document, service
from p2p.suppliers import portal, portal_quotes

D = Decimal
client = TestClient(app)


# ---- the rule -----------------------------------------------------------------------------------------------------


def test_a_supplier_that_only_ever_supplied_one_of_four_items_is_asked_for_that_one() -> None:
    # Given Anemoi has records for all four lines and Surila only for the bolt kit (line 1), two quotes wanted
    pool = [("ANE", frozenset({1, 2, 3, 4})), ("SURI", frozenset({1}))]

    # When the lines are shared out, then Surila is asked for the bolt kit only
    assert line_scope([1, 2, 3, 4], pool, invited=2, wanted=2) == {"ANE": None, "SURI": (1,)}


def test_a_supplier_with_no_record_for_any_line_is_asked_for_every_line() -> None:
    assert line_scope([1, 2], [("S1", frozenset({1})), ("S2", frozenset())], 2, 2) == {"S1": (1,), "S2": None}


def test_a_line_nobody_can_supply_goes_to_the_next_supplier_without_records() -> None:
    # Given S1 makes line 1, S2 line 2, nobody line 3; S3 (not in the first two) has no record at all
    pool = [("S1", frozenset({1})), ("S2", frozenset({2})), ("S3", frozenset())]

    assert line_scope([1, 2, 3], pool, invited=2, wanted=2) == {"S1": (1,), "S2": (2,), "S3": None}


def test_a_line_nobody_can_supply_and_no_newcomer_goes_to_the_suppliers_asked() -> None:
    pool = [("S1", frozenset({1})), ("S2", frozenset({2}))]

    assert line_scope([1, 2, 3], pool, invited=2, wanted=2) == {"S1": (1, 3), "S2": (2, 3)}


def test_a_line_short_of_quotes_is_offered_first_to_a_supplier_that_makes_it() -> None:
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset()), ("S4", frozenset({2}))]

    assert line_scope([1, 2], pool, invited=2, wanted=2) == {"S1": (1,), "S2": (1,), "S4": (2,), "S3": None}


# ---- a price on file: once enough suppliers have one, those without are not asked for the line ----------------------


def test_with_as_many_prices_on_file_as_quotes_wanted_a_supplier_without_one_is_not_asked() -> None:
    # Given two quotes wanted, S1 and S2 have a price for line 1, S3 has no record at all
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset())]
    priced = {"S1": frozenset({1}), "S2": frozenset({1}), "S3": frozenset()}

    # Then only S1 and S2 are asked; S3 has no line left and is not asked at all
    assert line_scope([1], pool, invited=3, wanted=2, priced=priced) == {"S1": None, "S2": None}


def test_with_fewer_prices_on_file_than_quotes_wanted_the_search_stays_wide() -> None:
    pool = [("S1", frozenset({1})), ("S2", frozenset()), ("S3", frozenset())]
    priced = {"S1": frozenset({1})}

    assert line_scope([1], pool, invited=3, wanted=2, priced=priced) == {"S1": None, "S2": None, "S3": None}


def test_the_threshold_is_the_minimum_quotes_one_short_keeps_the_newcomer() -> None:
    # Given three quotes wanted and two prices on file, the newcomer is still asked
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset())]
    priced = {"S1": frozenset({1}), "S2": frozenset({1})}

    assert line_scope([1], pool, invited=3, wanted=3, priced=priced) == {"S1": None, "S2": None, "S3": None}


def test_more_prices_on_file_than_wanted_still_leaves_the_newcomer_out() -> None:
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset({1})), ("S4", frozenset())]
    priced = {code: frozenset({1}) for code in ("S1", "S2", "S3")}

    assert line_scope([1], pool, invited=4, wanted=2, priced=priced) == {"S1": None, "S2": None, "S3": None}


def test_a_newcomer_is_dropped_only_from_the_lines_that_have_enough_prices() -> None:
    # Given line 1 (the bearing) priced by S1 and S2, line 2 priced by nobody; S3 is new
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset())]
    priced = {"S1": frozenset({1}), "S2": frozenset({1})}

    # Then S3 is asked for line 2 only (the line nobody has a price for); S1 and S2 stay on the bearing
    assert line_scope([1, 2], pool, invited=3, wanted=2, priced=priced) == {"S1": (1,), "S2": (1,), "S3": (2,)}


def test_an_order_line_without_a_current_price_is_not_a_price_on_file() -> None:
    # Given S3 once had an order for the item (a record) but no active price: with S1 and S2 priced, S3 is left out
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset({1}))]
    priced = {"S1": frozenset({1}), "S2": frozenset({1})}

    assert line_scope([1], pool, invited=3, wanted=2, priced=priced) == {"S1": None, "S2": None}


def test_without_price_information_the_rule_is_as_before() -> None:
    pool = [("S1", frozenset({1})), ("S2", frozenset({1})), ("S3", frozenset())]

    assert line_scope([1], pool, invited=3, wanted=2) == {"S1": None, "S2": None, "S3": None}


def test_the_words_on_the_rfq_page() -> None:
    lines = [{"line_no": 1, "name": "Enclosure"}, {"line_no": 2, "name": "Bolt kit"}]
    assert scope.words([2], lines) == "Asked for 1 of 2 lines (Bolt kit)"
    assert scope.words(None, lines) is None and scope.words([1, 2], lines) is None


# ---- in a company -------------------------------------------------------------------------------------------------


def _three_lines(db: Session) -> str:
    """Bearing (A), Seal (B) and a free-text gasket. S2 has a price for the seal, S3 an approved ERP source for the
    bearing, S1 and S4 nothing. Three suppliers are asked and two quotes wanted (category C1)."""
    _price(db, "S2", "B", "70", contract=None)
    db.execute(
        text(
            "insert into erp_item_supplier_source (item_code, supplier_code, order_uom, status, external_system, "
            "external_key) values ('A', 'S3', 'NOS', 'active', 'SAP', 'A-S3')"
        )
    )
    db.commit()
    no = _request(db, "R-LS", [("A", "4", None, "C1"), ("B", "5", None, "C1"), (None, "2", "Special gasket", "C1")])
    (rfq,) = _source(db, no).rfqs
    return str(rfq)


def _asked(db: Session, rfq: str) -> dict[str, list[int] | None]:
    rows = db.execute(text("select supplier_code, line_nos from rfq_supplier where rfq_no = :r"), {"r": rfq})
    return {str(code): nos for code, nos in rows}


def test_each_supplier_is_asked_for_the_lines_it_can_supply_and_the_gasket_still_gets_two(db: Session) -> None:
    rfq = _three_lines(db)

    # S2 only the seal, S3 only the bearing, S1 everything; the gasket had one asker, so S4 (no records) joins
    assert _asked(db, rfq) == {"S1": None, "S2": [2], "S3": [1], "S4": None}
    created = db.execute(
        text("select after from audit_event where action = 'rfq.create' and entity_id = :r"), {"r": rfq}
    ).scalar_one()
    assert created["lines_asked"] == {"S2": [2], "S3": [1]}


def test_a_bearing_two_suppliers_have_a_price_for_is_not_asked_of_suppliers_without_one(db: Session) -> None:
    # Given S2 and S3 have an active price for the bearing (A) and two quotes are wanted (category C1)
    _price(db, "S2", "A", "36", contract=None)
    _price(db, "S3", "A", "37", contract=None)
    no = _request(db, "R-PR2", [("A", "10", None, "C1")])

    (rfq,) = _source(db, no).rfqs

    # Then only they are asked; S1 and S4, with no price on file, are not
    assert _asked(db, rfq) == {"S2": None, "S3": None}


def test_a_withdrawn_price_is_not_a_price_on_file_so_the_search_stays_wide(db: Session) -> None:
    _price(db, "S2", "A", "36", contract=None)
    _price(db, "S3", "A", "37", contract=None)
    db.execute(text("update price_record set status = 'withdrawn' where supplier_code = 'S3'"))
    db.commit()
    no = _request(db, "R-PR3", [("A", "10", None, "C1")])

    (rfq,) = _source(db, no).rfqs

    assert set(_asked(db, rfq)) == {"S1", "S2", "S3"}  # one price on file: three asked, as before


def test_the_mail_the_form_the_pdf_lines_and_the_reply_reading_show_only_the_asked_lines(
    db: Session, outbox: Outbox
) -> None:
    _auto_send(db)
    rfq = _three_lines(db)

    body = next(m["body"] for m in outbox.sent if m["to"] == "s2@supplier.example")
    assert "2. Seal (B) - 5 NOS" in body and "Bearing" not in body and "Special gasket" not in body
    everything = next(m["body"] for m in outbox.sent if m["to"] == "s1@supplier.example")
    assert "1. Bearing (A)" in everything and "2. Seal (B)" in everything and "3. Special gasket" in everything

    row = dict(db.execute(text("select * from rfq where no = :n"), {"n": rfq}).mappings().one())
    mail = service.invitation_mail(db, row, rfq_document.lines(db, rfq, TODAY), "S2", None, company="CBC")
    cells = [
        str(c) for r in openpyxl.load_workbook(io.BytesIO(mail.form)).active.iter_rows(values_only=True) for c in r
    ]
    assert any("Seal" in c for c in cells) and not any("Bearing" in c or "gasket" in c for c in cells)
    assert [line["line_no"] for line in rfq_document.lines(db, rfq, TODAY, "S2")] == [2]
    assert [line.line_no for line in replies._rfq_lines(db, rfq, TODAY, "S2")] == [2]
    assert [line.line_no for line in replies._rfq_lines(db, rfq, TODAY, "S1")] == [1, 2, 3]


def test_the_portal_shows_and_accepts_only_the_asked_lines(db: Session, outbox: Outbox) -> None:
    _auto_send(db)
    rfq = _three_lines(db)
    ctx = SimpleNamespace(db=db, supplier="S3")

    assert [line["line_no"] for line in portal._rfq(ctx, portal.rfq_row(ctx, rfq), business_now())["lines"]] == [1]  # type: ignore[arg-type]
    assert list(portal_quotes._invited(ctx, rfq)) == [1]  # type: ignore[arg-type]
    # an RFQ sent before the scope (no lines stored) is answered on every line, as before
    db.execute(text("update rfq_supplier set line_nos = null where rfq_no = :r and supplier_code = 'S3'"), {"r": rfq})
    assert sorted(portal_quotes._invited(ctx, rfq)) == [1, 2, 3]  # type: ignore[arg-type]
    assert [line["line_no"] for line in rfq_document.lines(db, rfq, TODAY, "S3")] == [1, 2, 3]


def test_the_rfq_page_says_what_each_supplier_was_asked_for(db: Session, outbox: Outbox) -> None:
    _auto_send(db)
    rfq = _three_lines(db)
    buyer = users.create_user(db.info["slug"], f"ls{db.info['sfx']}@x.example", "correct horse battery", "B", "Buyer")

    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(db.info["slug"], buyer, "Buyer")).json()

    words = {s["code"]: s["asked"] for s in page["suppliers"]}
    assert words == {"S1": None, "S2": "Asked for 1 of 3 lines (Seal)", "S3": "Asked for 1 of 3 lines (Bearing)",
                     "S4": None}  # fmt: skip
    assert page["comparison"]["asked"] == {"S2": [2], "S3": [1]}
    assert quotes.comparison(db, rfq, TODAY).asked == {"S2": [2], "S3": [1]}


def test_a_price_for_a_line_the_supplier_was_not_asked_is_shown_but_never_ranked_or_recommended(
    db: Session, outbox: Outbox
) -> None:
    _auto_send(db)
    rfq = _three_lines(db)  # S2 is asked for line 2 (the seal) only
    asked = quotes.QuoteLineInput(rfq_line_no=2, unit_price=D("70"), gst_rate=D("18"), delivery_days=5)
    extra = quotes.QuoteLineInput(rfq_line_no=1, unit_price=D("10"), gst_rate=D("18"), delivery_days=5)
    quotes.enter_quote(
        db, rfq, quotes.QuoteInput(supplier_code="S2", lines=[asked, extra]), sod.user(1)
    )  # a typed quote is accepted, as before

    page = quotes.comparison(db, rfq, TODAY)

    seal, bearing = page.lines[1], page.lines[0]
    assert [o.supplier_code for o in seal.offers] == ["S2"] and seal.recommended == "S2"  # the line it was asked
    (unasked,) = bearing.offers
    assert unasked.supplier_code == "S2" and not unasked.compliant and unasked.rank is None
    assert "not asked to quote this line" in (unasked.why_not or "")
    assert bearing.recommended is None and bearing.qualifying == 0  # its price does not count for the asked lines
