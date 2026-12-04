"""The order page in a real browser: the order document, its version, and what a buyer may change after the order was made
(change a quantity, cancel it, close what is still to come); a store person sees the delivery view."""

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, expect
from sqlalchemy import text
from test_main_ui import LAPTOP, clear_stock_and_approvals, open_app, seed_stock_and_approvals, sign_in
from test_web_shell import URL, Company, browser, company, server  # noqa: F401 - fixtures

from p2p.orders import versions


def order_action(page: Page, name: str) -> None:
    action = page.get_by_role("button", name=name, exact=True)
    overflow = page.locator("#poMoreActions")
    if overflow.count() and not action.is_visible():
        overflow.get_by_text("More", exact=True).click()
    action.click()


def _order(company: Company, no: str, status: str, received: int) -> None:
    """A sent order of ten bearings from S1 (a line of a request that is already ordered)."""
    db = company.db
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value, department_code) "
            "values (:r, 'WH-BLR', 'goods', 'planning', 'closed', 1000, 'LOG')"
        ),
        {"r": f"REQ-{no}"},
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, need_by, status) "
            "values (:r, 1, 'A', 10, 'NOS', 'C1', '2026-12-20', 'ordered')"
        ),
        {"r": f"REQ-{no}"},
    )
    db.execute(
        text(
            "insert into po (no, supplier_code, supplier_gstin, buyer_gstin, ship_to_location, request_no, status, taxable, igst, total) "
            "values (:n, 'S1', '27AAAAA0000A1Z5', '29BBBBB0000B1Z5', 'WH-BLR', :r, :s, 1000, 180, 1180)"
        ),
        {"n": no, "r": f"REQ-{no}", "s": status},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, unit_price, "
            "gst_rate, taxable, igst, need_by, received_qty, status, source) values "
            "(:n, 1, :r, 1, 'A', 'Bearing', 10, 'NOS', 100, 18, 1000, 180, '2026-12-20', :got, :ls, 'contract')"
        ),
        {"n": no, "r": f"REQ-{no}", "got": received, "ls": "part_received" if received else "open"},
    )
    versions.record(db, no, made_by="backfill")  # as the migration keeps an order made before versions were kept
    db.commit()


