"""Price variance bands on an invoice (owner decision 3 Dec 2026).

Up to the 2% tolerance (and Rs 500) the price matches by rule. Above it, up to 5% and Rs 25,000 more, the order's buyer
accepts the variance with a reason: the buyer is then the invoice approver, never the payer, so the manager can still
sign the payment run. Above that the variance cannot be accepted on the invoice: the buyer amends the order (a manager
approves the amendment) and the invoice matches again clean, or the supplier is asked for a corrected invoice or a
credit note. Every decision says why in words in the audit log.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.invoices import release, runs, tolerance_log
from p2p.invoices import service as invoices
from p2p.orders import invoice_price
from p2p.platform import proposals, users

D = Decimal


def _bands(world: Session) -> int:
    """The bands as versioned rule rows, a buyer with a person behind the login, the match rule approving clean
    invoices, and an AP login. Returns the AP login."""
    sfx = world.info["sfx"]
    x = world.execute
    x(
        text(
            "update approval_rule set max_value = 25000, approver_chain = 'buyer', max_pct = 5 where rule_code = 'VAR-01'"
        )
    )
    x(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('VAR-02', 'price_variance', 25000.01, 999999999, 'ANY', 'ANY', 'ANY', 'amend', 1, '2024-11-01'), "
            "('POA-01', 'po_amendment', 0, 999999999, 'ANY', 'ANY', 'ANY', 'procurement_head', 1, '2024-11-01')"
        )
    )
    x(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, email, active) "
            "values ('U6', 'A Buyer', 'Buyer', 'PUR', 'U5', :e, true)"
        ),
        {"e": f"buyer{sfx}@x.example"},
    )
    x(
        text(
            "insert into app_setting (key, value) values ('clean_match_approver', 'rule') on conflict (key) do update set value = 'rule'"
        )
    )
    world.commit()
    return users.create_user(world.info["slug"], f"ap{sfx}@x.example", PASSWORD, "Ap Asha", "AP")


def _order(world: Session) -> tuple[str, dict[str, int]]:
    po_no, logins = _goods(world, qty="10", price="1000")
    world.execute(text("update po set buyer = 'U6' where no = :p"), {"p": po_no})  # the buyer made the order
    world.commit()
    return po_no, logins


def _said(world: Session, no: str, action: str) -> str:
    return str(
        world.execute(
            text("select reason from audit_event where entity = 'invoice' and entity_id = :n and action = :a "
                 "order by id desc limit 1"),
            {"n": no, "a": action},
        ).scalar_one()
    )  # fmt: skip


def test_a_price_1_5_percent_above_the_order_matches_by_rule(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ap = _bands(ledger)
    po_no, _ = _order(ledger)

    done = _invoice(ledger, po_no, "10", "1015", number="B-1", user=ap)

    assert (done.status, done.result) == ("approved", "within_tolerance")
    assert ledger.execute(text("select approved_by from invoice where no = :n"), {"n": done.no}).scalar() is None
    said = _said(ledger, done.no, "invoice.within_tolerance")
    assert said.startswith(
        f"Invoice ₹ 150.00 above {po_no} (1.5%): within the 2% / ₹ 500.00 tolerance, accepted automatically"
    )


def test_every_acceptance_within_tolerance_is_listed_however_small(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ap = _bands(ledger)
    po_no, _ = _order(ledger)

    done = _invoice(ledger, po_no, "10", "1001", number="B-6", user=ap)  # Rs 10 more

    assert done.status == "approved"
    listed = tolerance_log.accepted(ledger, date(2000, 1, 1), date(2100, 1, 1))
    (item,) = [i for i in listed["items"] if i["invoice"] == done.no]
    assert (item["supplier"], item["po"], item["amount"], item["pct"]) == ("S1", [po_no], "10.00", "0.1")
    assert item["reason"].startswith(f"Invoice ₹ 10.00 above {po_no} (0.1%)")
    assert sum(m["count"] for m in listed["months"]) >= 1
    assert any(m["total"] == "10.00" for m in listed["months"])


def test_a_price_3_percent_above_goes_to_the_buyer_and_the_manager_can_still_sign_the_run(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    ap = _bands(ledger)
    po_no, logins = _order(ledger)

    held = _invoice(ledger, po_no, "10", "1030", number="B-2", user=ap)

    assert held.status == "blocked"
    said = _said(ledger, held.no, "invoice.variance_band")
    assert said == (
        f"Invoice price 3% (₹ 300.00) above {po_no}: above the 2% tolerance and within 5% and up to ₹25,000, "
        "so the Buyer decides (rule VAR-01 v1)."
    )
    view = release.release_view(ledger, held.no)
    assert (view["allowed"], view["band"], view["approver"], view["role"]) == (True, "buyer", "U6", "Buyer")

    pid = invoices.request_release(ledger, held.no, "Copper surcharge agreed with the supplier", ap)
    with pytest.raises(Exception, match="po.create"):  # the buyer band is the buyer's: the manager may not accept it
        proposals.approve(ledger, pid, logins["procurement"])
    ledger.rollback()
    proposals.approve(ledger, pid, logins["buyer"], note="Accepted: the copper surcharge was agreed")

    ledger.expire_all()
    row = ledger.execute(text("select status, approved_by from invoice where no = :n"), {"n": held.no}).one()
    assert row[0] == "approved" and row[1] == str(logins["buyer"])
    people = runs._item_people(ledger, invoice_no=held.no)  # noqa: SLF001 - the payer check of every run
    # the manager did not decide the price; approving the order is a payer duty that only needs another signer
    # with no duty on it (owner, 12 Dec), so the manager may still sign the run with Finance
    assert "U5" not in people["invoice"]
    assert runs._why_left_out(ledger, people, "U5") == "Procure Vikram approved the order and approves this run"  # noqa: SLF001
    assert runs._why_left_out(ledger, people, "U6") is not None  # noqa: SLF001 - the buyer never does
    accepted = ledger.execute(
        text("select reason, rule_version from audit_event where action = 'invoice.variance_accepted' "
             "and entity_id = :n"),
        {"n": held.no},
    ).one()  # fmt: skip
    assert accepted[1] == "VAR-01 v1" and "so the Buyer decides" in accepted[0]


def test_a_price_8_percent_above_cannot_be_accepted_and_offers_amend_po_or_ask_the_supplier(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    ap = _bands(ledger)
    po_no, logins = _order(ledger)

    held = _invoice(ledger, po_no, "10", "1080", number="B-3", user=ap)

    view = release.release_view(ledger, held.no)
    assert (view["allowed"], view["band"], view["options"]) == (False, "amend", ["amend_po", "ask_supplier"])
    assert view["why_not"] == (
        f"Invoice price 8% (₹ 800.00) above {po_no}: more than the 5% that may be accepted on the invoice, so amend the "
        "order or ask the supplier for a corrected invoice or credit note (rule VAR-01 v1)."
    )
    with pytest.raises(invoices.InvoiceError, match="amend the order or ask the supplier"):
        invoices.request_release(ledger, held.no, "please pay", ap)

    asked = invoice_price.ask_supplier(ledger, None, held.no, logins["buyer"], "Our order price stands.")

    assert asked["status"] == "blocked"
    ledger.expire_all()
    row = ledger.execute(text("select status, block_reason from invoice where no = :n"), {"n": held.no}).one()
    assert row[0] == "blocked" and row[1].startswith("Waiting for a corrected invoice or credit note")
    assert _said(ledger, held.no, "invoice.supplier_asked").startswith("Waiting for a corrected invoice")


def test_a_variance_above_rs_25000_cannot_be_accepted_even_within_5_percent(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ap = _bands(ledger)
    # the same bands at a smaller scale (a big order needs a one-time code here): the buyer's band ends at Rs 250
    ledger.execute(text("update approval_rule set max_value = 250 where rule_code = 'VAR-01'"))
    ledger.execute(text("update approval_rule set min_value = 250.01 where rule_code = 'VAR-02'"))
    ledger.commit()
    po_no, _ = _order(ledger)

    held = _invoice(ledger, po_no, "10", "1030", number="B-4", user=ap)  # 3%, Rs 300

    band = release.variance_band(ledger, held.no)
    assert band is not None and band.kind == "amend" and band.rule_label == "VAR-02 v1"


def test_an_amended_order_matches_the_invoice_again_clean(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ap = _bands(ledger)
    po_no, logins = _order(ledger)
    held = _invoice(ledger, po_no, "10", "1080", number="B-5", user=ap)

    pid = invoice_price.propose_amendment(ledger, None, held.no, logins["buyer"], "New copper rate from 1 Dec")
    payload = ledger.execute(text("select payload from proposal where id = :i"), {"i": pid}).scalar_one()
    assert payload["approver"] == "U5" and payload["rule"] == "POA-01"
    with pytest.raises(
        Exception, match="po.approve|amendment is for|made the order"
    ):  # the buyer asked: never approves
        proposals.approve(ledger, pid, logins["buyer"])
    ledger.rollback()
    proposals.approve(ledger, pid, logins["procurement"])

    ledger.expire_all()
    line = ledger.execute(text("select unit_price from po_line where po_no = :p and line_no = 1"), {"p": po_no}).one()
    assert line[0] == D("1080")
    version = ledger.execute(text("select version from po where no = :p"), {"p": po_no}).scalar_one()
    assert version >= 2
    row = ledger.execute(text("select status, approved_by from invoice where no = :n"), {"n": held.no}).one()
    assert row[0] == "approved" and row[1] is None  # matched clean, approved by the match rule
    assert "was amended to version" in _said(ledger, held.no, "invoice.match")
