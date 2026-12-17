"""The buyer's quotation screen: each line says the buying route that decided it, why, and the material request and order
it is for; the Excel quote form the invitation mail carries can be downloaded; another company sees none of it."""

import io
import uuid
from collections.abc import Iterator
from datetime import date

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.sourcing import quote_sheet, service

client = TestClient(app)
TODAY = date(2026, 11, 6)  # a Friday
PASSWORD = "correct horse battery"


def _world(db: Session) -> None:
    """One category with three approved suppliers, so a line of it goes to quotation."""
    x = db.execute
    x(text("insert into company (code, legal_name, short_name) values ('C1', 'CBC Private Limited', 'CBC')"))
    x(text("insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"))
    x(text("insert into item_category (code, name, buyer_user, min_quotes) values ('C1', 'Spares', 'U8', 2)"))
    x(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked) values "
            "('A', 'Bearing', 'C1', 'NOS', 'NOS', true, true), ('B', 'Seal', 'C1', 'NOS', 'NOS', true, true)"
        )
    )
    for code, name in (("S1", "Alpha Traders"), ("S2", "Bravo Supplies"), ("S3", "Charlie Works")):
        x(
            text("insert into supplier (code, legal_name, trade_name, status) values (:c, :n, null, 'active')"),
            {"c": code, "n": name},
        )
        x(
            text(
                "insert into supplier_category (supplier_code, category_code, approved_from) "
                "values (:c, 'C1', '2024-01-01')"
            ),
            {"c": code},
        )
        for doc_type in ("pan", "cancelled_cheque"):
            x(
                text(
                    "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
                    "values (:c, :t, 'X', '2020-01-01', true)"
                ),
                {"c": code, "t": doc_type},
            )
        x(
            text("insert into supplier_contact (supplier_code, name, email, is_primary) values (:c, :n, :e, true)"),
            {"c": code, "n": f"Contact {code}", "e": f"{code.lower()}@supplier.example"},
        )
    x(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) "
            "values ('rfq', 'RFQ', 'company', '{prefix}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    x(
        text(
            "insert into org_setting (key, value) values ('default_rfq_response_days', '5'), ('min_quotes_default', '2')"
        )
    )
    db.commit()


@pytest.fixture
def db(control_db: str) -> Iterator[Session]:
    slug = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    with Session(routing.engine_for(slug)) as session:
        session.info["slug"] = slug
        session.info["sfx"] = uuid.uuid4().hex[:6]
        _world(session)
        yield session
    routing.clear_engine_cache()


def _headers(slug: str, user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, slug, 'Buyer')}"}


def _buyer(db: Session) -> dict[str, str]:
    user_id = users.create_user(db.info["slug"], f"b{db.info['sfx']}@x.example", PASSWORD, "Buyer", "Buyer")
    return _headers(db.info["slug"], user_id)


def _request(db: Session, no: str, lines: list[tuple[str | None, str, str | None, str]]) -> str:
    """lines: (item code, quantity, free text, category)."""
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) "
            "values (:n, 'WH-BLR', 'goods', 'planning', 'approved', '50000')"
        ),
        {"n": no},
    )
    for n, (item, qty, free, cat) in enumerate(lines, start=1):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, free_text, qty, uom, category_code, "
                "need_by, status) values (:r, :n, :i, :f, :q, 'NOS', :c, '2026-11-20', 'open')"
            ),
            {"r": no, "n": n, "i": item, "f": free, "q": qty, "c": cat},
        )
    db.commit()
    return no


def _bought_for(db: Session, request_no: str, line_no: int, item: str) -> None:
    """The production order MO-1 and its material request MR-CKN-1, whose shortage this request line buys (as the store
    check writes it)."""
    imp = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) "
            "values ('t', '{}', 1, 0, 0) returning id"
        )
    ).scalar_one()
    order = db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, import_id) "
            "values ('MO-1', 'PUMP', 5, :d, 'WH-BLR', :i) returning id"
        ),
        {"d": TODAY, "i": imp},
    ).scalar_one()
    requirement = db.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, production_order_id, item_code, "
            "qty, unit, base_qty, need_by, location_code, import_id) values ('production_order', 'MO-1', 'A', :o, :i, "
            "5, 'NOS', 5, :d, 'WH-BLR', :imp) returning id"
        ),
        {"o": order, "i": item, "d": TODAY, "imp": imp},
    ).scalar_one()
    db.execute(
        text(
            "insert into material_request (no, production_order_id, order_no, product_code, location_code, need_by) "
            "values ('MR-CKN-1', :o, 'MO-1', 'PUMP', 'WH-BLR', :d)"
        ),
        {"o": order, "d": TODAY},
    )
    mr_line = db.execute(
        text(
            "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, "
            "need_qty, need_by) values ('MR-CKN-1', 1, :r, :i, 'WH-BLR', 'NOS', 5, :d) returning id"
        ),
        {"r": requirement, "i": item, "d": TODAY},
    ).scalar_one()
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :r, :n, 5)"),
        {"l": mr_line, "r": request_no, "n": line_no},
    )
    db.commit()


