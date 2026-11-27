"""Two-track closure (block 13 R2, D-12, TT1-TT3): supply complete and money settled, reopening, and the notice once."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixture
from test_payments import _file, _people, _propose, _statement_for
from test_receiving import store  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import bank_statement
from p2p.invoices import service as invoices
from p2p.orders import closure

D = Decimal


def _settled(ledger_: Session, outbox_: Outbox, finance: int, approver: int) -> str:
    """Pay what is due the way the bank does it (block 12): a run approved with a code and filed, then the bank's
    statement settles each payment. Marking a run paid by hand is gone (12.4)."""
    ledger_.execute(text("update invoice set due_date = '2026-11-12', pay_by = '2026-11-12' where type = 'invoice'"))
    ledger_.commit()
    pin_today(date(2026, 11, 12))
    run = _propose(ledger_, finance, date(2026, 11, 12))
    _file(ledger_, outbox_, run, finance, approver)
    pin_today(date(2026, 11, 13))
    bank_statement.import_statement(
        ledger_, _statement_for(ledger_, run), finance, today=date(2026, 11, 13), tenant=ledger_.info["slug"]
    )
    return run


def _status(db: Session, po_no: str) -> tuple[str, list[str]]:
    db.expire_all()
    po = db.execute(text("select status from po where no = :p"), {"p": po_no}).scalar_one()
    lines = list(db.execute(text("select status from po_line where po_no = :p"), {"p": po_no}).scalars())
    return po, lines


def test_given_supply_complete_and_an_invoice_paid_when_the_bank_settles_it_then_the_order_closes_once(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    finance, owner, _ = _people(ledger)
    po_no, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po_no, "10", "100")
    _settled(ledger, outbox, finance, owner)

    assert _status(ledger, po_no) == ("closed", ["closed"])
    assert ledger.execute(text("select count(*) from audit_event where action = 'po.close'")).scalar_one() == 1
    # a second check changes nothing
    closure.check(ledger, po_no, tenant=ledger.info["slug"])
    assert _status(ledger, po_no) == ("closed", ["closed"])


def test_a_closure_with_no_date_records_the_indian_calendar_day_not_the_utc_one(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    """Rule 9: from 18:30 UTC India is already on the next day, so a closure with no date given must not take the UTC
    day. The settlement passes its own date; a short close and a recheck do not."""
    finance, owner, _ = _people(ledger)
    po_no, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po_no, "10", "100")
    _settled(ledger, outbox, finance, owner)

    closure.reopen(ledger, po_no, "test: closed again by the platform's own day", tenant=ledger.info["slug"])
    pin_today(date(2026, 11, 20))
    closed = closure.check(ledger, po_no, tenant=ledger.info["slug"])

    assert closed["closed"] is True
    assert (
        ledger.execute(
            text("select after->>'settled_on' from audit_event where action = 'po.close' order by id desc limit 1")
        ).scalar_one()
        == "2026-11-20"
    )
    pin_today(None)


def test_given_an_order_closed_then_a_credit_note_when_booked_then_it_reopens_and_closes_again(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    finance, owner, _ = _people(ledger)
    po_no, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po_no, "10", "100")
    _settled(ledger, outbox, finance, owner)
    assert _status(ledger, po_no)[0] == "closed"

    ledger.execute(
        text(
            "insert into invoice (no, type, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_at, "
            "received_on, channel, taxable, cgst, sgst, igst, cess, round_off, total, payment_block, status, tds_amount, "
            "advance_used, advance_taxable_used, discount_taken, reverse_charge) values "
            "('CN-1', 'credit_note', 'S1', 'CN-1', 'CN-1', '2026-11-12', '2026-27', now(), '2026-11-12', 'manual', "
            "-100, 0, 0, -18, 0, 0, -118, 'none', 'approved', 0, 0, 0, 0, false)"
        )
    )
    ledger.execute(
        text("insert into invoice_line (invoice_no, line_no, po_no, po_line_no, qty, unit_price, discount, taxable, "
             "gst_rate, cgst, sgst, igst) values ('CN-1', 1, :p, 1, -1, 100, 0, -100, 18, 0, 0, -18)"), {"p": po_no})  # fmt: skip
    ledger.commit()

    reopened = closure.reopen(ledger, po_no, "credit note CN-1 on the invoice", tenant=ledger.info["slug"])

    assert reopened["reopened"] is True and _status(ledger, po_no)[0] == "received"
    assert ledger.execute(text("select count(*) from audit_event where action = 'po.reopen'")).scalar_one() == 1
    seen = closure.state(ledger, po_no)
    assert seen["supply_done"] is True and not seen["settled"]
    assert [b["code"] for b in seen["blockers"]] == ["credit_open"]

    ledger.execute(text("update invoice set status = 'paid' where no = 'CN-1'"))
    ledger.commit()
    closed_again = closure.check(ledger, po_no, tenant=ledger.info["slug"])
    assert closed_again["closed"] is True and _status(ledger, po_no)[0] == "closed"


def test_an_unlinked_credit_note_reopens_the_suppliers_closed_order_and_blocks_it_until_applied(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    finance, owner, _ = _people(ledger)
    po_no, _ = _goods(ledger, qty="10", price="100")
    _invoice(ledger, po_no, "10", "100")
    _settled(ledger, outbox, finance, owner)
    assert _status(ledger, po_no)[0] == "closed"

    invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1",
            supplier_invoice_no="CN-FREE",
            invoice_date=date(2026, 11, 13),
            type="credit_note",
            supplier_gstin="27AAAAA0000A1Z2",
            buyer_gstin="29BBBBB0000B1ZP",
            lines=[
                invoices.InvLine(
                    None, None, D("1"), D("264.00"), taxable=D("264.00"), gst_rate=D("18"), igst=D("47.52"),
                )
            ],
            igst=D("47.52"),
            total=D("311.52"),
        ),
        1,
        as_of=date(2026, 11, 13),
    )  # fmt: skip

    assert _status(ledger, po_no)[0] == "received"
    assert ledger.execute(text("select count(*) from audit_event where action = 'po.reopen'")).scalar_one() == 1
    assert [b["code"] for b in closure.state(ledger, po_no)["blockers"]] == ["credit_open"]


def test_given_goods_still_to_come_when_the_invoiced_part_is_paid_then_the_order_never_closes(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    finance, owner, _ = _people(ledger)
    po_no, _ = _goods(ledger, qty="10", price="100", received="6")
    _invoice(ledger, po_no, "6", "100")
    _settled(ledger, outbox, finance, owner)

    assert _status(ledger, po_no) == ("part_received", ["part_received"])
    seen = closure.state(ledger, po_no)
    assert seen["supply_done"] is False


def test_given_a_received_but_uninvoiced_line_when_checked_then_money_is_not_settled(ledger: Session) -> None:
    po_no, _ = _goods(ledger, qty="10", price="100")

    seen = closure.state(ledger, po_no)

    assert seen["supply_done"] is True and seen["settled"] is False
    assert [b["code"] for b in seen["blockers"]] == ["not_invoiced"]
    assert seen["blockers"][0]["words"] == "line 1: 10 received, not invoiced"


def test_given_a_draft_return_on_the_order_line_when_the_money_is_checked_then_it_blocks_until_closed(
    ledger: Session,
) -> None:
    """Block 9's return header has no order; the order link is its line (the interface H9-2)."""
    po_no, _ = _goods(ledger, qty="10", price="100", received="6")
    ledger.execute(
        text(
            "insert into supplier_return (no, supplier_code, location_code, status, source, reason, created_by) "
            "select 'RTN-1', supplier_code, ship_to_location, 'draft', 'store', 'Cracked', 'U1' from po where no = :p"
        ),
        {"p": po_no},
    )
    ledger.execute(
        text(
            "insert into supplier_return_line (return_no, line_no, qty, quality, po_no, po_line_no) "
            "values ('RTN-1', 1, 1, 'blocked', :p, 1)"
        ),
        {"p": po_no},
    )
    ledger.commit()

    assert [b["code"] for b in closure.state(ledger, po_no)["blockers"] if b["code"] == "return_open"] == [
        "return_open"
    ]

    ledger.execute(text("update supplier_return set status = 'dispatched' where no = 'RTN-1'"))
    ledger.commit()
    assert any(b["code"] == "return_open" for b in closure.state(ledger, po_no)["blockers"])

    ledger.execute(text("update supplier_return_line set outcome = 'replace' where return_no = 'RTN-1'"))
    ledger.commit()
    assert not any(b["code"] == "return_open" for b in closure.state(ledger, po_no)["blockers"])


