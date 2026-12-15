"""The bank document on screen: the buyer reads a cheque into the bank change form (a draft, nothing saved), and Finance
checks a pending change against the document that came with it. Given, when, then in each test. All names and numbers
are invented."""

from typing import Any

from playwright.sync_api import expect
from sqlalchemy import text
from test_autopilot_supplier_controls import People, client, people  # noqa: F401 - fixtures
from test_bank_proof import cheque_png
from test_main_ui import LAPTOP, open_app, sign_in
from test_sourcing import db  # noqa: F401 - fixture
from test_web_shell import URL, browser, no_sideways_scroll, server, shot  # noqa: F401 - fixtures

from p2p.platform import audit, company_state


def test_the_buyer_reads_a_cheque_into_the_bank_change_and_finance_checks_it_against_the_document(
    people: People,  # noqa: F811
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    p = people
    sfx = p.db.info["sfx"]
    p.db.execute(text("update supplier set legal_name = 'Asha Tools Private Limited' where code = 'S1'"))
    p.db.commit()
    company_state.move(p.slug, "live", actor=audit.SYSTEM, reason="browser test company", path="demo")
    cheque = {"name": "cheque.png", "mimeType": "image/png", "buffer": cheque_png()}

    # when the buyer picks a cheque on the bank change form, then the fields are filled and the name is compared
    buyer = open_app(browser, LAPTOP)
    sign_in(buyer, f"b{sfx}@x.example")
    buyer.goto(f"{URL}/#/vendors/S1")
    buyer.get_by_role("tab", name="Bank", exact=True).click()
    buyer.get_by_role("button", name="Ask to change the account", exact=True).click()
    buyer.get_by_label("Read from cheque or bank letter").set_input_files(cheque)
    expect(buyer.locator("[data-bank-draft]")).to_contain_text("The name on the document matches the legal name")
    expect(buyer.get_by_label("New account number")).to_have_value("123456789012")
    expect(buyer.get_by_label("IFSC", exact=True)).to_have_value("SYNB0000123")
    buyer.get_by_label("Read from cheque or bank letter").evaluate("el => el.scrollIntoView({ block: 'start' })")
    shot(buyer, "bank-document-draft")
    assert no_sideways_scroll(buyer)

    # then nothing is saved until the form is sent
    assert p.db.execute(text("select count(*) from supplier_bank_candidate")).scalar_one() == 0
    assert buyer.problems == []  # type: ignore[attr-defined]

    # when the buyer sends the change, then the cheque goes with it as its proof
    buyer.get_by_label("Reason for the change").fill("Moved to Synthetic Bank")
    buyer.get_by_role("button", name="Request bank change", exact=True).click()
    expect(buyer.get_by_text("Bank account saved").first).to_be_visible()
    p.db.rollback()
    evidence = p.db.execute(text("select evidence_document_id from supplier_bank_candidate")).scalar_one()
    assert evidence is not None

    # and Finance can read that pending change against the document that came with it
    finance = open_app(browser, LAPTOP)
    sign_in(finance, f"f{sfx}@x.example")
    finance.goto(f"{URL}/#/payments?view=bank")
    expect(finance.get_by_role("table", name="Bank account checks")).to_contain_text("Asha Tools")
    shot(finance, "bank-account-checks-list")
    finance.get_by_role("link", name="Verify", exact=True).click()
    finance.get_by_role("button", name="Check the document", exact=True).click()
    result = finance.locator("[data-doc-check-result]")
    expect(result).to_contain_text("Account on document")
    expect(result.locator("dd").nth(0)).to_have_text("Yes")
    expect(result.locator("dd").nth(1)).to_have_text("Yes")
    expect(result.locator("dd").nth(2)).to_have_text("Match")
    shot(finance, "bank-document-check")
    assert finance.problems == []  # type: ignore[attr-defined]