def _sourced(db: Session, h: dict[str, str], no: str) -> str:
    done = client.post(f"/api/requisitions/{no}/source", headers=h)
    assert done.status_code == 200, done.text
    return str(done.json()["rfqs"][0])


# ---- what the screen reads ---------------------------------------------------------------------


def test_each_line_gives_its_route_why_and_the_order_and_material_request_it_is_for(db: Session) -> None:
    # given an approved request: one line short for a production order, one free-text line with no material request
    h = _buyer(db)
    no = _request(db, "R-1", [("A", "5", None, "C1"), (None, "2", "Special gasket", "C1")])
    _bought_for(db, no, 1, "A")
    rfq_no = _sourced(db, h, no)

    detail = client.get(f"/api/rfqs/{rfq_no}", headers=h)

    assert detail.status_code == 200
    line, extra = detail.json()["lines"]
    assert line["route"] == "rfq" and line["route_rule"] == "buying_route v1" and line["reason"]  # in words, kept
    assert (line["request_no"], line["request_line_no"]) == ("R-1", 1)
    assert line["sources"] == [{"mr_no": "MR-CKN-1", "source_kind": "production_order", "source_doc": "MO-1"}]
    # a free-text line: the request it came from, but nothing invented for the material request behind it
    assert (extra["request_no"], extra["request_line_no"], extra["sources"]) == ("R-1", 2, None)


def test_a_line_decided_before_the_route_was_recorded_gives_nulls_not_a_guess(db: Session) -> None:
    h = _buyer(db)
    rfq_no = _sourced(db, h, _request(db, "R-1", [("B", "5", None, "C1")]))
    db.execute(text("update sourcing_decision set route = null, route_rule = null"))  # as migration 0047 left them
    db.commit()

    line = client.get(f"/api/rfqs/{rfq_no}", headers=h).json()["lines"][0]

    assert (line["route"], line["route_rule"], line["sources"]) == (None, None, None)


# ---- the Excel quote form ----------------------------------------------------------------------


def _values(sheet: bytes) -> list[list[object]]:
    return [[cell.value for cell in row] for row in openpyxl.load_workbook(io.BytesIO(sheet)).active.iter_rows()]


def test_the_quote_form_is_the_sheet_the_invitation_mail_carries(db: Session) -> None:
    h = _buyer(db)
    rfq_no = _sourced(db, h, _request(db, "R-1", [("B", "5", None, "C1")]))

    res = client.get(f"/api/rfqs/{rfq_no}/quote-form", headers=h)

    assert res.status_code == 200
    assert res.headers["content-type"].startswith(quote_sheet.CONTENT_TYPE)
    assert res.headers["content-disposition"] == f'attachment; filename="{rfq_no}-quotation-form.xlsx"'
    assert res.content[:2] == b"PK"  # a zip, which is what an xlsx is
    rfq = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().one()
    assert _values(res.content) == _values(
        quote_sheet.build(dict(rfq), service.rfq_lines(db, rfq_no), service.company_name(db))
    )
    rows = _values(res.content)
    header = rows.index(quote_sheet.HEADERS)  # the column headings, then one row per item asked for
    assert rows[header + 1][:3] == [1, "Seal (B)", "5"]


def test_an_rfq_that_does_not_exist_is_not_found_through_either_page(db: Session) -> None:
    h = _buyer(db)

    assert client.get("/api/rfqs/NOPE", headers=h).status_code == 404
    assert client.get("/api/rfqs/NOPE/quote-form", headers=h).status_code == 404


# ---- another company ---------------------------------------------------------------------------


def test_another_company_cannot_read_the_rfq_or_its_quote_form(db: Session) -> None:
    h = _buyer(db)
    rfq_no = _sourced(db, h, _request(db, "R-1", [("B", "5", None, "C1")]))
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok

    stranger = users.create_user(other, f"b{uuid.uuid4().hex[:6]}@y.example", PASSWORD, "Elsewhere", "Buyer")
    theirs = _headers(other, stranger)

    assert client.get(f"/api/rfqs/{rfq_no}", headers=theirs).status_code == 404
    assert client.get(f"/api/rfqs/{rfq_no}/quote-form", headers=theirs).status_code == 404


def test_the_rfq_list_names_the_live_orders_made_from_each_rfq(db: Session) -> None:
    # given an RFQ with one live order and one cancelled order made from it
    h = _buyer(db)
    _request(db, "PR-1", [("A", "5", None, "C1")])
    rfq = _sourced(db, h, "PR-1")
    for no, status in (("PO-1", "sent"), ("PO-2", "cancelled")):
        db.execute(
            text(
                "insert into po (no, supplier_code, ship_to_location, rfq_no, status) "
                "values (:n, 'S1', 'WH-BLR', :r, :s)"
            ),
            {"n": no, "r": rfq, "s": status},
        )
    db.commit()
    # when the list is read
    rows = client.get("/api/rfqs", headers=h).json()
    # then only the live order is named, so the screen links it instead of offering to create one
    assert next(r for r in rows if r["id"] == rfq)["order_nos"] == ["PO-1"]