def test_a_buyer_opens_the_document_changes_cancels_and_closes_and_a_store_person_cannot(
    company: Company, browser: Any
) -> None:  # noqa: F811
    seed_stock_and_approvals(company, price=100)
    db = company.db
    db.execute(text("update location set gstin = '29BBBBB0000B1Z5', state_code = '29' where code = 'WH-BLR'"))
    db.execute(text("update item set gst_rate_before = 18, gst_rate_after = 18 where code = 'A'"))
    db.execute(
        text(
            "insert into supplier (code, legal_name, status, state_code, gstin, gst_reg_type) "
            "values ('S1', 'Alpha Traders', 'active', '27', '27AAAAA0000A1Z5', 'regular')"
        )
    )
    db.execute(
        text(
            "insert into supplier_contact (supplier_code, name, email, is_primary) "
            "values ('S1', 'Contact S1', 's1@supplier.example', true)"
        )
    )
    # closing a balance asks which short-close band decides: a small balance with nothing against it closes at once
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('SC-LOW', 'short_close', 0, 15000, 'ANY', 'ANY', 'ANY', 'auto', 1, '2024-11-01'), "
            "('SC-MID', 'short_close', 15000.01, 999999999, 'ANY', 'ANY', 'ANY', 'procurement_head', 1, '2024-11-01')"
        )
    )
    _order(company, "PO-OC-1", "sent", 0)
    _order(company, "PO-OC-2", "part_received", 4)
    try:
        buyer = open_app(browser, LAPTOP)
        sign_in(buyer, company.emails["Buyer"])

        # the document and the version are on the page; nothing has been received, so cancelling is offered, closing is not
        buyer.goto(f"{URL}/#/purchase-orders/PO-OC-1")
        trail = buyer.get_by_role("list", name="Purchase order trail")
        expect(trail.get_by_text(re.compile(r"^(RFQ|Award|Not needed)$"))).to_have_count(0)
        expect(trail.get_by_text("Paid", exact=True)).to_be_in_viewport()
        assert trail.evaluate("(node) => node.scrollWidth <= node.clientWidth")
        panel = buyer.locator("#poChangesBox")
        buyer.get_by_role("tab", name="History", exact=True).click()
        expect(panel).to_contain_text("Version 1")
        expect(buyer.locator("#poCancelOpen")).to_have_count(1)
        expect(buyer.locator("#poCloseOpen")).to_have_count(0)
        buyer.get_by_role("tab", name="Documents", exact=True).click()
        with buyer.expect_response(re.compile(r"/api/purchase-orders/PO-OC-1/pdf$")) as opened:
            buyer.get_by_role("link", name="PO-OC-1-v1.pdf", exact=True).click()
        assert opened.value.status == 200 and opened.value.headers["content-type"] == "application/pdf"

        buyer.get_by_role("tab", name="History", exact=True).click()

        # a smaller quantity is a new version with a lower total; the reason is asked for
        order_action(buyer, "Revise order")
        expect(buyer.locator("#poChangeForm")).to_contain_text("go for approval again")
        buyer.locator('#poChangeForm tr[data-line="1"] .rev-qty').fill("8")
        buyer.locator("#poRevGo").click()
        expect(buyer.locator("#poChangeNote")).to_contain_text("reason is needed")
        buyer.locator("#poChangeReason").fill("Production plan cut")
        buyer.locator("#poRevGo").click()
        expect(buyer.locator("#poChangesBox")).to_contain_text("Version 2")
        expect(buyer.locator("#poChangesBox")).to_contain_text("Production plan cut")
        # the versions panel compares the two versions side by side (block 7)
        expect(buyer.locator("#poVersionsBox")).to_contain_text("Version 1")
        expect(buyer.locator("#poCmpOut")).to_contain_text("Quantity")
        buyer.get_by_role("tab", name=re.compile(r"^Items\b")).click()
        totals = buyer.get_by_role("tabpanel", name=re.compile(r"^Items\b")).locator(".totals")
        expect(totals.locator("dt")).to_have_text(["Taxable", "IGST", "Total"])
        expect(totals.locator("dd")).to_have_text(["₹800.00", "₹144.00", "₹944.00"])

        # cancelling needs a reason too, and ends the order
        order_action(buyer, "Cancel order")
        buyer.locator("#poCancelGo").click()
        expect(buyer.locator("#poChangeNote")).to_contain_text("reason is needed")
        buyer.locator("#poChangeReason").fill("The plant no longer needs it")
        buyer.locator("#poCancelGo").click()
        order_header = buyer.locator(".suite-object").filter(has=buyer.get_by_role("heading", level=1))
        expect(order_header.locator(".rec-head").get_by_text("Cancelled", exact=True)).to_be_visible()
        expect(buyer.locator("#toastHost")).to_contain_text("View order activity")
        expect(buyer.locator("#poCancelOpen")).to_have_count(0)
        expect(buyer.locator("#appContent")).to_contain_text("The plant no longer needs it")

        # part of the other order has arrived: it cannot be cancelled, what is still to come can be closed
        buyer.goto(f"{URL}/#/purchase-orders/PO-OC-2")
        buyer.get_by_role("tab", name="Documents", exact=True).click()
        expect(buyer.get_by_role("link", name="PO-OC-2-v1.pdf", exact=True)).to_be_visible()
        expect(buyer.locator("#poCancelOpen")).to_have_count(0)
        order_action(buyer, "Close balance")
        buyer.locator("#poChangeReason").fill("The supplier stopped making it")
        buyer.locator("#poCloseGo").click()
        expect(buyer.locator("#toastHost")).to_contain_text("balance closed")
        buyer.get_by_role("tab", name="Terms & supplier").click()
        terms = buyer.get_by_role("tabpanel", name="Terms & supplier", exact=True)
        terms.get_by_text("Delivery details", exact=True).click()
        expect(terms.get_by_text("Nothing to come", exact=True)).to_be_visible()
        assert db.execute(text("select short_closed_qty from po_line where po_no = 'PO-OC-2'")).scalar_one() == 6

        # an approver sees the versions and compares them before deciding, like anyone who opens the order (block 7)
        approver = open_app(browser, LAPTOP)
        sign_in(approver, company.emails["Approver"])
        track_reads: list[str] = []

        def record_track(url: str) -> None:
            destination = urlsplit(url)
            if destination.path == "/api/track":
                track_reads.extend(parse_qs(destination.query).get("no", []))

        approver.on("request", lambda r: record_track(r.url))
        approver.goto(f"{URL}/#/purchase-orders/PO-OC-2")
        approver.get_by_role("tab", name="History", exact=True).click()
        version_panel = approver.get_by_role("tabpanel", name="History", exact=True)
        version_panel.get_by_text("Compare order versions", exact=True).click()
        expect(version_panel.get_by_role("heading", name="Versions", exact=True)).to_be_visible()
        expect(version_panel.get_by_role("button", name="Compare", exact=True)).to_be_visible()
        expect(approver.locator("#poCmpOut")).to_contain_text("nothing to compare yet")  # one version so far
        approver.get_by_role("tab", name="Documents", exact=True).click()
        documents = approver.get_by_role("tabpanel", name="Documents", exact=True)
        expect(documents.get_by_role("row").filter(has_text="Invoice")).to_contain_text("None yet")
        assert "PO-OC-2" not in track_reads

        # A store person sees delivery quantities and can switch to delivery history.
        store = open_app(browser, LAPTOP)
        sign_in(store, company.emails["Store"])
        store_reads: list[str] = []
        store.on("request", lambda r: store_reads.append(urlsplit(r.url).path))
        store.goto(f"{URL}/#/purchase-orders/PO-OC-2")
        expect(store.get_by_text("You see the delivery view of this order.", exact=True)).to_be_visible()
        items = store.get_by_role("table", name="Order items", exact=True)
        quantities = items.get_by_role("row").filter(has_text="Bearing").locator("td.num")
        expect(quantities).to_have_text(["10 pcs", "4 pcs", "0 pcs", "0 pcs"])
        store.get_by_role("tab", name=re.compile(r"^Deliveries\b")).click()
        expect(store.get_by_role("table", name="Deliveries", exact=True)).to_be_visible()
        expect(store.get_by_role("tab", name="Documents", exact=True, include_hidden=True)).to_have_count(0)
        for action in ("Revise order", "Cancel order", "Close balance"):
            expect(store.get_by_role("button", name=action, exact=True, include_hidden=True)).to_have_count(0)
        assert "/api/purchase-orders/PO-OC-2/price-variance" not in store_reads
        # the refusals asked for above (a missing reason) are the only failed requests
        assert [x for x in buyer.problems if "409" not in x] == [] and store.problems == []  # type: ignore[attr-defined]
        assert approver.problems == []  # type: ignore[attr-defined]
    finally:
        clear_stock_and_approvals(company)
