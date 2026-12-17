"""A bank account changed a few days ago is paid only after Finance has checked it with the supplier (L3-67).

A supplier's new account is made live by Finance (`masters/suppliers.py`, D61) and stamped `changed_on`. A payment run
dated before `bank_cooling_off_days` working days have passed since that day shows the payment flagged, and neither the
run's approval nor its bank file goes ahead until Finance has ticked "verified with supplier" for the payment, with a
reason (audited). The number of days is a setting; 0 turns the check off. The first account of a supplier is not a change.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.invoices.service import InvoiceError
from p2p.masters.suppliers import mask
from p2p.platform import audit, reference, settings
from p2p.platform.sod import user

SETTING = "bank_cooling_off_days"
DEFAULT_DAYS = "3"


def days(db: Session) -> int:
    return int(settings.number(db, SETTING, DEFAULT_DAYS))


def paid_from(db: Session, changed_on: date, wait: int) -> date:
    """The first day a payment may go to an account changed on `changed_on`: `wait` working days later."""
    return reference.company_calendar(db).add_working_days(changed_on, wait)


def flags(db: Session, run_no: str) -> list[dict[str, Any]]:
    """The payments of a run whose bank account changed too recently for the run date, each with whether Finance has
    already checked it. Worked out now, so an old run page shows today's facts."""
    wait = days(db)
    if wait <= 0:
        return []
    out = []
    for r in db.execute(
        text(
            "select p.no, p.supplier_code, p.amount, r.run_date, b.account_no, b.changed_on, p.bank_checked_by, "
            "p.bank_checked_at, p.bank_check_reason from payment p join payment_run r on r.no = p.run_no "
            "join supplier_bank_account b on b.id = p.bank_account_id where p.run_no = :r and b.changed_on is not null "
            "and p.status in ('planned', 'in_file') order by p.no"
        ),
        {"r": run_no},
    ).mappings():
        until = paid_from(db, r["changed_on"], wait)
        if r["run_date"] >= until:
            continue
        out.append(
            {
                "payment": r["no"], "supplier": r["supplier_code"], "account": mask(r["account_no"]),
                "changed_on": r["changed_on"], "paid_from": until, "wait_days": wait,
                "checked": r["bank_checked_at"] is not None, "checked_by": r["bank_checked_by"],
                "reason": r["bank_check_reason"],
            }
        )  # fmt: skip
    return out


def require_checked(db: Session, run_no: str) -> None:
    """Refuse while a flagged payment of the run has not been checked with the supplier."""
    open_ones = [f for f in flags(db, run_no) if not f["checked"]]
    if open_ones:
        first = open_ones[0]
        more = f" and {len(open_ones) - 1} more" if len(open_ones) > 1 else ""
        raise InvoiceError(
            f"the bank account of {first['supplier']} changed on {first['changed_on']:%d %b %Y} "
            f"({first['payment']}{more}): Finance must check it with the supplier and tick 'verified with supplier' "
            f"before this run goes on, or it may be paid from {first['paid_from']:%d %b %Y}"
        )


def mark_verified(db: Session, run_no: str, payment_no: str, user_id: int, reason: str) -> dict[str, Any]:
    """Finance's tick: the new account was checked with the supplier (a call to the number on file). Needs a reason."""
    if not reason.strip():
        raise InvoiceError("say how the account was checked with the supplier")
    flagged = {f["payment"]: f for f in flags(db, run_no)}
    found = flagged.get(payment_no)
    if found is None:
        raise InvoiceError(f"{payment_no} is not a payment of {run_no} to an account changed recently")
    if found["checked"]:
        raise InvoiceError(f"{payment_no} is already checked")
    entered = db.execute(
        text(
            "select submitted_by from supplier_bank_account b join payment p on p.bank_account_id = b.id where p.no = :p"
        ),
        {"p": payment_no},
    ).scalar()
    if entered is not None and str(entered) == str(user_id):
        raise InvoiceError("segregation of duties: the person who entered the new bank account cannot check it")
    db.execute(
        text("update payment set bank_checked_by = :u, bank_checked_at = now(), bank_check_reason = :w where no = :p"),
        {"u": str(user_id), "w": reason.strip(), "p": payment_no},
    )
    audit.record(
        db, user(user_id), "payment.bank_verified", "payment", payment_no,
        after={
            "run": run_no, "supplier": found["supplier"], "account": found["account"],
            "changed_on": found["changed_on"].isoformat(), "paid_from": found["paid_from"].isoformat(),
            "checked_on": business_today().isoformat(),
        },
        reason=reason.strip(),
    )  # fmt: skip
    db.commit()
    return {"payment": payment_no, "checked": True}
