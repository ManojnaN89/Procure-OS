"""The Invoices screen in a browser: the blocked list is the matching exceptions screen, with the reason and the next action."""

import re
from decimal import Decimal
from typing import Any

from playwright.sync_api import expect
from test_invoices import BUYER_GSTIN, S1_GSTIN, TODAY, _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_main_ui import LAPTOP, open_app, record_rows, sign_in
from test_orders import shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures

from p2p.invoices import service as invoices
from p2p.platform import users

D = Decimal


def test_a_price_hold_is_not_on_finance_on_hold_tab_and_open_lists_it_with_its_reason_and_who_it_waits_for(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = f"ap{sfx}@x.example"
    users.create_user(slug, ap, PASSWORD, "An AP Clerk", "AP")
    # a price 6% over the order price: held, and the fix is a corrected invoice from the supplier
    price_po, logins = _goods(ledger, qty="10", price="1000")
    blocked = _invoice(ledger, price_po, "10", "1060", number="INV-PRICE")
    # a clean invoice for the same supplier: it must not appear on the On hold tab
    clean_po, _ = _goods(ledger, qty="11", price="100", logins=logins)
    clean = _invoice(ledger, clean_po, "11", "100", number="INV-CLEAN")
    assert (blocked.status, clean.status) == ("blocked", "approved")

    page = open_app(browser, LAPTOP)
    sign_in(page, ap)
    page.goto(f"{URL}/#/invoices")
    views = page.get_by_role("group", name="Invoice views")
    expect(views.locator(":scope > button")).to_have_count(
        6
    )  # Open, New, On hold, Waiting for goods, To pay, All (last)
    views.locator('[data-s="hold"]').click()
    # a price hold is the buyer's (owner 9 Dec, w4 leftovers): not on Finance's On hold tab, but in Open
    expect(page.locator("#tableWrap")).not_to_contain_text(blocked.no)
    expect(page.locator("#tableWrap")).not_to_contain_text(clean.no)
    views.locator('[data-s="open"]').click()

    row = record_rows(page, "Invoices").filter(has_text=blocked.no)
    expect(row).to_have_count(1)
    # a price hold sits with the buyer: plain "On hold", the reason on hover, View and no Follow up
    expect(row).to_contain_text("On hold")
    expect(row.locator("[title*='Price above the order']").first).to_be_visible()
    expect(row.get_by_role("button", name="View")).to_be_visible()
    # opening it shows why in one sentence, the flag with the percent, and the match result per line
    row.get_by_role("button", name=re.compile(blocked.no)).click()
    expect(page).to_have_url(re.compile(rf"#/invoices/{blocked.no}$"))
    # the trail's Match step says who the hold waits for; the flag beside it carries the figures
    expect(page.locator(".fin-trail-card [aria-current='step']")).to_contain_text("Price above the order")
    expect(page.locator(".fin-status-line")).to_contain_text("On hold")
    match = page.get_by_role("table", name="Checks", exact=True)
    expect(match.get_by_text(re.compile(r"^6(\.\d+)?% over$"))).to_be_visible()
    expect(page.get_by_role("tabpanel")).to_have_count(1)
    page.get_by_role("tab", name=re.compile(r"^Items")).click()
    expect(page.get_by_role("tabpanel", name=re.compile(r"^Items"))).to_be_visible()
    expect(match).to_be_hidden()
    page.get_by_role("tab", name="History").click()
    expect(page.get_by_text("Held: Price above the order")).to_be_visible()
    assert page.problems == []  # type: ignore[attr-defined]


def test_the_list_gives_a_next_action_for_a_blocked_invoice_and_none_for_the_others(
    ledger: Any, outbox: Outbox
) -> None:  # noqa: F811
    from fastapi.testclient import TestClient
    from test_invoices import _headers

    from p2p.main import app

    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP Clerk", "AP")
    po_no, logins = _goods(ledger, qty="10", price="1000")
    blocked = _invoice(ledger, po_no, "10", "1060", number="INV-A")
    clean_po, _ = _goods(ledger, qty="11", price="100", logins=logins)
    clean = _invoice(ledger, clean_po, "11", "100", number="INV-B")

    listed = {r["id"]: r for r in TestClient(app).get("/api/invoices", headers=_headers(slug, ap, "AP")).json()}

    assert listed[blocked.no]["next_action"] == "Ask the supplier for a corrected invoice"
    assert listed[clean.no]["next_action"] is None


def test_a_credit_note_a_note_without_an_invoice_and_a_cancelled_duplicate_open_their_record_page(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = f"ap{sfx}@x.example"
    users.create_user(slug, ap, PASSWORD, "An AP Clerk", "AP")
    po_no, _ = _goods(ledger, qty="10", price="100")
    original = _invoice(ledger, po_no, "10", "100", number="INV-ORIG")
    duplicate = _invoice(ledger, po_no, "10", "100", number="INV-ORIG")
    assert duplicate.status == "cancelled"
    note = invoices.InvoiceIn(
        supplier_code="S1", supplier_invoice_no="CN-HDR", invoice_date=TODAY, type="credit_note", lines=[],
        supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN, taxable=D("1000.00"), igst=D("180.00"), total=D("1180.00"),
    )  # fmt: skip
    header_note = invoices.enter_invoice(ledger, note, 1, as_of=TODAY)
    linked_note = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="CN-LINKED", invoice_date=TODAY, type="credit_note",
            ref_invoice_no=original.no, lines=[invoices.InvLine(po_no, 1, D("1"), D("100"))],
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip

    page = open_app(browser, LAPTOP)
    sign_in(page, ap)
    for record in (duplicate, header_note, linked_note):
        page.goto(f"{URL}/#/invoices/{record.no}")
        expect(page.locator(".fin-status-line")).to_be_visible()
        expect(page.get_by_text("This page could not load")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]


def _wait_for(page: Any, ready: Any, seconds: int = 10) -> None:
    for _ in range(seconds * 10):
        if ready():
            return
        page.wait_for_timeout(100)
    raise AssertionError("the page did not get there")


def test_saving_an_invoice_while_the_totals_preview_is_in_flight_drops_that_preview(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = f"ap{sfx}@x.example"
    users.create_user(slug, ap, PASSWORD, "An AP Clerk", "AP")
    po_no, _ = _goods(ledger, qty="5", price="100")

    page = open_app(browser, LAPTOP)
    sign_in(page, ap)
    held: list[Any] = []  # preview requests the test keeps in flight until it lets them go
    page.route("**/api/invoicing/preview*", lambda route: held.append(route))
    page.goto(f"{URL}/#/invoices/new?po={po_no}")
    page.locator(".il-qty").first.fill("5")
    _wait_for(page, lambda: held)  # the preview is now in flight
    page.locator("#invNo").fill("INV-1")
    page.locator("summary", has_text="Tax and document details").click()
    page.locator("#invSG").fill("NOT-A-GSTIN")  # the save is refused, so the form stays
    page.get_by_role("button", name="Save and match").click()
    expect(page.locator("#invNote")).to_contain_text("not a valid GSTIN")

    held.pop(0).continue_()  # the old preview answers after the save
    page.wait_for_timeout(600)
    totals = page.locator("#invEntryTotals")
    expect(totals).not_to_contain_text("Invoice total")  # its answer is dropped: it does not paint over the form
    expect(totals).to_contain_text("Updating totals")
    _wait_for(page, lambda: held)  # the totals are asked again for the form as it stands
    held.pop(0).continue_()
    expect(totals).to_contain_text("Invoice total")
    assert [p for p in page.problems if "422" not in p] == []  # type: ignore[attr-defined]  # the refused save


def test_finance_withdraws_the_approval_of_an_invoice_with_a_reason_and_the_record_shows_it_blocked(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    from test_payments import _people, _two_suppliers  # noqa: PLC0415

    _people(ledger)
    _, invoice = _two_suppliers(ledger)  # approved, against an order, in no run
    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")
    page.goto(f"{URL}/#/invoices/{invoice}")
    page.locator(".rec-std-head").get_by_text("More", exact=True).click()
    page.get_by_role("button", name="Withdraw approval", exact=True).click()

    # when Finance says why, then the record is blocked and shows the reason
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading")).to_contain_text("Withdraw the approval")
    dialog.get_by_label("Reason").fill("keyed with the wrong quantity")
    dialog.get_by_role("button", name="Confirm", exact=True).click()
    expect(page.locator(".fin-status-line")).to_contain_text("On hold")
    expect(page.locator(".fin-status-line")).to_contain_text("Approval withdrawn: keyed with the wrong quantity")
    expect(page.locator("#invWithdraw")).to_have_count(0)  # a blocked invoice has no approval to take back
    assert page.problems == []  # type: ignore[attr-defined]
