"""Recording a payment and settling, failing and reversing it only on the bank's evidence (block 12, 12.3-12.4, 12.9).

Given, when and then in each test; the helpers live in test_payments.py.
"""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import TODAY, _goods, _headers, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_notes import _credit_note
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import (
    _due_on,
    _file,
    _people,
    _propose,
    _statement_for,
    _two_suppliers,
)
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import bank_statement, doc_tree, notes, settlement, trace
from p2p.invoices.service import InvoiceError
from p2p.main import app

D = Decimal
client = TestClient(app)


def test_a_payment_is_recorded_with_its_bank_reference_and_settled_only_by_the_bank(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given a filed run, when Finance records the payment with a UTR and value date, then it is recorded, the invoice
    # is still approved, the advice carries the typed UTR, and the bank statement settles it (Y7)
    pin_today(date(2026, 11, 13))
    finance, approver, _ = _people(ledger)
    ledger.execute(text("update item set stocked = false where code = 'A'"))
    ledger.commit()
    po_no, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    pin_today(date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    outbox.sent.clear()
    pin_today(date(2026, 11, 13))
    settlement.record(ledger, pay_no, finance, utr="HDFC26122400000101", value_date=date(2026, 11, 12), evidence=None)
    assert ledger.execute(text("select status, utr, value_date from payment where no = :n"), {"n": pay_no}).one() == (
        "recorded",
        "HDFC26122400000101",
        date(2026, 11, 12),
    )
    assert _row(ledger, inv_no)["status"] == "approved"
    assert ledger.execute(text("select count(*) from budget_actual where source = 'payment'")).scalar_one() == 0
    assert any("HDFC26122400000101" in m["body"] for m in outbox.sent if m["subject"] == f"Payment advice {pay_no}")

    # when the bank statement names the payment, then it is settled and the invoice is paid and the case closed
    csv = f"date,utr,narration,debit,credit\n2026-11-12,HDFC26122400000101,NEFT {pay_no} SUPPLIER,1180.00,0.00\n"
    done = bank_statement.import_statement(ledger, csv, finance, today=date(2026, 11, 13), tenant=ledger.info["slug"])
    assert [s["payment"] for s in done["settled"]] == [pay_no]
    assert _row(ledger, inv_no)["status"] == "paid"
    assert ledger.execute(text("select status from payment_run where no = :r"), {"r": run_no}).scalar_one() == "paid"
    assert ledger.execute(text("select status from po where no = :p"), {"p": po_no}).scalar_one() == "closed"
    assert ledger.execute(text("select count(*) from budget_actual where source = 'payment'")).scalar_one() == 1
    # a second import of the same statement changes nothing
    again = bank_statement.import_statement(ledger, csv, finance, today=date(2026, 11, 13), tenant=ledger.info["slug"])
    assert again["settled"] == [] and again["already_paid"]


def test_marking_a_run_paid_by_hand_is_gone_and_a_reference_is_never_invented(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a filed run, when anyone calls the old mark-paid endpoint, then it answers 410;
    # and a statement line without a UTR leaves the payment's UTR empty (DF-01)
    pin_today(date(2026, 11, 13))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    pin_today(date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    h_fin = _headers(ledger.info["slug"], finance, "Finance")
    assert client.post(f"/api/payment-runs/{run_no}/paid", json={}, headers=h_fin).status_code == 410
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    pin_today(date(2026, 11, 13))
    bank_statement.import_statement(
        ledger, _statement_for(ledger, run_no, without_utr=pay_no), finance, today=date(2026, 11, 13),
        tenant=ledger.info["slug"],
    )  # fmt: skip
    assert ledger.execute(text("select utr, status from payment where no = :n"), {"n": pay_no}).one() == (
        None,
        "settled",
    )
    advice = [m["body"] for m in outbox.sent if m["subject"] == f"Payment advice {pay_no}"]
    assert any(f"Payment reference: {pay_no}." in body for body in advice)


def _return_by_the_signer(ledger: Session, outbox: Outbox) -> str:  # noqa: F811
    """A filed run whose signer (the approver) writes down the bank's return of its payment."""
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = str(ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one())
    pin_today(date(2026, 11, 16))
    settlement.failed(
        ledger, pay_no, approver, reason="beneficiary account closed", value_date=date(2026, 11, 14),
        evidence=settlement.Evidence(b"%PDF-1.4 return advice", "return.pdf", "application/pdf"),
        tenant=ledger.info["slug"],
    )  # fmt: skip
    return pay_no


def test_with_single_signer_the_signer_may_record_the_bank_return(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given the small-team setting, when the person who signed the run records its bank return
    ledger.execute(text("insert into org_setting (key, value) values ('payment_run_single_signer', 'true')"))
    ledger.commit()
    pay_no = _return_by_the_signer(ledger, outbox)

    # then it is recorded and the audit says one person signed and recorded
    assert ledger.execute(text("select status from payment where no = :n"), {"n": pay_no}).scalar_one() == "failed"
    assert ledger.execute(
        text("select after from audit_event where action = 'payment.single_signer' and entity_id = :n"), {"n": pay_no}
    ).scalar_one() == {"single_signer": True}


def test_without_it_the_signer_cannot_record_the_bank_return(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    with pytest.raises(InvoiceError, match="this person approved the run"):
        _return_by_the_signer(ledger, outbox)


def test_a_returned_payment_reopens_its_invoices_and_a_run_pays_them_again(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a settled payment, when the bank returns it, then the payment is failed, the invoice is approved and due
    # again, a task asks Finance to pay again, and a new run takes the same amount (Y8)
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()

    pin_today(date(2026, 11, 16))
    credit_line = ledger.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, narration, amount, status, imported_by, direction) "
            "values ('return-1', 1, '2026-11-14', 'NEFT RTN BENEFICIARY A/C CLOSED', 1180.00, 'open', :u, 'credit') returning id"
        ),
        {"u": str(finance)},
    ).scalar_one()
    ledger.commit()
    settlement.failed(
        ledger, pay_no, finance, reason="beneficiary account closed", value_date=date(2026, 11, 14),
        bank_line_id=int(credit_line), tenant=ledger.info["slug"],
    )  # fmt: skip
    assert ledger.execute(text("select status, fail_reason from payment where no = :n"), {"n": pay_no}).one() == (
        "failed",
        "beneficiary account closed",
    )
    assert (_row(ledger, inv_no)["status"], _row(ledger, inv_no)["in_run"]) == ("approved", None)
    assert ledger.execute(text("select count(*) from task where kind = 'payment_failed'")).scalar_one() == 1
    again = _propose(ledger, finance, date(2026, 11, 16))
    assert ledger.execute(text("select amount from payment where run_no = :r"), {"r": again}).scalar_one() == D(
        "1180.00"
    )


def test_a_reversed_settlement_takes_the_budget_back_and_reopens_the_order_line(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given a settled payment that closed its order, when the settlement is reversed, then the invoice is approved,
    # a negative budget row is kept, and the order line is reopened to received (Y8)
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    ledger.execute(text("update item set stocked = false where code = 'A'"))
    ledger.commit()
    po_no, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    pin_today(date(2026, 11, 13))
    bank_statement.import_statement(
        ledger, _statement_for(ledger, run_no), finance, today=date(2026, 11, 13), tenant=ledger.info["slug"]
    )  # fmt: skip
    assert ledger.execute(text("select status from po_line")).scalar_one() == "closed"

    outbox.sent.clear()
    settlement.reversed(
        ledger, pay_no, finance, reason="wrong beneficiary",
        evidence=settlement.Evidence(b"%PDF-1.4 bank note", "return.pdf", "application/pdf"),
    )  # fmt: skip
    assert (_row(ledger, inv_no)["status"], _row(ledger, inv_no)["paid_on"]) == ("approved", None)
    # the supplier whose advice went is told it was taken back, and Finance is asked to pay again (as for a bank return)
    told = [m for m in outbox.sent if m["subject"] == f"Payment {pay_no} was reversed"]
    assert len(told) == 1 and "wrong beneficiary" in told[0]["body"] and "will be paid again" in told[0]["body"]
    assert (
        ledger.execute(
            text("select count(*) from task where kind = 'payment_failed' and payload->>'payment' = :p"), {"p": pay_no}
        ).scalar_one()
        == 1
    )
    assert ledger.execute(text("select status from po_line")).scalar_one() == "received"
    amounts = (
        ledger.execute(text("select amount from budget_actual where source = 'payment' order by id")).scalars().all()
    )
    assert any(D(a) > 0 for a in amounts) and any(D(a) < 0 for a in amounts)
    assert ledger.execute(text("select count(*) from audit_event where action = 'po.reopen'")).scalar_one() == 1


def test_the_failure_endpoint_also_undoes_a_settlement_and_asks_for_payment_again(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    ledger.execute(text("update item set stocked = false where code = 'A'"))
    ledger.commit()
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    pin_today(date(2026, 11, 13))
    bank_statement.import_statement(
        ledger, _statement_for(ledger, run_no), finance, today=date(2026, 11, 13), tenant=ledger.info["slug"]
    )

    done = settlement.failed(
        ledger,
        pay_no,
        finance,
        reason="returned after settlement",
        value_date=date(2026, 11, 13),
        tenant=ledger.info["slug"],
    )

    assert done["status"] == "failed"
    assert ledger.execute(text("select status from payment where no = :n"), {"n": pay_no}).scalar_one() == "failed"
    assert _row(ledger, inv_no)["status"] == "approved"
    assert ledger.execute(
        text("select coalesce(sum(amount), 0) from budget_actual where invoice_no = :n"), {"n": inv_no}
    ).scalar_one() == D(0)
    assert ledger.execute(text("select count(*) from task where kind = 'payment_failed'")).scalar_one() == 1
    assert ledger.execute(text("select count(*) from audit_event where action = 'payment.fail'")).scalar_one() == 1


def test_a_paid_run_whose_payment_was_reversed_no_longer_reads_paid_and_can_be_paid_again(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a run paid in full, when its only payment is reversed, then the list, the page and the trace read
    # "Reversed" with the count, the stored status is untouched, and the invoice goes into a new run
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    ledger.execute(text("update item set stocked = false where code = 'A'"))
    ledger.commit()
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    pin_today(date(2026, 11, 13))
    bank_statement.import_statement(
        ledger, _statement_for(ledger, run_no), finance, today=date(2026, 11, 13), tenant=ledger.info["slug"]
    )  # fmt: skip
    headers = _headers(ledger.info["slug"], finance, "Finance")
    listed = {r["id"]: r for r in client.get("/api/payment-runs", headers=headers).json()}
    assert listed[run_no]["status"] == "paid" and listed[run_no]["shown"] is None

    settlement.reversed(
        ledger, pay_no, finance, reason="wrong beneficiary",
        evidence=settlement.Evidence(b"%PDF-1.4 bank note", "return.pdf", "application/pdf"),
    )  # fmt: skip

    assert ledger.execute(text("select status from payment_run where no = :r"), {"r": run_no}).scalar_one() == "paid"
    listed = {r["id"]: r for r in client.get("/api/payment-runs", headers=headers).json()}
    assert listed[run_no]["shown"] == {"status": "reversed", "note": "1 reversed"}
    page = client.get(f"/api/payment-runs/{run_no}", headers=headers).json()
    assert page["shown"] == {"status": "reversed", "note": "1 reversed"}
    chain = trace.chain(ledger, run_no) or {"stages": []}
    run_item = next(i for s in chain["stages"] if s["stage"] == "payment_run" for i in s["items"])
    assert (run_item["status"], run_item["detail"]) == ("reversed", "1 reversed")
    assert doc_tree.PAYMENT_WORDS["reversed"] == "Reversed" and doc_tree.PAYMENT_WORDS["part_paid"] == "Part paid"
    again = _propose(ledger, finance, date(2026, 11, 13))
    assert ledger.execute(text("select amount from payment where run_no = :r"), {"r": again}).scalar_one() == D(
        "1180.00"
    )


# ---- notes ------------------------------------------------------------------------------------


def test_a_bank_reference_must_be_unique_and_a_value_date_cannot_come_before_the_run(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given a filed run with one payment, when it is recorded with the wrong date or with a UTR already used,
    # then the service refuses; the right record goes through and the recorded state is not settled (Y7)
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    with pytest.raises(InvoiceError, match="before the run date"):
        settlement.record(ledger, pay_no, finance, utr="HDFC000001", value_date=date(2026, 11, 1), evidence=None)
    with pytest.raises(InvoiceError, match="letters and digits"):
        settlement.record(ledger, pay_no, finance, utr="BAD-1", value_date=date(2026, 11, 12), evidence=None)
    with pytest.raises(InvoiceError, match="bank reference or a proof"):
        settlement.record(ledger, pay_no, finance, utr=None, value_date=date(2026, 11, 12), evidence=None)
    settlement.record(ledger, pay_no, finance, utr="HDFC000001", value_date=date(2026, 11, 12), evidence=None)
    # a second payment with the same UTR is refused
    second_po, _ = _goods(ledger, qty="11", price="100")
    inv2 = _invoice(ledger, second_po, "11", "100", number="S1-2")
    _due_on(ledger, inv2.no, date(2026, 11, 12))
    run2 = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run2, finance, approver)
    pay2 = ledger.execute(text("select no from payment where run_no = :r"), {"r": run2}).scalar_one()
    with pytest.raises(InvoiceError, match="already on"):
        settlement.record(ledger, pay2, finance, utr="HDFC000001", value_date=date(2026, 11, 12), evidence=None)


def test_a_payment_fully_covered_by_a_note_is_settled_when_the_file_is_made(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a credit note as large as the invoice, when the run is filed, then the payment is 0.00 and settles with
    # nothing to pay, the invoice is paid, and no bank line is needed (12.3.4)
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    note = _credit_note(ledger, inv_no, "10", "100", number="CN-ZERO")
    notes.approve(ledger, note, finance)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    pin_today(date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    pay_no = ledger.execute(text("select no, amount from payment where run_no = :r"), {"r": run_no}).one()
    assert pay_no.amount == D("0.00")
    _file(ledger, outbox, run_no, finance, approver)
    assert ledger.execute(text("select status, value_date from payment where no = :n"), {"n": pay_no.no}).one() == (
        "settled",
        date(2026, 11, 12),
    )
    assert _row(ledger, inv_no)["status"] == "paid"
    assert ledger.execute(text("select count(*) from bank_statement_line")).scalar_one() == 0
    assert (
        ledger.execute(
            text("select after->>'how' from audit_event where action = 'payment.settle' and entity_id = :n"),
            {"n": pay_no.no},
        ).scalar_one()
        == "nothing to pay"
    )
    # and the supplier's advice says so in one sentence, with no per-invoice "net paid" that contradicts the total
    advice = ledger.execute(
        text("select body_text from email_message where subject = :s"), {"s": f"Payment advice {pay_no.no}"}
    ).scalar_one()
    assert "has paid nothing on 12 Nov 2026: what is owed was set off" in advice
    assert "settled by set-off" in advice and "net paid" not in advice and "has paid ₹" not in advice
    assert "Total paid: ₹ 0.00 (nothing to pay: set off)" in advice


def _twin(ledger: Session, pay_no: str, twin: str) -> str:  # noqa: F811
    """A second payment of the same run and amount, still in the bank file."""
    ledger.execute(
        text(
            "insert into payment select (jsonb_populate_record(null::payment, to_jsonb(p) || "
            "jsonb_build_object('no', cast(:t as text), 'status', 'in_file', 'utr', null, 'settled_line_id', null))).* "
            "from payment p where p.no = :n"
        ),
        {"t": twin, "n": pay_no},
    )
    return twin


def _bank_line(ledger: Session, key: str, direction: str, user_id: int) -> int:  # noqa: F811
    return int(
        ledger.execute(
            text(
                "insert into bank_statement_line (line_key, row_no, value_date, narration, amount, status, imported_by, "
                "direction) values (:k, 1, '2026-11-12', 'NEFT', 1180.00, 'open', :u, :d) returning id"
            ),
            {"k": key, "u": str(user_id), "d": direction},
        ).scalar_one()
    )


def test_one_bank_line_settles_or_returns_one_payment_only(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a filed run and two more payments of the same amount still in the bank file
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    pay_no = str(ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one())
    twin = _twin(ledger, pay_no, f"{pay_no}-B")
    debit = _bank_line(ledger, "debit-1", "debit", finance)
    ledger.commit()
    pin_today(date(2026, 11, 13))

    # when one debit line settles the first payment, then it cannot settle the second
    settlement.settle_by_line(ledger, pay_no, debit, finance, tenant=ledger.info["slug"])
    with pytest.raises(InvoiceError, match="already used"):
        settlement.settle_by_line(ledger, twin, debit, finance, tenant=ledger.info["slug"])
    ledger.rollback()
    assert ledger.execute(text("select status from payment where no = :n"), {"n": twin}).scalar_one() == "in_file"

    # and one credit line returns one payment: a second return on it is refused and the line is used up
    credit = _bank_line(ledger, "credit-1", "credit", finance)
    ledger.commit()
    settlement.failed(
        ledger, twin, finance, reason="account closed", value_date=date(2026, 11, 12), bank_line_id=credit,
        tenant=ledger.info["slug"],
    )  # fmt: skip
    with pytest.raises(InvoiceError, match="already used"):
        settlement.reversed(ledger, pay_no, finance, reason="bank reversed it", bank_line_id=credit)
    ledger.rollback()
    assert ledger.execute(text("select status from payment where no = :n"), {"n": pay_no}).scalar_one() == "settled"
    assert ledger.execute(
        text("select status, payment_no from bank_statement_line where id = :i"), {"i": credit}
    ).one() == ("confirmed", twin)
