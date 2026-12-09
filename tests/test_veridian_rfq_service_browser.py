"""Veridian packaging RFQ and requester service confirmation through the real browser UI."""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_web_shell import URL, browser, serve  # noqa: F401

from p2p.config import REPO_ROOT
from p2p.platform import demo, mail, routing, tenants, users
from p2p.platform.demo_cases_veridian import (
    CO_PACK,
    OPERATOR,
    PM_BUYER,
    _Run,
)

pytest.importorskip("playwright")
from playwright.sync_api import Page, expect

DIST = REPO_ROOT / "frontend" / "dist" / "index.html"
pytestmark = pytest.mark.skipif(not DIST.is_file(), reason="frontend is not built (cd frontend && npm run build)")


class Veridian:
    def __init__(self, slug: str, db: Session, packaging_rfq: str, service_po: str, invited: list[str]) -> None:
        self.slug = slug
        self.db = db
        self.packaging_rfq = packaging_rfq
        self.service_po = service_po
        self.invited = invited


@pytest.fixture
def veridian(control_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Veridian]:
    slug = "vrfq" + uuid.uuid4().hex[:8]
    monkeypatch.setattr(mail, "send_email", lambda to, subject, body, **kw: str(kw.get("message_id")))
    demo.reset_company(demo.company("veridian"), credentials=None, slug=slug)
    run = _Run(slug)
    try:
        packaging_request = run.request(
            "PK-LAM-CC", 300, "Printed laminate for the choco chip line", requester=OPERATOR, buy=200
        )
        run.approve_request(packaging_request)
        run.work()
        packaging_rfq, proposal = run.rfq_of(packaging_request)
        invited = run.invited(packaging_rfq)
        assert proposal is not None and invited

        service_request = run.request("SV-01", 800, "Co-pack the glucose family pack at Tumakuru", location=CO_PACK)
        run.approve_request(service_request)
        run.work()
        service_rfq, service_proposal = run.rfq_of(service_request)
        run.send_rfq(service_rfq, service_proposal, PM_BUYER)
        service_suppliers = run.invited(service_rfq)
        assert service_suppliers
        for supplier in service_suppliers:
            run.quote(service_rfq, supplier, "34" if supplier == "SUP-013" else "36", 18, PM_BUYER)
        run.award(service_rfq, "SUP-013" if "SUP-013" in service_suppliers else service_suppliers[0], PM_BUYER)
        service_po = run.one_order(service_request)
        run.approve_order(service_po)
        run.send_order(service_po, PM_BUYER)

        with Session(routing.engine_for(slug)) as db, serve(business_day=run.today.isoformat()):
            yield Veridian(slug, db, packaging_rfq, service_po, invited)
    finally:
        run.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def sign_in(page: Page, email: str) -> None:
    page.goto(URL)
    page.locator("#loginEmail").fill(email)
    page.locator("#loginPassword").fill(demo.DEV_PASSWORD)
    page.locator("#loginButton").click()
    expect(page.locator(".user-badge .who")).to_be_visible()


