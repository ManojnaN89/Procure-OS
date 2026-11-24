"""Credit and debit notes: a second person approves, netting and refunds (block 12, 12.7).

Given, when and then in each test; the helpers live in test_payments.py.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import TODAY, _goods, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import (
    _due_on,
    _people,
    _propose,
    _two_suppliers,
)
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.invoices import notes
from p2p.invoices.service import InvoiceError

D = Decimal


def _credit_note(ledger_: Session, ref: str, qty: str, price: str, *, number: str = "CN-9") -> str:
    from p2p.invoices import service as invoices

    done = invoices.enter_invoice(
        ledger_,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=TODAY, type="credit_note",
            ref_invoice_no=ref, lines=[invoices.InvLine(_po_of(ledger_, ref), 1, D(qty), D(price))],
            supplier_gstin="27AAAAA0000A1Z2", buyer_gstin="29BBBBB0000B1ZP",
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    return done.no


def _po_of(ledger_: Session, invoice_no: str) -> str:
    return str(
        ledger_.execute(
            text("select po_no from invoice_line where invoice_no = :n limit 1"), {"n": invoice_no}
        ).scalar_one()
    )


def test_a_credit_note_waits_for_a_second_person_and_is_netted_in_the_next_run(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a credit note entered by AP, when AP tries to approve it, then it is refused; Finance approves it,
    # and the next run pays the invoice less the note (Y10)
    finance, approver, ap = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    note = _credit_note(ledger, inv_no, "1", "100", number="CN-1")
    assert ledger.execute(text("select status from invoice where no = :n"), {"n": note}).scalar_one() == "received"
    with pytest.raises(InvoiceError, match="cannot approve"):
        notes.approve(ledger, note, 1)
    notes.approve(ledger, note, finance)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance)
    assert ledger.execute(text("select amount from payment where run_no = :r"), {"r": run_no}).scalar_one() == D(
        "1062.00"
    )
    assert ledger.execute(
        text("select amount from payment_allocation where invoice_no = :n"), {"n": note}
    ).scalar_one() == (D("-118.00"))
    assert approver and ap


def test_a_debit_note_from_a_recovery_claim_is_named_on_the_claim_and_settles_it_when_paid(
    store: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given goods invoiced in full and two sent back counted with no replacement, when the buyer decides, then the
    # claim carries our debit note for its taxable and its own tax head (IGST here); when the note is used in full,
    # then the claim is settled (Y10b, 12.7.4)
    from test_supplier_returns import TODAY as RETURNED_ON
    from test_supplier_returns import _blocked, _receive, _return
    from test_supplier_returns import _invoice as _booked

    from p2p.receiving import goods, quality, returns

    po_no, logins, _hold = _blocked(store)
    _booked(store, po_no)
    _receive(store, po_no, "2")  # the replacement for the two rejected arrives and is accepted
    replacement = store.execute(
        text(
            "select no from goods_receipt where po_no = :p and inspection_status = 'pending' order by no desc limit 1"
        ),
        {"p": po_no},
    ).scalar_one()
    goods.inspect(store, str(replacement), [goods.Decision(1, D("2"), D("0"))], logins["cfo"], as_of=RETURNED_ON)
    gr = store.execute(
        text("select gr_no from gr_line where po_no = :p order by gr_no limit 1"), {"p": po_no}
    ).scalar_one()
    held = quality.hold(store, store.info["slug"], 1, "A", "WH-BLR", D("2"), "blocked", "Rusty")
    no = _return(store, held.hold_id, "2", gr_no=gr, line=1)
    returns.dispatch(store, store.info["slug"], no, 1, "RDC-12", "MH 14 XX 0000", as_of=RETURNED_ON)

    (claim_no,) = returns.outcome(
        store, store.info["slug"], no, logins["procurement"], {1: "no_replacement"}, as_of=RETURNED_ON
    )

    note = store.execute(text("select debit_note_no from recovery_claim where no = :n"), {"n": claim_no}).scalar_one()
    assert store.execute(text("select type, total from invoice where no = :n"), {"n": note}).one() == (
        "debit_note",
        D("236.00"),
    )
    store.execute(text("update invoice set status = 'approved', offset_used = total where no = :n"), {"n": note})
    notes.settle_note(store, note, 1)
    store.commit()
    assert store.execute(text("select status from recovery_claim where no = :n"), {"n": claim_no}).scalar_one() == (
        "settled"
    )


# ---- the API and its reads --------------------------------------------------------------------
