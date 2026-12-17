"""The Negotiation tab of the RFQ page in a browser, end to end: draft the next round, the leak guard refuses a
competitor's figure, send, the buyer keys in a supplier's answer, the round columns update and the award plan opens."""

from typing import Any

from playwright.sync_api import expect
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_main_ui import LAPTOP, open_app, sign_in
from test_negotiation_round import FIRST, _three_items
from test_orders import shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures
from test_web_shell import URL, browser, server  # noqa: F401 - fixtures


def _counter_offers(shop: Session, rfq: str) -> int:
    shop.rollback()
    return int(shop.execute(text("select count(*) from rfq_counter_offer where rfq_no = :n"), {"n": rfq}).scalar_one())


def test_the_buyer_drafts_sends_and_records_a_round_and_opens_the_award_plan(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    server: Any,
    browser: Any,  # noqa: F811
) -> None:
    # Given an RFQ with three items and quotes from three suppliers
    rfq = _three_items(shop, outbox)
    # the band of the buyer's own orders reaches these values, so no approval of the plan is needed before sending
    shop.execute(text("update approval_rule set approver_chain = 'auto' where rule_code = 'PO-01'"))
    shop.commit()
    _sender(shop)  # the buyer who sends: the login is made once per company
    email = f"sender{shop.info['sfx']}@x.example"
    competitor = FIRST["S2"][2]  # Deccan's price for the bearing: Shree must never be shown it

    page = open_app(browser, LAPTOP)
    sign_in(page, email)
    page.goto(f"{URL}/#/rfqs/{rfq}?tab=negotiation")
    tab = page.locator("[data-neg2]")
    expect(tab).to_be_visible()

    # When the buyer drafts the next round
    page.get_by_role("button", name="Draft round").click()
    panel = page.locator("#negotiationV2Panel")
    expect(panel).to_be_visible()
    messages = panel.locator("textarea")
    assert messages.count() >= 1

    # Then a message that quotes a competitor's figure is refused, and nothing goes out
    first = messages.first
    first.fill(first.input_value() + f"\n\nSomeone else offered Rs {competitor} for the bearing.")
    panel.get_by_role("button", name="Send round").click()
    expect(page.locator(".toast, [role=alert], [data-toast]").filter(has_text="price")).to_be_visible()
    expect(panel).to_be_visible()
    assert _counter_offers(shop, rfq) == 0

    # And the plain message goes
    first.fill(first.input_value().split("\n\nSomeone else")[0])
    panel.get_by_role("button", name="Send round").click()
    expect(panel).to_be_hidden()
    assert _counter_offers(shop, rfq) >= 1

    # When the buyer keys in a supplier's answer by hand (a lower price on every item)
    before = tab.locator("[data-neg2-item]").first.inner_text()
    page.get_by_role("button", name="Record reply").first.click()
    form = page.locator("#negotiationV2Panel")
    for field in form.locator("input[type=number][step='0.01']").all():
        field.fill("10")
    form.get_by_role("button", name="Record reply").click()
    expect(form).to_be_hidden()

    # Then the round column shows the answer, and the award plan is there to open
    expect(tab.locator("[data-neg2-item]").first).not_to_have_text(before)
    expect(tab.locator("[data-neg2-held]")).to_have_count(0)  # lower prices need no decision from the buyer
    plan = tab.locator("[data-neg2-plan]")
    expect(plan).to_be_visible()
    expect(plan).to_contain_text("Total with freight")
    assert [p for p in page.problems if "422" not in p] == []  # type: ignore[attr-defined]  # the refused leak is a 422