def test_buyer_reviews_sends_quotes_and_awards_packaging_then_planner_confirms_service(
    veridian: Veridian,
    browser: Any,  # noqa: F811
) -> None:
    buyer_page = browser.new_page(viewport={"width": 1366, "height": 800})
    sign_in(buyer_page, "pmbuyer@veridian.example")
    buyer_page.goto(f"{URL}/#/rfqs/{veridian.packaging_rfq}")
    header = buyer_page.locator(".rec-std-head")
    expect(header.get_by_text(veridian.packaging_rfq, exact=True)).to_be_visible()
    buyer_page.get_by_role(
        "tab", name="Documents", exact=True
    ).click()  # a draft opens here: the suppliers, their letters, Send
    buyer_page.get_by_role("button", name="Letter", exact=True).first.click()
    expect(buyer_page.locator("#rfqPreview")).to_contain_text(veridian.packaging_rfq)
    buyer_page.locator("#confirmOne").click()
    buyer_page.get_by_role("dialog", name=f"Send {veridian.packaging_rfq}?").get_by_role(
        "button", name="Confirm and send", exact=True
    ).click()
    expect(buyer_page.locator("#confirmOne")).to_have_count(0)
    expect(header.get_by_text("Open for quotes", exact=True)).to_be_visible()
    expect(buyer_page.locator("#toastHost")).to_contain_text("Awaiting replies from invited suppliers")
    buyer_page.get_by_role("tab", name="Quotes", exact=False).click()
    expect(buyer_page.locator("#addQuoteBtn")).to_be_visible()

    for supplier in veridian.invited:
        buyer_page.get_by_role(
            "tab", name="Documents", exact=True
        ).click()  # each supplier's Quote button is in its table
        buyer_page.locator(f'[data-record-quote="{supplier}"]').filter(
            visible=True
        ).first.click()  # and opens the form on Quotes
        expect(buyer_page.locator("#quoteForm")).to_be_visible()
        expect(buyer_page.locator("#qSupplier")).to_have_value(supplier)
        buyer_page.locator('[name="qValid"]').fill("6 Dec 2026")  # a date field: it has a name, no id
        buyer_page.locator("#qFreight").fill("0")
        buyer_page.locator("#qPacking").fill("0")
        price = "236" if supplier == "SUP-008" else "240" if supplier in ("SUP-009", "SUP-010") else "242"
        buyer_page.locator(".qPrice").fill(price)
        buyer_page.locator(".qDisc").fill("0")
        buyer_page.locator(".qGst").fill("18")
        buyer_page.locator(".qDays").fill(buyer_page.evaluate("businessDate(7)"))
        buyer_page.get_by_role("button", name="Save the quote").click()
        expect(buyer_page.locator("#quoteForm")).to_be_hidden()
        expect(buyer_page.locator("#addQuoteBtn")).to_be_visible()

    selected_supplier = "SUP-008" if "SUP-008" in veridian.invited else veridian.invited[0]
    buyer_page.locator(
        f'[data-award-supplier="{selected_supplier}"]'
    ).click()  # "Award all to this supplier" in the last row
    award = buyer_page.locator(".rfq-award-dialog")
    if award.locator("[data-award-reason]").count():
        award.locator("[data-award-reason]").fill("The supplier chosen for this run")
    award.locator("[data-confirm]").click()
    expect(header.get_by_text("Awarded", exact=True)).to_be_visible()
    expect(buyer_page.locator("#toastHost")).to_contain_text("Purchasing to create the orders")
    buyer_page.close()

    db = veridian.db
    db.rollback()
    rfq_status, sent_at = db.execute(
        text("select status, sent_at from rfq where no = :rfq"), {"rfq": veridian.packaging_rfq}
    ).one()
    assert rfq_status == "awarded" and sent_at is not None
    quotes = db.execute(
        text(
            "select q.supplier_code, l.unit_price, l.gst_rate, l.delivery_days "
            "from quote q join quote_line l on l.quote_no = q.no where q.rfq_no = :rfq"
        ),
        {"rfq": veridian.packaging_rfq},
    ).all()
    assert {supplier: (Decimal(str(price)), Decimal(str(gst)), days) for supplier, price, gst, days in quotes} == {
        supplier: (
            Decimal("236" if supplier == "SUP-008" else "240" if supplier in ("SUP-009", "SUP-010") else "242"),
            Decimal(18),
            7,
        )
        for supplier in veridian.invited
    }
    award_supplier, award_qty, award_price, awarded_by = db.execute(
        text("select supplier_code, qty, price, by_user from award where rfq_no = :rfq and rfq_line_no = 1"),
        {"rfq": veridian.packaging_rfq},
    ).one()
    expected_price = Decimal(
        "236" if selected_supplier == "SUP-008" else "240" if selected_supplier in ("SUP-009", "SUP-010") else "242"
    )
    assert (award_supplier, award_qty, award_price) == (selected_supplier, Decimal("200.0000"), expected_price)
    buyer_id = users.user_id_by_email(veridian.slug, "pmbuyer@veridian.example")
    assert buyer_id is not None and awarded_by == str(buyer_id)
    qty, buy_qty, need_qty, from_stock, uncovered = db.execute(
        text(
            "select rl.qty, b.qty, ml.need_qty, cl.from_stock, cl.uncovered from rfq r "
            "join request_line rl on rl.request_no = r.request_no and rl.item_code = 'PK-LAM-CC' "
            "join material_request_buy b on b.request_no = rl.request_no and b.request_line_no = rl.line_no "
            "join material_request_line ml on ml.id = b.mr_line_id "
            "join stock_check_line cl on cl.mr_line_id = ml.id "
            "join stock_check c on c.id = cl.check_id and c.status = 'confirmed' where r.no = :rfq"
        ),
        {"rfq": veridian.packaging_rfq},
    ).one()
    assert (qty, buy_qty, need_qty, from_stock, uncovered) == (
        Decimal("200.0000"),
        Decimal("200.0000"),
        Decimal("300.0000"),
        Decimal("100.0000"),
        Decimal("200.0000"),
    )

    planner_page = browser.new_page(viewport={"width": 1366, "height": 800})
    sign_in(planner_page, "planner@veridian.example")
    planner_page.goto(f"{URL}/#/services")
    expect(planner_page.get_by_role("heading", name="Service confirmations")).to_be_visible()
    planner_page.locator(f'[data-svc-open^="{veridian.service_po}-"]').click()  # the row's Confirm opens a side panel
    card = planner_page.locator(f'[data-po="{veridian.service_po}"]')
    expect(card).to_contain_text("800")
    card.locator(".svc-basis").select_option("qty")
    card.locator(".svc-value").fill("800")
    card.get_by_role("button", name="Confirm service").click()
    planner_page.get_by_role("tab", name="Your confirmations").click()
    expect(planner_page.locator("#svcDone")).to_contain_text(veridian.service_po)
    planner_page.close()

    db.rollback()
    entry, accepted_by, ordered_qty, accepted_qty, po_place = db.execute(
        text(
            "select e.no, e.accepted_by, l.qty, e.qty_accepted, p.ship_to_location "
            "from service_entry e join po p on p.no = e.po_no "
            "join po_line l on l.po_no = p.no and l.line_no = e.po_line_no where e.po_no = :po"
        ),
        {"po": veridian.service_po},
    ).one()
    assert ordered_qty == accepted_qty == Decimal("800.0000")
    assert po_place == CO_PACK
    assert db.execute(text("select email from org_user where code = :code"), {"code": accepted_by}).scalar_one() == (
        "planner@veridian.example"
    )
    assert (
        db.execute(
            text("select count(*) from audit_event where entity_id = :po and action = 'service.confirm'"),
            {"po": entry},
        ).scalar_one()
        == 1
    )
