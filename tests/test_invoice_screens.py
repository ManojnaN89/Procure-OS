"""The Invoices screen in a browser: the blocked list is the matching exceptions screen, with the reason and the next action."""

import re
from typing import Any

from playwright.sync_api import expect
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_main_ui import LAPTOP, open_app, record_rows, sign_in
from test_orders import shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures

from p2p.platform import users


def test_the_on_hold_tab_lists_each_held_invoice_with_its_reason_and_who_it_waits_for(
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
    expect(views.locator(":scope > button")).to_have_count(3)  # New, On hold, All (last)
    views.locator('[data-s="hold"]').click()

    row = record_rows(page, "Invoices")
    expect(row).to_have_count(1)
    expect(row).to_contain_text(blocked.no)
    expect(row).to_contain_text("Price above the order")
    expect(row).to_contain_text("Supplier")  # waiting for
    expect(row.get_by_role("button", name="Follow up")).to_be_visible()
    expect(page.locator("#tableWrap")).not_to_contain_text(clean.no)
    # opening it shows why in one sentence, the flag with the percent, and the match result per line
    row.get_by_role("button", name=re.compile(blocked.no)).click()
    expect(page).to_have_url(re.compile(rf"#/invoices/{blocked.no}$"))
    # the trail's Match step says who the hold waits for; the flag beside it carries the figures
    expect(page.locator(".rec-std-trail [aria-current='step']")).to_contain_text("Waiting for Supplier")
    expect(page.get_by_text(re.compile(r"^Price above the order by 6% \(allowed 2%\)$"))).to_be_visible()
    match = page.get_by_role("table", name="Three-way match", exact=True)
    expect(match.get_by_text("Price above tolerance", exact=True)).to_be_visible()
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
