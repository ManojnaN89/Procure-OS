"""The To pay list: every approved, booked invoice not yet in a run, soonest due first, with the tax at source the
system works out, the small-supplier deadline and what stops it being paid now. Read only: a run is proposed from it
by `runs.propose_run` with the chosen invoices."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import to_pay as rules
from p2p.invoices import payment, reconciliation, runs, tds
from p2p.platform import reference

ALL_DAYS = 3650  # every unpaid small-supplier invoice, however far its deadline


def run_date(db: Session, today: date) -> date:
    """The day a run proposed now is dated: today when it is a working day, else the next one."""
    calendar = reference.company_calendar(db)
    day = today
    while not calendar.is_working_day(day):
        day += timedelta(days=1)
    return day


def _hold_words(problem: str) -> str:
    """The reason an invoice cannot be paid now, in words (the service's own text, tidied)."""
    words = problem.split(": ", 1)[-1]
    if words == "TDS to confirm":
        return "Tax at source to confirm"
    return words[:1].upper() + words[1:]


def bank_changes(db: Session, today: date) -> dict[str, date]:
    """Suppliers whose bank account was changed in the last BANK_CHANGE_DAYS days, with the day it went live."""
    since = today - timedelta(days=rules.BANK_CHANGE_DAYS)
    return {
        str(r[0]): r[1]
        for r in db.execute(
            text(
                "select supplier_code, max(decided_at::date) from supplier_bank_candidate "
                "where status = 'live' and decided_at::date >= :s group by supplier_code"
            ),
            {"s": since},
        )
    }


def to_pay(db: Session, today: date) -> dict[str, Any]:
    day = run_date(db, today)
    deadlines = {str(r["invoice"]): r for r in reconciliation.msme_due(db, today, ALL_DAYS)}
    changed = bank_changes(db, today)
    rows: list[dict[str, Any]] = []
    for inv in db.execute(
        text(
            "select i.no, i.supplier_invoice_no, i.supplier_code, coalesce(s.trade_name, s.legal_name) as supplier, "
            "coalesce(i.pay_by, i.due_date) as due, i.total from invoice i join supplier s on s.code = i.supplier_code "
            "where i.type = 'invoice' and i.status = 'approved' and i.booked_at is not null and i.in_run is null "
            "order by coalesce(i.pay_by, i.due_date) nulls last, i.no"
        )
    ).mappings():
        pay = payment.payable(db, inv["no"], day, preview_tds=True)
        problem = runs.invoice_problem(db, inv["no"], day, 0, ignore_window=True)
        small = deadlines.get(inv["no"])
        rows.append(
            {
                "kind": "invoice", "invoice": inv["no"], "po_no": None, "number": inv["supplier_invoice_no"], "supplier_code": inv["supplier_code"],
                "supplier": inv["supplier"], "due_date": inv["due"], "amount": inv["total"],
                "bucket": rules.due_bucket(inv["due"], today) if inv["due"] else "later",
                "net": pay.net + pay.interest, "tds": pay.tds,
                "tax_to_confirm": tds.status_of(db, inv["no"]) == "proposed",
                "small": small is not None,
                "small_deadline": small["deadline"] if small else None,
                "small_days_left": (small["deadline"] - today).days if small else None,
                "hold": _hold_words(problem) if problem else None,
                "bank_changed_on": changed.get(str(inv["supplier_code"])),
            }
        )  # fmt: skip
    rows.extend(_advances(db, day, today))
    rows.sort(key=lambda row: (row["due_date"] is None, row["due_date"], str(row["invoice"] or row["po_no"])))
    return {"run_date": day, "rows": rows}


def _advances(db: Session, day: date, today: date) -> list[dict[str, Any]]:
    """Approved advances a run may pay, as rows of their own: due the day the run is dated, tax worked out as the run will."""
    out: list[dict[str, Any]] = []
    for adv in runs.due_advances(db):
        tax = sum((r.amount for r in tds.preview_advance(db, str(adv["po_no"]), adv["taxable"], day)), Decimal(0))
        name = db.scalar(
            text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": adv["supplier_code"]}
        )
        out.append(
            {
                "kind": "advance", "invoice": None, "po_no": adv["po_no"], "number": None,
                "supplier_code": adv["supplier_code"], "supplier": name or adv["supplier_code"],
                "due_date": day, "amount": adv["gross"], "bucket": rules.due_bucket(day, today),
                "net": adv["gross"] - tax, "tds": tax, "tax_to_confirm": False, "small": False,
                "small_deadline": None, "small_days_left": None, "hold": None,
                "bank_changed_on": bank_changes(db, today).get(str(adv["supplier_code"])),
            }
        )  # fmt: skip
    return out