def test_given_an_open_recovery_claim_on_the_order_when_the_money_is_checked_then_it_blocks(
    ledger: Session,
) -> None:
    """Block 9 owns recovery_claim; block 12 settles it (H12-4)."""
    po_no, _ = _goods(ledger, qty="10", price="100", received="6")
    ledger.execute(
        text(
            "insert into supplier_return (no, supplier_code, location_code, status, source, reason, created_by) "
            "select 'RTN-2', supplier_code, ship_to_location, 'dispatched', 'store', 'Cracked', 'U1' from po where no = :p"
        ),
        {"p": po_no},
    )
    ledger.execute(
        text(
            "insert into recovery_claim (no, supplier_code, po_no, po_line_no, return_no, return_line_no, qty, unit_price, "
            "taxable, cgst, sgst, igst, total, invoices, reason, status, raised_by) select 'RCL-1', supplier_code, no, 1, "
            "'RTN-2', 1, 1, 100, 100, 9, 9, 0, 118, '{}', 'Cracked', 'open', 'U1' from po where no = :p"
        ),
        {"p": po_no},
    )
    ledger.commit()

    assert [b["code"] for b in closure.state(ledger, po_no)["blockers"] if b["code"] == "claim_open"] == ["claim_open"]

    ledger.execute(text("update recovery_claim set status = 'settled' where no = 'RCL-1'"))
    ledger.commit()
    assert not any(b["code"] == "claim_open" for b in closure.state(ledger, po_no)["blockers"])
