"""An emailed invoice draft that has no lines: AP is sent to manual entry, which starts from the draft's header.

Also here: importing a supplier statement from the Reconciliation page raises no page error."""

import json
from typing import Any

from playwright.sync_api import expect
from sqlalchemy import text
from test_web_shell import LAPTOP, URL, Company, browser, company, open_page, server, sign_in  # noqa: F401 - fixtures


def _draft_without_lines(c: Company) -> int:
    proposal = {
        "invoice_number": "WIS/2627/1184", "invoice_date": "2026-12-09", "doc_type": "invoice", "taxable": "37065.60",
        "lines": [], "problems": [],
    }  # fmt: skip
    return int(
        c.db.execute(
            text(
                "insert into invoice_draft (source, filename, status, path, proposal, received_on) "
                "values ('email', 'WIS-2627-1184.pdf', 'needs_person', 'none', cast(:p as jsonb), '2026-12-09') returning id"
            ),
            {"p": json.dumps(proposal)},
        ).scalar_one()
    )


def test_given_a_draft_with_no_lines_when_ap_opens_it_then_manual_entry_starts_from_its_header(
    company: Company, browser: Any
) -> None:
    draft = _draft_without_lines(company)
    company.db.commit()
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["AP"])

    page.goto(f"{URL}/#/invoices?draft={draft}")
    page.get_by_role("tab", name="Lines").click()
    expect(page.get_by_text("No lines were read")).to_be_visible()
    page.get_by_role("link", name="Enter manually from this draft").click()

    expect(page).to_have_url(f"{URL}/#/invoices/new?fromDraft={draft}")
    expect(page.locator("#blNo")).to_have_value("WIS/2627/1184")
    expect(page.locator("#blDate")).to_have_value("9 Dec 2026")
    expect(page.locator(".bl-price")).to_have_value("37065.60")
    assert page.errors == []  # type: ignore[attr-defined]


def test_given_a_draft_with_no_lines_when_ap_presses_the_main_button_then_it_opens_manual_entry(
    company: Company, browser: Any
) -> None:
    draft = _draft_without_lines(company)
    company.db.commit()
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["AP"])

    page.goto(f"{URL}/#/invoices?draft={draft}")
    page.get_by_role("button", name="Enter manually").click()

    expect(page).to_have_url(f"{URL}/#/invoices/new?fromDraft={draft}")
    expect(page.locator("#blNo")).to_have_value("WIS/2627/1184")


def test_given_a_supplier_when_ap_imports_a_statement_then_the_comparison_opens_without_a_page_error(
    company: Company, browser: Any
) -> None:
    company.db.execute(
        text(
            "insert into supplier (code, legal_name, status) values ('S1', 'Alpha Castings', 'active') on conflict do nothing"
        )
    )
    company.db.commit()
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["AP"])

    page.goto(f"{URL}/#/reconciliation?view=statements")
    page.get_by_role("button", name="Import", exact=True).click()
    page.locator("#stmtSupplierPick").fill("Alpha")
    page.get_by_role("option", name="Alpha Castings").click()
    csv = b"date,type,document_no,amount,reference\n2026-12-01,invoice,INV-1,1000.00,\n"
    page.locator("#stmtFile").set_input_files(files=[{"name": "s.csv", "mimeType": "text/csv", "buffer": csv}])
    page.locator("#stmtGo").click()

    expect(page.get_by_text("Statement comparison ready")).to_be_visible()
    expect(page.get_by_role("button", name="Mark explained")).to_be_visible()  # the panel's footer got its form
    assert page.errors == []  # type: ignore[attr-defined]
