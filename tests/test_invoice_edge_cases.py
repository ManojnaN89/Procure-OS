"""Edge cases between the invoice and the payment: charges, tax heads, reverse charge, the supplier's debit note, branch
GSTINs, who may approve a run, invoices before receipt, service periods, credit notes, dates and IRNs.

Given, when and then in each test; the helpers live in test_invoices.py, test_payments.py and test_service_entry.py.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import BUYER_GSTIN, S1_GSTIN, TODAY, _goods, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _approve, _due_on, _people, _propose, _two_suppliers
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_service_entry import _service_po, svc  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import matching as m
from p2p.formulas import payment as pay_rules
from p2p.formulas.gstin import gstin_check_char
from p2p.invoices import notes
from p2p.invoices import service as invoices
from p2p.invoices.service import InvoiceError
from p2p.receiving import services
from p2p.receiving.services import ServiceEntryError

D = Decimal


def _gstin(first14: str) -> str:
    return first14 + gstin_check_char(first14)


def _reasons(ledger_: Session, no: str) -> str:
    return str(_row(ledger_, no)["block_reason"])


# ---- 1. charges -------------------------------------------------------------------------------


def test_an_invoice_charge_not_on_the_order_blocks_the_invoice(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with no charges and another with freight of 500 at 18%
    plain, logins = _goods(ledger)
    with_freight, _ = _goods(ledger, item="B", logins=logins)
    ledger.execute(
        text(
            "insert into po_charge (po_no, type, amount, gst_rate, cgst, sgst, igst) values (:p, 'freight', 500, 18, 0, 0, 90)"
        ),
        {"p": with_freight},
    )
    ledger.commit()
    freight = [invoices.InvCharge("freight", D("500"), D("18"))]

    # when each is invoiced with freight of 500
    extra = _invoice(ledger, plain, number="CH-1", charges=freight)
    agreed = _invoice(ledger, with_freight, number="CH-2", charges=freight)

    # then the charge the order does not carry blocks as a price variance, and the agreed one is paid
    assert (extra.status, extra.reasons) == ("blocked", [m.PRICE])
    assert "freight 500.00 is not on the order" in _reasons(ledger, extra.no)
    assert (agreed.status, agreed.reasons) == ("approved", [])


def test_a_charge_above_the_order_by_more_than_the_price_tolerance_blocks() -> None:
    # given freight of 1000 on the order and the tolerance of 2% and 500 rupees
    tol = m.Tolerance(D("2"), D("500"), D("0"))
    order = [m.Charge("freight", D("1000"), D("18"))]

    # when the invoice charges 1020 (exactly 2%), 1020.01, or the agreed amount at another rate
    at_edge = m.judge_charges([m.Charge("freight", D("1020"), D("18"))], order, tol)
    over = m.judge_charges([m.Charge("freight", D("1020.01"), D("18"))], order, tol)
    other_rate = m.judge_charges([m.Charge("freight", D("1000"), D("12"))], order, tol)

    # then the edge passes, a paisa more does not, and another GST rate never does
    assert at_edge == ([], D("0.00"))
    assert over == (["freight 1020.01 against 1000.00 on the order"], D("20.01"))
    assert other_rate[0] == ["freight at GST 12% on the invoice, 18% on the order"]


# ---- 2. header tax against the lines ----------------------------------------------------------


def test_header_tax_above_the_lines_tax_blocks_as_arithmetic(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a received order whose line carries IGST 180.00 at 18%
    po_no, _ = _goods(ledger)

    # when the invoice header says IGST 190.00
    done = _invoice(ledger, po_no, igst=D("190.00"))

    # then the invoice does not add up
    assert (done.status, done.reasons) == ("blocked", [m.ARITH])
    assert "the lines and charges carry IGST 180.00, the invoice says 190.00" in _reasons(ledger, done.no)


def test_header_tax_exactly_at_the_tax_tolerance_passes_and_a_paisa_more_does_not() -> None:
    line = m.LineSums(D("10"), D("100"), D("0"), D("1000.00"), igst=D("180.00"))

    def problems(igst: str) -> list[str]:
        tax = D(igst)
        return m.check_arithmetic(
            [line],
            [],
            D("1000.00"),
            tax,
            D("0"),
            D("1000.00") + tax,
            heads=m.TaxParts(igst=tax),
            tax_tol=D("1.00"),
        ).problems

    assert problems("181.00") == []  # exactly one rupee apart is within
    assert problems("181.01") == ["the lines and charges carry IGST 180.00, the invoice says 181.01"]
    assert problems("179.00") == []


# ---- 3. reverse charge is the order's ---------------------------------------------------------


def test_gst_charged_on_a_reverse_charge_order_blocks_the_invoice(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given two received orders under reverse charge
    first, logins = _goods(ledger)
    second, _ = _goods(ledger, item="B", logins=logins)
    ledger.execute(text("update po set reverse_charge = true"))
    ledger.commit()

    def untaxed(po_no: str, number: str, *, flagged: bool) -> invoices.Entered:
        zero = D(0)
        line = invoices.InvLine(po_no, 1, D("10"), D("100"), cgst=zero, sgst=zero, igst=zero)
        data = invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=TODAY, supplier_gstin=S1_GSTIN,
            buyer_gstin=BUYER_GSTIN, reverse_charge=flagged, lines=[line], cgst=zero, sgst=zero, igst=zero,
        )  # fmt: skip
        return invoices.enter_invoice(ledger, data, 1, as_of=TODAY)

    # when one invoice charges GST under reverse charge, one leaves the flag off, and one is right
    charged = _invoice(ledger, first, number="RC-1", reverse_charge=True)
    unflagged = untaxed(second, "RC-2", flagged=False)
    right = untaxed(first, "RC-3", flagged=True)

    # then the first two are blocked for tax and the third is paid
    assert (charged.status, charged.reasons) == ("blocked", [m.REVERSE])
    assert (unflagged.status, unflagged.reasons) == ("blocked", [m.REVERSE])
    assert _row(ledger, charged.no)["payment_block"] == "tax"
    assert "reverse-charge supply" in _reasons(ledger, charged.no)
    assert right.status == "approved"


# ---- 4. the supplier's own debit note ---------------------------------------------------------


def test_a_supplier_debit_note_adds_to_what_is_paid(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an approved invoice of 1,180 and the supplier's own debit note of 118 against it, approved
    finance, _, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    note = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="SDN-1", invoice_date=TODAY, lines=[], type="debit_note",
            issuer="supplier", ref_invoice_no=inv_no, taxable=D("100"), igst=D("18"), total=D("118"),
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip
    notes.approve(ledger, note.no, finance)
    _due_on(ledger, inv_no, date(2026, 11, 12))

    # when a run is planned
    run_no = _propose(ledger, finance)

    # then the payment is the invoice plus the note, and the note is a positive part of it
    assert ledger.execute(text("select amount from payment where run_no = :r"), {"r": run_no}).scalar_one() == D(
        "1298.00"
    )
    assert ledger.execute(
        text("select amount from payment_allocation where invoice_no = :n"),
        {"n": note.no},
    ).scalar_one() == D("118.00")
    assert _row(ledger, note.no)["issuer"] == "supplier"
    with pytest.raises(InvoiceError, match="not our debit note"):
        notes.refund(ledger, note.no, 1, D("1"), finance)


# ---- 5. the state the supply comes from -------------------------------------------------------


def test_branch_gstin_in_another_state_expects_igst(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a supplier whose master is in Karnataka (29), like the buyer, and a Maharashtra branch (27) on file
    po_no, _ = _goods(ledger)
    ledger.execute(
        text("update supplier set state_code = '29', gstin = :g where code = 'S1'"),
        {"g": _gstin("29AAAAA0000A1Z")},
    )
    ledger.execute(
        text("insert into supplier_address (supplier_code, type, gstin, state_code) values ('S1', 'branch', :g, '27')"),
        {"g": S1_GSTIN},
    )
    ledger.commit()

    # when the branch invoices with IGST
    done = _invoice(ledger, po_no)

    # then a supply from 27 to 29 is IGST, and the invoice is paid
    assert (done.status, done.reasons) == ("approved", [])
    assert _row(ledger, done.no)["igst"] == D("180.00")


# ---- 7. who may approve a run -----------------------------------------------------------------


def test_the_goods_receiver_cannot_approve_the_run_that_pays_it(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an approved invoice whose goods the run's approver (the director U1) received
    finance, _, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    ledger.execute(text("update goods_receipt set received_by = 'U1'"))
    _due_on(ledger, inv_no, date(2026, 11, 12))

    # when a run is planned, then the item is left out and nothing is left to pay
    with pytest.raises(InvoiceError, match="every item waits"):
        _propose(ledger, finance)
    assert ledger.execute(text("select in_run from invoice where no = :n"), {"n": inv_no}).scalar_one() is None


def test_the_request_approver_may_approve_the_run_that_pays_it_and_it_is_logged(  # noqa: F811
    ledger: Session, outbox: Outbox
) -> None:
    # given an approved invoice whose request the run's approver (U1) approved (owner, 12 Dec: no payment conflict)
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    request_no = ledger.execute(
        text(
            "select pl.request_no from invoice_line il join po_line pl on pl.po_no = il.po_no "
            "and pl.line_no = il.po_line_no where il.invoice_no = :n"
        ),
        {"n": inv_no},
    ).scalar_one()
    assert request_no is not None
    ledger.execute(text("delete from approval_step where request_no = :r"), {"r": request_no})
    ledger.execute(
        text(
            "insert into approval_step (request_no, round, step, role, approver, status, acted_by) "
            "values (:r, 1, 1, 'manager', 'U1', 'approved', 'U1')"
        ),
        {"r": request_no},
    )
    _due_on(ledger, inv_no, date(2026, 11, 12))

    # when a run is planned and U5 signs it
    run_no = _propose(ledger, finance)
    assert ledger.execute(text("select in_run from invoice where no = :n"), {"n": inv_no}).scalar_one() == run_no
    assert _approve(ledger, outbox, run_no, approver)["status"] == "approved"

    # then the item is paid, and U5's request approval is one line of the monthly segregation review
    logged = ledger.execute(
        text("select after->>'pair', after->>'who' from audit_event where action = 'sod.exception' and entity_id = :r"),
        {"r": run_no},
    ).all()
    assert ("request_approver+payer", "U1") in logged


# ---- 8. an invoice before the goods -----------------------------------------------------------


def test_invoice_before_receipt_is_due_from_the_acceptance_date(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given the order's terms of 45 days from acceptance and an invoice taken in on 2 Nov before the goods
    ledger.execute(text("update payment_terms set baseline = 'acceptance'"))
    ledger.commit()
    po_no, _ = _sent(ledger)
    early = _invoice(ledger, po_no, on=date(2026, 11, 2))
    assert (early.status, early.reasons) == ("blocked", [m.QTY])

    # when the goods are accepted on 6 Nov and the invoice is matched again
    _receive(ledger, po_no, "10")

    # then it is due 45 days from 6 Nov, not from the day it arrived
    row = _row(ledger, early.no)
    assert row["status"] == "approved"
    assert row["due_date"] == date(2026, 12, 21)


def test_the_acceptance_that_covers_the_invoice_is_its_day() -> None:
    accepted = [(date(2026, 11, 1), D("5")), (date(2026, 11, 10), D("5"))]
    assert pay_rules.covered_on(accepted, D("0"), D("5")) == date(2026, 11, 1)  # exactly covered on the first
    assert pay_rules.covered_on(accepted, D("0"), D("5.0001")) == date(2026, 11, 10)
    assert pay_rules.covered_on(accepted, D("5"), D("5")) == date(2026, 11, 10)  # an earlier invoice took the first
    assert pay_rules.covered_on(accepted, D("5"), D("6")) is None


# ---- 9. a service period confirmed once -------------------------------------------------------


def test_an_overlapping_service_period_is_refused(svc: Session, outbox: Outbox) -> None:  # noqa: F811
    # given October's service confirmed on the line
    po_no, logins = _service_po(svc)
    keeper = logins["keeper"]

    def confirm(start: date, end: date) -> services.Confirmed:
        c = services.Confirmation(po_no, 1, "pct", D("10"), period_from=start, period_to=end)
        return services.confirm(svc, c, keeper, as_of=TODAY)

    confirm(date(2026, 10, 1), date(2026, 10, 31))

    # when 31 Oct to 5 Nov, or a period ending after today, is confirmed
    with pytest.raises(ServiceEntryError, match="a period is confirmed once"):
        confirm(date(2026, 10, 31), date(2026, 11, 5))
    svc.rollback()
    with pytest.raises(ServiceEntryError, match="after today"):
        confirm(date(2026, 11, 1), date(2026, 11, 7))
    svc.rollback()

    # then 1 to 6 Nov, next to October and ending today, is taken
    assert confirm(date(2026, 11, 1), TODAY).qty == D("1")


# ---- 10. a credit note within its invoice -----------------------------------------------------


def _credit(ledger_: Session, ref: str, taxable: str, number: str) -> invoices.Entered:
    tax = (D(taxable) * D("0.18")).quantize(D("0.01"))
    return invoices.enter_invoice(
        ledger_,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=TODAY, lines=[], type="credit_note",
            ref_invoice_no=ref, taxable=D(taxable), igst=tax, total=D(taxable) + tax,
            supplier_gstin=S1_GSTIN, buyer_gstin=BUYER_GSTIN,
        ),
        1, as_of=TODAY,
    )  # fmt: skip


def test_a_credit_note_above_its_invoice_is_refused(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice of 1,180 and a credit note of 118 against it
    _, inv_no = _two_suppliers(ledger)
    _credit(ledger, inv_no, "100", "CN-1")

    # when a second note of 1,180 comes, then it is refused: only 1,062 is left
    with pytest.raises(InvoiceError, match="more than is left"):
        _credit(ledger, inv_no, "1000", "CN-2")
    ledger.rollback()

    # and a note of exactly what is left is taken
    assert _credit(ledger, inv_no, "900", "CN-3").status == "received"


# ---- 11. an invoice dated before its order ----------------------------------------------------


def test_an_invoice_dated_before_its_order_is_flagged(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given two received orders dated 5 Nov, the second made after goods came without an order
    first, logins = _goods(ledger)
    second, _ = _goods(ledger, item="B", logins=logins)
    ledger.execute(text("update po set created_at = '2026-11-05 10:00+05:30'"))
    ledger.execute(
        text(
            "insert into unordered_receipt (no, supplier_code, item_code, qty, location_code, reason, received_by, "
            "posted_by, received_on, status, po_no) select 'URN-1', 'S1', 'B', 10, ship_to_location, 'urgent', 'U4', "
            "'1', '2026-11-03', 'ordered', no from po where no = :p"
        ),
        {"p": second},
    )
    ledger.commit()

    def dated_4_nov(po_no: str, number: str) -> invoices.Entered:
        data = invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no=number, invoice_date=date(2026, 11, 4), supplier_gstin=S1_GSTIN,
            buyer_gstin=BUYER_GSTIN, lines=[invoices.InvLine(po_no, 1, D("10"), D("100"))],
        )  # fmt: skip
        return invoices.enter_invoice(ledger, data, 1, as_of=TODAY)

    # when each is taken in on 6 Nov with an invoice date of 4 Nov
    early = dated_4_nov(first, "E-1")
    after_the_fact = dated_4_nov(second, "E-2")

    # then the ordinary order's invoice is blocked with the reason, the after-the-fact one is not
    assert (early.status, early.reasons) == ("blocked", [m.EARLY])
    assert "dated 04 Nov 2026, before" in _reasons(ledger, early.no)
    assert after_the_fact.status == "approved"


# ---- 12. an e-invoice credit note carries its IRN ---------------------------------------------


def test_an_einvoice_credit_note_without_irn_blocks(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice of an e-invoicing supplier on file
    _, inv_no = _two_suppliers(ledger)
    ledger.execute(text("update supplier set e_invoice_applicable = true where code = 'S1'"))
    ledger.commit()

    # when its credit note comes without an IRN, then it is blocked for tax
    note = _credit(ledger, inv_no, "100", "CN-E")
    assert (note.status, note.reasons) == ("blocked", [m.IRN])
    assert _row(ledger, note.no)["payment_block"] == "tax"
    # and our own debit note to that supplier needs no IRN of theirs
    ours = notes.raise_debit_note(
        db=ledger,
        supplier="S1",
        taxable=D("100"),
        gst_pct=D("18"),
        reason="short",
        source_ref="T:1",
        user_id=1,
    )
    assert _row(ledger, ours)["status"] == "received"


# ---- the plant's working week and the books -------------------------------------------------


def test_an_invoice_due_on_a_saturday_at_a_mon_sat_plant_keeps_that_saturday(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given the main stock location working Monday to Saturday, and the order's net 45 from the invoice date
    ledger.execute(text("update location set working_days = 'Mon-Sat' where code = 'WH-BLR'"))
    ledger.commit()
    po_no, _ = _goods(ledger)
    ledger.execute(
        text("update po set created_at = '2026-11-02 10:00+05:30' where no = :n"),
        {"n": po_no},
    )
    ledger.commit()

    # when an invoice dated Wednesday 4 Nov is booked (due Saturday 19 Dec)
    data = invoices.InvoiceIn(
        supplier_code="S1", supplier_invoice_no="SAT-1", invoice_date=date(2026, 11, 4), supplier_gstin=S1_GSTIN,
        buyer_gstin=BUYER_GSTIN, lines=[invoices.InvLine(po_no, 1, D("10"), D("100"))],
    )  # fmt: skip
    done = invoices.enter_invoice(ledger, data, 1, as_of=TODAY)

    # then it is paid by that Saturday, not the Friday before
    row = _row(ledger, done.no)
    assert done.status == "approved", (done.status, row)
    assert (row["due_date"], row["pay_by"]) == (date(2026, 12, 19), date(2026, 12, 19))


def test_an_invoice_above_the_order_price_is_not_invoiced_not_received_on_the_books(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    from p2p.invoices import reconciliation

    # given ten received at 100 and invoiced at 108 (blocked for price, still on the books)
    po_no, _ = _goods(ledger)
    done = _invoice(ledger, po_no, "10", "108", number="PV-1")
    assert done.status == "blocked"

    # when the books are reconciled, then the line is neither received-not-invoiced nor the reverse
    assert reconciliation.received_vs_invoiced(ledger, TODAY)["lines"] == []
