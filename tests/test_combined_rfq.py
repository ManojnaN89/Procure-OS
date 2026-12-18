"""A request for quotation for the lines of several requests at once (WP10, A11.7).

Three approved requests for the same item at the same place are quoted together: one draft RFQ with a line per request
(its own number, quantity and need-by date), the same emails, PDF and Excel form a single-request RFQ sends, one reading
of a supplier's quote for all three lines, and an award that keeps every line's own request and makes each request's
order. A single-request RFQ is left exactly as it was.
"""

import io
from datetime import date
from decimal import Decimal

import openpyxl
import pypdfium2 as pdfium
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _quote, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.orders import quotes
from p2p.orders import service as ordering
from p2p.platform import sod, tenants
from p2p.sourcing import combined, quote_sheet, rfq_document, service

D = Decimal
THREE = [
    ("PR-1", "5", date(2026, 11, 20)),
    ("PR-2", "7", date(2026, 11, 24)),
    ("PR-3", "10", date(2026, 11, 18)),
]


def _pdf_text(data: bytes) -> str:
    pdf = pdfium.PdfDocument(data)
    try:
        return " ".join("\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf))).split())
    finally:
        pdf.close()


def _three(db: Session) -> None:
    """Three approved requests for the same item at the store, each line waiting to be sourced."""
    for no, qty, need in THREE:
        _request(db, no, [("B", qty, None, "C1")])
        db.execute(
            text("update request_line set need_by = :d where request_no = :n"),
            {"d": need, "n": no},
        )
    db.commit()


def _create(db: Session) -> combined.Created:
    return combined.create(
        db,
        db.info["slug"],
        sod.user(1),
        request_lines=[("PR-1", 1), ("PR-2", 1), ("PR-3", 1)],
        as_of=TODAY,
    )


def _send(db: Session, rfq_no: str) -> None:
    (done,) = service.confirm_many(db, [rfq_no], _sender(db))
    assert done.status == "sent" and done.sent > 0


def _rfq(db: Session, no: str) -> dict:
    return dict(db.execute(text("select * from rfq where no = :n"), {"n": no}).mappings().one())


def _quote_all(db: Session, rfq_no: str, supplier: str, prices: tuple[str, str, str]) -> str:
    """One reading of a supplier's reply: a price for each of the three lines."""
    return quotes.enter_quote(
        db,
        rfq_no,
        quotes.QuoteInput(
            supplier_code=supplier,
            valid_until=date(2026, 12, 31),
            lines=[quotes.QuoteLineInput(n, D(p), D("18"), delivery_days=5) for n, p in enumerate(prices, start=1)],
        ),
        sod.user(1),
    )


def test_a_combined_rfq_carries_three_requests_and_sends_them_as_one_request(shop: Session, outbox: Outbox) -> None:
    _three(shop)

    created = _create(shop)

    rfq = _rfq(shop, created.rfq_no)
    assert (rfq["type"], rfq["kind"], rfq["request_no"], rfq["status"]) == (
        "combined",
        "operational",
        None,
        "draft",
    )
    lines = service.rfq_lines(shop, created.rfq_no)
    assert [(ln["request_no"], ln["line_no"], ln["request_line_no"], ln["qty"]) for ln in lines] == [
        ("PR-1", 1, 1, D("5")),
        ("PR-2", 2, 1, D("7")),
        ("PR-3", 3, 1, D("10")),
    ]
    assert [ln["need_by"] for ln in lines] == [
        date(2026, 11, 20),
        date(2026, 11, 24),
        date(2026, 11, 18),
    ]
    decisions = shop.execute(
        text("select request_no, method, route, rfq_no from sourcing_decision order by request_no")
    ).all()
    assert [(d[0], d[1], d[2], d[3]) for d in decisions] == [
        ("PR-1", "rfq", "rfq", created.rfq_no),
        ("PR-2", "rfq", "rfq", created.rfq_no),
        ("PR-3", "rfq", "rfq", created.rfq_no),
    ]
    assert created.send_proposal_id is not None  # D42: a buyer confirms the sending
    assert shop.execute(
        text("select action, status from proposal where id = :i"),
        {"i": created.send_proposal_id},
    ).one() == ("rfq.send", "pending")

    _send(shop, created.rfq_no)

    assert [m["to"] for m in outbox.sent] == [f"{code.lower()}@supplier.example" for code in created.invited]
    assert _rfq(shop, created.rfq_no)["status"] == "sent"
    page = _pdf_text(rfq_document.rfq_document(shop, created.rfq_no, "S1"))
    for request_no, qty, need in THREE:
        assert request_no in page  # the request column names the request each line buys for
        assert f"{qty} NOS" in page and f"{need:%d %b %Y}" in page
    assert page.index("PR-1") < page.index("PR-2") < page.index("PR-3")

    form = quote_sheet.build(_rfq(shop, created.rfq_no), lines, "CBC")
    sheet = openpyxl.load_workbook(io.BytesIO(form)).active
    assert sheet is not None
    items = [sheet.cell(row=row, column=2).value for row in (5, 6, 7)]
    assert all(f"For {request_no}" in item for item, (request_no, _, _) in zip(items, THREE, strict=True))
    assert [sheet.cell(row=row, column=5).value for row in (5, 6, 7)] == [
        "20 Nov 2026",
        "24 Nov 2026",
        "18 Nov 2026",
    ]


def test_one_reading_prices_every_line_and_the_award_orders_each_request(shop: Session, outbox: Outbox) -> None:
    _three(shop)
    created = _create(shop)
    _send(shop, created.rfq_no)

    _quote_all(shop, created.rfq_no, "S1", ("100", "110", "95"))
    _quote_all(shop, created.rfq_no, "S2", ("105", "100", "97"))
    assert shop.execute(text("select count(distinct quote_no), count(*) from quote_line")).one() == (2, 6)

    comp = quotes.comparison(shop, created.rfq_no, TODAY)
    assert [line.recommended for line in comp.lines] == ["S1", "S2", "S1"]
    done = quotes.award(
        shop,
        created.rfq_no,
        {1: "S1", 2: "S2", 3: "S1"},
        sod.user(1),
        as_of=TODAY,
        tenant=shop.info["slug"],
    )
    assert (done.complete, done.overridden) == (True, [])
    assert shop.execute(
        text("select rfq_line_no, supplier_code, qty, price from award order by rfq_line_no")
    ).all() == [(1, "S1", D("5.0000"), D("100.0000")), (2, "S2", D("7.0000"), D("100.0000")),
                (3, "S1", D("10.0000"), D("95.0000"))]  # fmt: skip
    assert _rfq(shop, created.rfq_no)["status"] == "awarded"
    with tenants.control_engine().connect() as c:
        queued = (
            c.execute(
                text(
                    "select payload->>'request_no' from job where tenant_slug = :t and kind = 'order_request' "
                    "and status = 'queued' order by 1"
                ),
                {"t": shop.info["slug"]},
            )
            .scalars()
            .all()
        )
    assert queued == [
        "PR-1",
        "PR-2",
        "PR-3",
    ]  # every request's own order job, not one for the RFQ

    for request_no in ("PR-1", "PR-2", "PR-3"):
        ordering.order_request(shop, shop.info["slug"], request_no, as_of=TODAY, consolidate=False)

    orders = shop.execute(text("select no, request_no, supplier_code from po order by request_no")).all()
    assert [(po[1], po[2]) for po in orders] == [
        ("PR-1", "S1"),
        ("PR-2", "S2"),
        ("PR-3", "S1"),
    ]
    assert shop.execute(text("select request_no, qty, status from po_line_source order by request_no")).all() == [
        ("PR-1", D("5.0000"), "open"),
        ("PR-2", D("7.0000"), "open"),
        ("PR-3", D("10.0000"), "open"),
    ]


def test_a_combined_rfq_takes_the_lines_out_of_their_draft_rfqs_and_a_single_request_rfq_is_unchanged(
    shop: Session, outbox: Outbox
) -> None:
    _three(shop)
    for request_no in ("PR-1", "PR-2", "PR-3"):
        service.source_request(shop, shop.info["slug"], request_no, as_of=TODAY)  # each makes its own draft RFQ
    before = shop.execute(text("select no, type, request_no, status from rfq order by no")).all()
    assert [(r[1], r[3]) for r in before] == [("commercial", "draft")] * 3
    assert [r[2] for r in before] == ["PR-1", "PR-2", "PR-3"]
    form = quote_sheet.build(_rfq(shop, before[0][0]), service.rfq_lines(shop, before[0][0]), "CBC")
    sheet = openpyxl.load_workbook(io.BytesIO(form)).active
    assert sheet is not None and "For " not in str(sheet.cell(row=5, column=2).value)  # one request: as it was

    created = _create(shop)

    assert shop.execute(
        text("select type, request_no, status from rfq where no = :n"),
        {"n": created.rfq_no},
    ).one() == ("combined", None, "draft")
    assert shop.execute(
        text("select status from rfq where no = any(:nos)"),
        {"nos": [r[0] for r in before]},
    ).scalars().all() == ["cancelled", "cancelled", "cancelled"]
    assert (
        shop.execute(
            text("select count(*) from rfq_line where rfq_no = any(:nos)"),
            {"nos": [r[0] for r in before]},
        ).scalar_one()
        == 0
    )
    assert created.send_proposal_id is not None
    assert shop.execute(
        text("select count(*) from rfq_supplier where rfq_no = :n"),
        {"n": created.rfq_no},
    ).scalar_one() == len(created.invited)


def test_a_combined_award_is_refused_when_one_of_its_requests_moved(shop: Session, outbox: Outbox) -> None:
    _three(shop)
    created = _create(shop)
    _send(shop, created.rfq_no)
    _quote_all(shop, created.rfq_no, "S1", ("100", "110", "95"))
    _quote_all(shop, created.rfq_no, "S2", ("105", "100", "97"))
    shop.execute(text("update request_line set cancelled_at = now() where request_no = 'PR-2'"))
    shop.commit()

    with pytest.raises(quotes.QuoteError, match="stale"):
        quotes.award(shop, created.rfq_no, {1: "S1", 2: "S1", 3: "S1"}, sod.user(1), as_of=TODAY)

    assert shop.execute(text("select count(*) from award")).scalar_one() == 0


def test_a_combined_rfq_asks_only_suppliers_with_a_price_on_file_when_there_are_enough(shop: Session) -> None:
    # Given S2 and S3 have an active price for the seal (B) and the category wants two quotes
    _price(shop, "S2", "B", "70", contract=None)
    _price(shop, "S3", "B", "72", contract=None)
    _three(shop)

    created = _create(shop)

    # Then the suppliers without a price on file are not asked
    assert sorted(created.invited) == ["S2", "S3"]


def test_a_combined_rfq_with_one_price_on_file_asks_as_before(shop: Session) -> None:
    _price(shop, "S3", "B", "72", contract=None)
    _three(shop)

    created = _create(shop)

    assert len(created.invited) == 3 and "S3" in created.invited
