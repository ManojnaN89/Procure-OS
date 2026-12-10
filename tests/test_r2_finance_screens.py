"""The Finance screens of the 11 Dec decisions in a browser: invoice list and record, Payments tabs, Reconciliation tabs."""

import re
from typing import Any

from playwright.sync_api import expect
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_main_ui import LAPTOP, open_app, record_rows, sign_in
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _people
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures


def test_the_invoice_list_opens_on_open_with_a_total_row_and_a_price_hold_that_sits_with_the_buyer(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    # given a price hold (6% over the order) and a clean invoice
    finance, _, _ = _people(ledger)
    price_po, logins = _goods(ledger, qty="10", price="1000")
    held = _invoice(ledger, price_po, "10", "1060", number="INV-HOLD")
    clean_po, _ = _goods(ledger, qty="11", price="100", logins=logins)
    clean = _invoice(ledger, clean_po, "11", "100", number="INV-CLEAN")
    assert (held.status, clean.status) == ("blocked", "approved")

    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")
    page.goto(f"{URL}/#/invoices")

    # when the list opens, then it is on Open and the tabs read Open, New, On hold, Waiting for goods, To pay, All
    views = page.get_by_role("group", name="Invoice views")
    expect(views.locator(":scope > button")).to_have_count(6)
    expect(views.locator('[aria-pressed="true"]')).to_contain_text("Open")
    expect(views.locator('[data-s="waiting"]')).to_contain_text("Waiting for goods")
    table = page.get_by_role("table", name="Invoices", exact=True)
    expect(record_rows(page, "Invoices")).to_have_count(2)
    expect(table.locator("tfoot")).to_contain_text("Total")
    expect(table.locator("thead")).to_contain_text("Supplier's no.")

    # then a price hold is plain "On hold" with View (it sits with the buyer): no pill, no Follow up
    row = record_rows(page, "Invoices").filter(has_text=held.no)
    expect(row).to_contain_text("On hold")
    expect(row.locator(".pill")).to_have_count(0)
    expect(row.get_by_role("button", name="View")).to_be_visible()
    expect(row.get_by_role("button", name="Follow up")).to_have_count(0)
    # and the supplier filter is one select beside the search
    expect(page.get_by_role("combobox", name="Supplier", exact=True)).to_be_visible()

    # when it is opened, then the trail card says it is on hold and shows no Finance button
    row.get_by_role("button", name=re.compile(held.no)).click()
    expect(page).to_have_url(re.compile(rf"#/invoices/{held.no}$"))
    expect(page.locator(".fin-trail-card")).to_be_visible()
    expect(page.locator(".fin-status-line")).to_contain_text("On hold")
    expect(page.locator(".fin-status-line .btn-primary")).to_have_count(0)
    # Checks is the first tab, one line per check, and the ways to clear the hold are rows with who decides
    expect(page.get_by_role("tab").first).to_contain_text("Checks")
    expect(page.get_by_role("table", name="Checks", exact=True).locator("tbody tr")).not_to_have_count(0)
    ways = page.get_by_role("table", name="Ways to clear the hold", exact=True)
    expect(ways.locator("tbody tr")).to_have_count(3)
    expect(ways.get_by_role("columnheader", name="Who decides")).to_be_visible()
    assert page.problems == []  # type: ignore[attr-defined]


def test_payments_has_one_tab_row_and_reconciliation_names_goods_against_invoices(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    _people(ledger)
    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")

    # Payments: one tab row of four, the runs list opens on what needs a person (here nothing, so All)
    page.goto(f"{URL}/#/payments?view=runs")
    tabs = page.get_by_role("tablist", name="Payments sections")
    expect(tabs.get_by_role("tab")).to_have_text(
        [
            re.compile(r"^To pay"),
            re.compile(r"^Payment runs"),
            re.compile(r"^Tax at source"),
            re.compile(r"^Bank account checks"),
        ]
    )
    expect(page.get_by_role("table", name="Payment runs", exact=True)).to_be_visible()
    page.get_by_role("tab", name=re.compile(r"^Tax at source")).click()
    expect(page.get_by_role("cell", name="No tax at source waits for you.")).to_be_visible()
    page.get_by_role("tab", name=re.compile(r"^Bank account checks")).click()
    expect(page.get_by_role("cell", name="No bank account change waits for a check.")).to_be_visible()

    # Reconciliation: one tab row of five checks, the month's progress beside the title
    page.goto(f"{URL}/#/reconciliation?view=goods")
    expect(page.get_by_role("heading", name="Reconciliation", level=1)).to_be_visible()
    expect(page.locator("[data-rec-strip]")).to_contain_text("checks done")
    tabs = page.get_by_role("tablist", name="Reconciliation checks")
    expect(tabs.get_by_role("tab")).to_have_text(
        [
            re.compile(r"^Supplier statements"),
            re.compile(r"^GST credit check"),
            re.compile(r"^Goods vs invoices"),
            re.compile(r"^Bank lines"),
            re.compile(r"^Small supplier payments"),
        ]
    )
    expect(
        page.get_by_role("group", name="Goods against invoices").get_by_role(
            "button", name=re.compile("No invoice yet")
        )
    ).to_be_visible()
    expect(
        page.get_by_role("group", name="Goods against invoices").get_by_role("button", name=re.compile("No goods yet"))
    ).to_be_visible()
    page.get_by_role("tab", name=re.compile(r"^Bank lines")).click()
    expect(page.get_by_role("group", name="Bank lines")).to_be_visible()
    assert page.problems == []  # type: ignore[attr-defined]
