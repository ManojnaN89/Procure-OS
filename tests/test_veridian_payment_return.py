"""A Veridian bank return reopens the documents settled by the original payment."""

from datetime import date

from test_demo_veridian import Filled, filled, number, one, settled  # noqa: F401 - fixture

from p2p.formulas.calendar import business_today, pin_today
from p2p.invoices import bank_statement, settlement
from p2p.platform import users
from p2p.platform.demo_cases_veridian import STAGES


def test_a_returned_payment_reopens_the_invoice_and_closed_order(filled: Filled) -> None:
    settled(filled)  # a run built on a weekend is settled on its own day first
    payment_run = number(STAGES[5], filled.result)
    invoice = number(STAGES[4], filled.result)
    po = number(STAGES[0], filled.result)
    assert one(filled, "select status from po where no = :p", p=po) == ("closed",)
    payment_no, amount, run_date = one(
        filled,
        "select p.no, p.amount, r.run_date from payment p join payment_run r on r.no = p.run_no "
        "join payment_allocation a on a.payment_no = p.no where r.no = :r and a.invoice_no = :i",
        r=payment_run,
        i=invoice,
    )
    assert isinstance(run_date, date)
    finance = users.user_id_by_email(filled.slug, "finance@veridian.example")
    assert finance is not None
    narration = f"NEFT RTN {payment_no} BENEFICIARY A/C CLOSED"
    today = business_today()
    pin_today(run_date)
    try:
        returned = bank_statement.import_statement(
            filled.db,
            f"date,utr,narration,debit,credit\n{run_date},,{narration},0.00,{amount}\n",
            finance,
            today=run_date,
            tenant=filled.slug,
        )
        assert [row["payment"] for row in returned["returns"]] == [payment_no]
        assert one(filled, "select status from payment where no = :n", n=payment_no) == ("settled",)
        (line_id,) = one(
            filled, "select id from bank_statement_line where direction = 'credit' and narration = :n", n=narration
        )
        assert isinstance(line_id, int)
        result = settlement.failed(
            filled.db,
            str(payment_no),
            finance,
            reason="beneficiary account closed",
            value_date=run_date,
            bank_line_id=line_id,
            tenant=filled.slug,
        )
    finally:
        pin_today(today)

    assert result == {"status": "failed", "payment": payment_no, "invoices": [invoice]}
    assert one(filled, "select status, in_run from invoice where no = :i", i=invoice) == ("approved", None)
    assert one(
        filled, "select p.status, l.status from po p join po_line l on l.po_no = p.no where p.no = :p", p=po
    ) == ("received", "received")
