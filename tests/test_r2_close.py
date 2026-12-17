"""Owner decisions of 11 Dec on reconciliation and close: a bank line can be a bank charge, a month closes only when every
close check is done or accepted with a reason, a check with someone else can be reminded once a day, and a price hold
sits with the buyer and comes back to Finance by itself. Given, when, then in each test."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_payments import _people
from test_period_close import closing  # noqa: F401 - fixture
from test_price_variance_bands import _bands, _order
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import journal
from p2p.formulas.calendar import pin_today
from p2p.formulas.invoice_holds import waiting_for, ways_to_clear
from p2p.invoices import accounting_export, close_checks, period_close
from p2p.invoices import bank_statement as statement
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.platform import users

client = TestClient(app)
D = Decimal
CHARGE = (
    "date,amount,utr,reference,narration\n"
    "2026-11-28,-17.70,,CHG000001,BANK CHARGES\n"
    "2026-11-28,500.00,,DEP000001,CUSTOMER DEPOSIT\n"
)


def _lines(world: Session) -> dict[str, int]:
    return {
        str(r[0]): int(r[1]) for r in world.execute(text("select direction, id from bank_statement_line order by id"))
    }


def _charges_account(world: Session) -> None:
    world.execute(
        text(
            "insert into gl_account (code, name, type) values ('5600', 'Bank Charges', 'expense') on conflict do nothing"
        )
    )
    world.execute(text("update org_setting set value = '5600' where key = 'bank_charges_gl'"))
    world.commit()


# ---- bank charge ---------------------------------------------------------------------------------


def test_given_a_withdrawal_when_recorded_as_a_bank_charge_then_it_keeps_the_account_and_is_in_the_export(
    closing: Session,  # noqa: F811
) -> None:
    finance, _, _ = _people(closing)
    statement.import_statement(closing, CHARGE, finance, today=date(2026, 11, 28))
    line = _lines(closing)["debit"]
    listed = {r["id"]: r for r in statement.open_lines(closing)}
    assert listed[line]["choices"] == ["match", "bank_charge", "not_ours"]
    assert listed[line]["withdrawal"] == D("17.70") and listed[line]["deposit"] is None

    with pytest.raises(InvoiceError, match="set the bank charges account first"):
        statement.bank_charge(closing, line, None, finance)
    closing.rollback()
    _charges_account(closing)
    done = statement.bank_charge(closing, line, "Monthly account fee", finance)

    assert (done["status"], done["gl_code"]) == ("bank_charge", "5600")
    row = closing.execute(text("select status, gl_code, why from bank_statement_line where id = :i"), {"i": line}).one()
    assert tuple(row) == ("bank_charge", "5600", "Monthly account fee")
    assert closing.execute(
        text("select count(*) from audit_event where action = 'bank_statement.bank_charge' and entity_id = :i"),
        {"i": str(line)},
    ).scalar_one() == 1  # fmt: skip
    # a later change of the setting rewrites nothing: the line keeps its account
    closing.execute(text("update org_setting set value = '' where key = 'bank_charges_gl'"))
    closing.commit()
    vouchers = [v for v in accounting_export.build(closing, "2026-11") if v.type == "bank_charge"]
    assert len(vouchers) == 1 and vouchers[0].no == f"BANK-{line}" and vouchers[0].balanced
    debit, credit = vouchers[0].lines
    assert (debit.ledger_code, debit.debit) == ("5600", D("17.70"))
    assert (credit.ledger_name, credit.credit) == ("HDFC Current A/c 0201", D("17.70"))


@pytest.mark.parametrize(("amount", "debit_first"), [("17.70", True), ("-1000.00", False)])
def test_a_difference_the_bank_took_more_or_less_is_a_balanced_voucher(amount: str, debit_first: bool) -> None:
    maps = {"5600": journal.Ledger("5600", "Bank Charges"), "bank:CBA-01": journal.Ledger("1001", "Bank")}

    made = journal.bank_charge(
        no="BANK-1", on=date(2026, 11, 28), event_period="2026-11", gl_code="5600", amount=D(amount),
        narration="Difference", bank_account="CBA-01", maps=maps,
    )  # fmt: skip

    charges, bank = made.lines
    size = abs(D(amount))
    assert made.balanced
    assert ((charges.debit, bank.credit) if debit_first else (charges.credit, bank.debit)) == (size, size)


def test_given_a_deposit_when_recorded_as_a_bank_charge_then_it_is_refused(closing: Session) -> None:  # noqa: F811
    finance, _, _ = _people(closing)
    _charges_account(closing)
    statement.import_statement(closing, CHARGE, finance, today=date(2026, 11, 28))
    deposit = _lines(closing)["credit"]
    assert [r["choices"] for r in statement.open_lines(closing) if r["id"] == deposit] == [["not_ours"]]

    with pytest.raises(InvoiceError, match="only a withdrawal can be a bank charge"):
        statement.bank_charge(closing, deposit, "fee", finance)
    closing.rollback()
    slug = closing.info["slug"]
    refused = client.post(
        f"/api/reconciliation/bank-lines/{deposit}/bank-charge", json={}, headers=_headers(slug, finance, "Finance")
    )
    assert refused.status_code == 409 and "only a withdrawal" in refused.json()["detail"]
    assert closing.execute(text("select status from bank_statement_line where id = :i"), {"i": deposit}).scalar() == (
        "open"
    )


# ---- the close rule ------------------------------------------------------------------------------


def _states(world: Session, user_id: int) -> dict[str, str]:
    seen = period_close.preview(world, "2026-11", date(2026, 12, 3), user_id)
    return {c["key"]: c["status"] for c in seen["checks"]}


def test_given_one_check_accepted_and_one_not_when_closed_then_it_is_refused_until_the_last_is_accepted(
    closing: Session,  # noqa: F811
) -> None:
    pin_today(date(2026, 12, 3))
    finance, _, _ = _people(closing)
    states = _states(closing, finance)
    assert set(states) == {c.key for c in close_checks.CHECKS}
    open_keys = [k for k, s in states.items() if s == "open"]
    assert {"gst", "statements", "bank"} <= set(open_keys)  # nothing imported for November: not silently done
    done_key = next(k for k, s in states.items() if s == "done")

    with pytest.raises(period_close.PeriodCloseError, match="a reason is needed"):
        period_close.accept_check(closing, "2026-11", "bank", finance, "   ", date(2026, 12, 3))
    with pytest.raises(period_close.PeriodCloseError, match="nothing to accept"):
        period_close.accept_check(closing, "2026-11", done_key, finance, "fine", date(2026, 12, 3))
    for key in open_keys[:-1]:
        period_close.accept_check(closing, "2026-11", key, finance, f"{key}: checked by hand", date(2026, 12, 3))
    with pytest.raises(period_close.PeriodCloseError, match="already accepted"):
        period_close.accept_check(closing, "2026-11", open_keys[0], finance, "again", date(2026, 12, 3))
    last = open_keys[-1]
    label = close_checks.BY_KEY[last].label

    with pytest.raises(period_close.PeriodCloseError) as refused:
        period_close.close(closing, "2026-11", finance, "Month-end close", today=date(2026, 12, 3))
    assert refused.value.status == 409
    assert f"1 check neither done nor accepted: {label}" in str(refused.value)
    closing.rollback()
    assert closing.execute(text("select count(*) from period_close")).scalar_one() == 0

    period_close.accept_check(closing, "2026-11", last, finance, "Nothing for this in November", date(2026, 12, 3))
    done = period_close.close(closing, "2026-11", finance, "Month-end close", today=date(2026, 12, 3))

    assert done["status"] == "locked"
    accepted = {c["key"]: c["accepted"] for c in done["checks"] if c["status"] == "accepted"}
    assert set(accepted) == set(open_keys) and accepted[last]["reason"] == "Nothing for this in November"
    frozen = period_close.preview(closing, "2026-11", date(2026, 12, 3), finance)
    assert frozen["status"] == "closed" and {c["key"] for c in frozen["checks"]} == set(states)
    with pytest.raises(period_close.PeriodCloseError, match="already closed"):
        period_close.accept_check(closing, "2026-11", "bank", finance, "late", date(2026, 12, 3))
    assert closing.execute(text("select count(*) from audit_event where action = 'period.check_accept'")
                           ).scalar_one() == len(open_keys)  # fmt: skip


def test_the_checklist_api_says_who_each_check_is_with_and_whether_the_caller_may_act_or_remind(
    closing: Session,  # noqa: F811
) -> None:
    pin_today(date(2026, 12, 3))
    finance, _, _ = _people(closing)
    slug = closing.info["slug"]
    finance_name = closing.execute(text("select display_name from user_profile where user_id = :u"),
                                   {"u": finance}).scalar_one()  # fmt: skip

    got = client.get("/api/close/periods/2026-11", headers=_headers(slug, finance, "Finance"))

    assert got.status_code == 200
    checks = {c["key"]: c for c in got.json()["checks"]}
    assert checks["bank"]["with"]["role"] in ("Finance", "AP") and checks["bank"]["may_act"] is True
    assert checks["bank"]["link"] == "#/reconciliation/bank" and checks["bank"]["can_remind"] is False
    assert checks["bank"]["status"] == "open" and checks["bank"]["words"] == "No bank statement lines in the month"
    assert got.json()["can_close"] is False
    bank_words = f"Bank statement matched (with {checks['bank']['with']['name']})"
    assert bank_words in got.json()["left"]
    assert checks["bank"]["with"]["name"] == finance_name or checks["bank"]["with"]["role"] == "AP"


# ---- remind ----------------------------------------------------------------------------------------


def test_given_a_price_check_with_the_buyer_when_finance_reminds_twice_in_a_day_then_the_second_is_refused(
    closing: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    pin_today(date(2026, 12, 3))
    ap = _bands(closing)
    finance = users.create_user(closing.info["slug"], f"fin{closing.info['sfx']}@x.example", PASSWORD, "A Finance",
                                "Finance")  # fmt: skip
    po_no, _ = _order(closing)
    assert _invoice(closing, po_no, "10", "1030", number="R2-R", user=ap).status == "blocked"  # held for its price
    slug = closing.info["slug"]
    holder = close_checks.holder(closing, ("Buyer",))
    assert holder is not None
    fin = _headers(slug, finance, "Finance")
    listed = {c["key"]: c for c in client.get("/api/close/periods/2026-11", headers=fin).json()["checks"]}
    assert listed["prices"]["status"] == "open" and listed["prices"]["with"]["name"] == holder["name"]
    assert listed["prices"]["may_act"] is False and listed["prices"]["can_remind"] is True
    assert listed["prices"]["link"] is None  # no link to a page Finance may not open

    first = client.post("/api/close/periods/2026-11/checks/prices/remind", headers=fin)
    again = client.post("/api/close/periods/2026-11/checks/prices/remind", headers=fin)

    assert first.status_code == 200, first.text
    assert first.json()["reminded"] == holder
    task = closing.execute(text("select assignee, kind, status from task where id = :t"),
                           {"t": first.json()["task_id"]}).one()  # fmt: skip
    assert tuple(task) == (holder["user_id"], "close_check", "open")
    assert again.status_code == 409 and "already reminded" in again.json()["detail"]
    seen = {c["key"]: c for c in client.get("/api/close/periods/2026-11", headers=fin).json()["checks"]}
    assert seen["prices"]["reminded_today"] is True

    pin_today(date(2026, 12, 4))  # the next business day: a new notice on the same open task
    next_day = client.post("/api/close/periods/2026-11/checks/prices/remind", headers=fin)
    assert next_day.status_code == 200 and next_day.json()["task_id"] == first.json()["task_id"]
    assert closing.execute(text("select count(*) from period_close_reminder")).scalar_one() == 2
    with pytest.raises(period_close.PeriodCloseError, match="with you"):
        period_close.remind_check(closing, slug, "2026-11", "prices", holder["user_id"], date(2026, 12, 4))
    closing.rollback()
    assert closing.execute(text("select count(*) from audit_event where action = 'period.check_remind'")
                           ).scalar_one() == 2  # fmt: skip


# ---- price holds -------------------------------------------------------------------------------------


def test_a_price_hold_is_waiting_for_the_buyer_and_has_three_ways_each_with_who_decides() -> None:
    assert waiting_for("credit_note", cause="price_mismatch") == "Buyer"
    assert waiting_for("request_release", release_pending=True, cause="price_mismatch") == "Buyer"
    assert waiting_for("credit_note") == "Supplier"  # other holds keep their own person
    ways = ways_to_clear(supplier="Pune Copper", buyer="A Buyer", variance=D("300.00"), accept_by="A Buyer",
                         accept_role="Buyer", accept_rule="VAR-01 v2", accept_on_invoice=True)  # fmt: skip
    assert [w["way"] for w in ways] == ["credit_note", "accept_price", "debit_note"]
    assert ways[1]["decides"] == "A Buyer (Buyer) approves" and ways[1]["rule"] == "VAR-01 v2"  # code on hover
    assert ways[0]["decides"] == "A Buyer asks Pune Copper; Finance enters the note"
    assert "₹ 300.00 plus GST" in ways[2]["words"]
    amend = ways_to_clear(supplier="S", buyer=None, variance=None, accept_by=None, accept_role=None,
                          accept_rule=None, accept_on_invoice=False)  # fmt: skip
    assert amend[1]["action"] == "amend_po" and amend[2]["words"].endswith("the difference plus GST")


def test_given_a_price_hold_when_the_buyer_reads_its_price_variance_then_only_who_may_decide_the_price_is_let_in(
    ledger: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    ap = _bands(ledger)
    po_no, logins = _order(ledger)
    held = _invoice(ledger, po_no, "10", "1030", number="R2-PV", user=ap)
    slug = ledger.info["slug"]
    path = f"/api/invoices/{held.no}/price-variance"
    buyer = _headers(slug, logins["buyer"], "Buyer")

    # the buyer holds no invoice permission but is sent here to decide the price: the page may read the variance
    assert client.get(path, headers=buyer).status_code == 200
    assert client.get(path, headers=_headers(slug, ap, "AP")).status_code == 200  # an invoice permission still does
    # someone with neither an invoice permission nor a price decision, and a made-up number, are refused
    assert client.get(path, headers=_headers(slug, logins["keeper"], "Requester")).status_code == 403
    assert client.get("/api/invoices/PI-NONE/price-variance", headers=buyer).status_code == 403

    # once the price is accepted it is no longer the buyer's to decide: back to a refusal
    accepted = client.post(f"/api/invoices/{held.no}/price-decision",
                           json={"decision": "accept", "reason": "Copper surcharge agreed"}, headers=buyer)  # fmt: skip
    assert accepted.status_code == 200, accepted.text
    assert client.get(path, headers=buyer).status_code == 403


def test_given_a_price_hold_when_finance_reads_it_then_it_is_with_the_buyer_and_the_buyers_accept_brings_it_back(
    ledger: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    ap = _bands(ledger)
    po_no, logins = _order(ledger)
    held = _invoice(ledger, po_no, "10", "1030", number="R2-1", user=ap)
    assert held.status == "blocked"
    slug = ledger.info["slug"]
    task = ledger.execute(
        text("select assignee from task where kind = 'invoice_hold' and payload->>'invoice_no' = :n "
             "and status = 'open'"), {"n": held.no}).scalar()  # fmt: skip
    assert task == logins["buyer"]  # the hold is in the buyer's to-do list

    seen = client.get(f"/api/invoices/{held.no}", headers=_headers(slug, ap, "AP")).json()

    assert seen["block_why"]["waiting_for"] == "Buyer"
    assert seen["block_why"]["with"] == {"code": "U6", "name": "A Buyer", "role": "Buyer"}
    assert seen["can_act"] is False and seen["can_decide_price"] is False  # Finance has nothing to do on it
    assert [w["way"] for w in seen["ways_to_clear"]] == ["credit_note", "accept_price", "debit_note"]
    assert seen["ways_to_clear"][1]["decides"] == "A Buyer (Buyer) approves"
    assert seen["ways_to_clear"][1]["rule"] == "VAR-01 v1"
    listed = client.get("/api/invoices?status=blocked", headers=_headers(slug, ap, "AP")).json()
    assert [r["block_why"]["with"]["name"] for r in listed if r["id"] == held.no] == ["A Buyer"]

    buyer = _headers(slug, logins["buyer"], "Buyer")
    assert client.post(f"/api/invoices/{held.no}/price-decision", json={"decision": "accept"},
                       headers=_headers(slug, ap, "AP")).status_code == 403  # fmt: skip
    no_reason = client.post(f"/api/invoices/{held.no}/price-decision", json={"decision": "accept"}, headers=buyer)
    assert no_reason.status_code == 422
    mine = client.get(f"/api/invoices/{held.no}", headers=buyer).json()  # the order's buyer reads the held invoice
    assert mine["can_decide_price"] is True and mine["can_act"] is False

    accepted = client.post(f"/api/invoices/{held.no}/price-decision",
                           json={"decision": "accept", "reason": "Copper surcharge agreed"}, headers=buyer)  # fmt: skip

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "approved"
    ledger.expire_all()
    proposal = ledger.execute(
        text("select proposed_by_type, decided_by, status, execution from proposal where id = :p"),
        {"p": accepted.json()["proposal_id"]},
    ).one()
    assert tuple(proposal) == ("service", logins["buyer"], "approved", "ok")  # a proposal the buyer decided
    assert ledger.execute(text("select count(*) from audit_event where action = 'invoice.variance_accepted' "
                               "and entity_id = :n"), {"n": held.no}).scalar_one() == 1  # fmt: skip
    assert (
        ledger.execute(
            text("select status from task where kind = 'invoice_hold' and payload->>'invoice_no' = :n"), {"n": held.no}
        ).scalar()
        == "done"
    )  # back in Finance's work at once: the buyer's task is closed
    after = client.get(f"/api/invoices/{held.no}", headers=_headers(slug, ap, "AP")).json()
    assert after["status"] == "approved" and after["block_why"] is None and after["ways_to_clear"] == []


def test_given_a_price_hold_when_the_buyer_rejects_the_price_then_the_supplier_is_asked_and_it_stays_with_the_buyer(
    ledger: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    ap = _bands(ledger)
    po_no, logins = _order(ledger)
    held = _invoice(ledger, po_no, "10", "1030", number="R2-2", user=ap)
    slug = ledger.info["slug"]

    rejected = client.post(f"/api/invoices/{held.no}/price-decision",
                           json={"decision": "reject", "reason": "Our order price stands"},
                           headers=_headers(slug, logins["buyer"], "Buyer"))  # fmt: skip

    assert rejected.status_code == 200, rejected.text
    seen = client.get(f"/api/invoices/{held.no}", headers=_headers(slug, ap, "AP")).json()
    assert seen["status"] == "blocked" and seen["block_why"]["with"]["name"] == "A Buyer"
    assert seen["reason"].startswith("Waiting for a corrected invoice or credit note")
