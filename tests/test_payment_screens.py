"""The payment run page in a browser: Finance settles a run from the bank's statement, and what does not match is listed."""

from datetime import date
from typing import Any

from playwright.sync_api import expect
from sqlalchemy import text
from test_bank_statement import HEAD, _run
from test_invoices import ledger  # noqa: F401 - fixture
from test_main_ui import LAPTOP, open_app, sign_in
from test_orders import _headers, shop  # noqa: F401 - fixture
from test_payments import _approve, _due_on, _people, _propose, _two_suppliers, client
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import runs
from p2p.platform import audit, company_state


def _upload(page: Any, csv: str) -> None:
    page.get_by_label("Bank statement CSV", exact=True).set_input_files(
        {"name": "statement.csv", "mimeType": "text/csv", "buffer": csv.encode()}
    )
    page.get_by_role("button", name="Import and reconcile", exact=True).click()


def test_finance_can_find_an_approved_invoice_and_see_past_the_payment_window(
    ledger: Any,
    server: Any,
    browser: Any,
) -> None:
    finance, _, _ = _people(ledger)
    _, invoice = _two_suppliers(ledger)
    _due_on(ledger, invoice, date(2027, 1, 13))
    headers = _headers(ledger.info["slug"], finance, "Finance")
    response = client.get("/api/payment-runs/due?on=2026-11-06&window=7&include_later=true", headers=headers)
    assert response.status_code == 200
    later = response.json()["later"]
    assert (later["count"], later["first_due_date"], later["total"], later["window_days"]) == (
        1,
        "2027-01-13",
        "1180.00",
        68,
    )
    assert response.json()["due"] == []

    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")
    page.goto(f"{URL}/#/invoices?tab=all")
    expect(page.locator(f'[data-id="{invoice}"]')).to_be_visible()  # approved invoices are found under All
    page.locator('[data-filter-key="new"]').click()
    expect(page.get_by_text("Nothing new to confirm", exact=True)).to_be_visible()

    page.goto(f"{URL}/#/payments/due?on=2026-11-06&window=7")
    expect(page.get_by_text("1 invoice due later", exact=False)).to_be_visible()
    page.get_by_role("link", name="Show all due").click()
    expect(page.locator("#runWindow")).to_have_value("68")
    expect(page.get_by_role("table", name="Due for payment")).to_contain_text(invoice)
    expect(page.locator("#planRun")).to_be_disabled()
    expect(page.locator("#nav-payments").get_by_text("Bank Verification", exact=True)).to_have_count(0)


def test_a_proposed_run_shows_its_stage_and_waits_for_a_bank_file(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,
) -> None:
    finance, approver, _ = _people(ledger)
    _, invoice = _two_suppliers(ledger)
    on = date(2026, 11, 12)
    pin_today(on)
    _due_on(ledger, invoice, on)
    run = _propose(ledger, finance, on)
    headers = _headers(ledger.info["slug"], approver, "Approver")
    items = client.get("/api/decisions", headers=headers).json()["items"]
    assert any(item["kind"] == "payment_run.approve" and item["record"] == run for item in items)

    company_state.move(ledger.info["slug"], "live", actor=audit.SYSTEM, reason="browser test company", path="demo")
    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")
    page.goto(f"{URL}/#/payments/{run}")
    expect(page.locator('[aria-current="step"] .stage-name')).to_have_text("Proposed")
    expect(page.locator("#importStmt")).to_have_count(0)
    _approve(ledger, outbox, run, approver)
    page.reload()
    expect(page.locator('[aria-current="step"] .stage-name')).to_have_text("Approved")
    expect(page.locator("#importStmt")).to_have_count(0)
    runs.generate_file(ledger, run, finance)
    page.reload()
    expect(page.get_by_role("button", name="Import and reconcile", exact=True)).to_be_visible()


def test_finance_imports_the_statement_and_the_matching_run_is_settled(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    run, _, pay_no, _, _ = _run(ledger, outbox)
    # a working company: a new one starts in setup, where the screens lock the statement import
    company_state.move(ledger.info["slug"], "live", actor=audit.SYSTEM, reason="browser test company", path="demo")
    page = open_app(browser, LAPTOP)
    sign_in(page, f"fin{ledger.info['sfx']}@x.example")
    page.goto(f"{URL}/#/payments/{run}")

    # a statement with a wrong amount: nothing is settled and the line is listed for a person
    expect(page.get_by_role("button", name="Import and reconcile", exact=True)).to_be_visible()
    _upload(page, HEAD + f"2026-11-05,UTR1,{pay_no},1179.00,\n")
    expect(page.locator("#stmtResult")).to_contain_text("0 payments settled")
    expect(page.locator("#stmtResult")).to_contain_text("the amount differs")
    assert ledger.execute(text("select status from payment_run")).scalar_one() == "file_generated"

    # the right statement settles the payment and the page shows it
    _upload(page, HEAD + f"2026-11-05,UTRSCREEN1,{pay_no},1180.00,\n")
    settled = page.get_by_role("row").filter(has_text="Settled by the bank")
    settled.locator("summary").first.click()
    expect(settled.get_by_text("UTRSCREEN1", exact=True)).to_be_visible()
    ledger.rollback()
    assert ledger.execute(text("select status from payment_run")).scalar_one() == "paid"
    assert page.problems == []  # type: ignore[attr-defined]


def test_the_import_panel_is_not_offered_to_someone_who_cannot_record_payments(
    ledger: Any,
    outbox: Outbox,
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    run, _, _, _, _ = _run(ledger, outbox)
    page = open_app(browser, LAPTOP)
    sign_in(page, f"pur{ledger.info['sfx']}@x.example")  # the named approver does not propose or pay runs
    page.goto(f"{URL}/#/payments/{run}")

    expect(page.locator(".suite-object").get_by_text(run, exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Import and reconcile", exact=True, include_hidden=True)).to_have_count(0)
