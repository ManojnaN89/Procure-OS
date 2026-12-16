"""Recording a payment and settling it only on the bank's evidence (2.1, DF-01, DF-02, Q18).

A payment is `in_file` once the bank file is made. A person who may record payments may write down its bank reference
and value date with a proof (the recording step is optional), or the bank's statement settles it. Nothing here invents a
UTR: a reference is either typed by a person or comes from the bank's own line. On settlement the invoices are paid, the
notes it netted grow their offset, the budget takes the actual, the case closes, an advance is used against the order's
invoices and the supplier is told. A payment the bank returns reopens its invoices and their orders; a reversed
settlement undoes the same work.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import budget_ledger
from p2p.formulas import payment as rules
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.money import format_inr, format_qty
from p2p.invoices import payment, tds
from p2p.invoices.service import InvoiceError
from p2p.platform import audit, emails, files, settings, tasks, users
from p2p.platform.sod import Actor, user

D = Decimal
RECORDED = "recorded"


@dataclass(frozen=True)
class Evidence:
    data: bytes
    filename: str
    content_type: str


# ---- who may touch a payment -----------------------------------------------------------------


def _run_people(db: Session, payment_no: str) -> set[str]:
    other = db.execute(text("select run_no from payment where no = :n"), {"n": payment_no}).scalar()
    if other is None:
        return set()
    return {
        str(r[0])
        for r in db.execute(
            text(
                "select approver from payment_run_approval where run_no = :r union "
                "select delegate from payment_run_approval where run_no = :r and delegate is not null"
            ),
            {"r": other},
        )
    }


def single_signer(db: Session) -> bool:
    """A small team's setting: one finance person may review, sign and record a payment run."""
    return settings.value(db, "payment_run_single_signer", "false") == "true"


def _recorder_ok(db: Session, payment_no: str, user_id: int) -> None:
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - one lookup, no cycle at import

    me = org_code_of(db, user_id)
    if me and me in _run_people(db, payment_no):
        if not single_signer(db):
            raise InvoiceError("segregation of duties: this person approved the run")
        audit.record(
            db, user(user_id), "payment.single_signer", "payment", payment_no,
            after={"single_signer": True},
        )  # fmt: skip
    invoice_approver_ok(db, payment_no, user_id, me)


def invoice_approver_ok(db: Session, payment_no: str, user_id: int, org_code: str | None) -> None:
    """Refuse the person who approved any invoice this payment covers, unless someone who signed its run holds none of
    its duties (owner, 12 Dec: the same independent-signer test as the run; single signer does not relax it)."""
    people = [str(user_id), f"user:{user_id}"]
    if org_code:
        people.append(org_code)
    approved = db.execute(
        text(
            "select 1 from payment_allocation a join invoice i on i.no = a.invoice_no "
            "where a.payment_no = :p and a.amount > 0 and i.type in ('invoice', 'debit_note') "
            "and i.approved_by = any(:people) limit 1"
        ),
        {"p": payment_no, "people": people},
    ).first()
    if approved:
        from p2p.invoices import runs  # noqa: PLC0415 - runs builds on this module

        if runs.independent_signed(db, payment_no):
            return
        raise InvoiceError(
            "segregation of duties: this person approved an invoice in the payment and nobody independent signed its run"
        )


def _pay(db: Session, payment_no: str) -> dict[str, Any]:
    row = db.execute(text("select p.*, r.run_date from payment p join payment_run r on r.no = p.run_no where p.no = :n"), {"n": payment_no}).mappings().first()  # fmt: skip
    if row is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    return dict(row)


# ---- record ----------------------------------------------------------------------------------


def record(
    db: Session,
    payment_no: str,
    user_id: int,
    *,
    utr: str | None,
    value_date: date,
    evidence: Evidence | None,
    tenant: str | None = None,
) -> dict[str, Any]:
    """A person writes the bank's reference and value date, with a proof: the payment is recorded, not settled."""
    pay = (
        db.execute(
            text(
                "select p.*, r.run_date from payment p join payment_run r on r.no = p.run_no where p.no = :n for update"
            ),
            {"n": payment_no},
        )
        .mappings()
        .first()
    )
    if pay is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    if pay["status"] != "in_file":
        raise InvoiceError(f"{payment_no} is {pay['status']}; only a payment in the bank file is recorded")
    if not (utr or "").strip() and evidence is None:
        raise InvoiceError("give the bank reference or a proof of payment")
    if utr and not rules.utr_ok(utr):
        raise InvoiceError("a bank reference is letters and digits, 6 to 30 of them")
    if value_date > business_today():
        raise InvoiceError("the value date cannot be in the future")
    if value_date < pay["run_date"]:
        raise InvoiceError("the value date cannot be before the run date")
    _recorder_ok(db, payment_no, user_id)
    if utr:
        twin = db.execute(
            text("select no from payment where upper(utr) = upper(:u) and no <> :n"),
            {"u": utr.strip(), "n": payment_no},
        ).scalar()
        if twin:
            raise InvoiceError(f"UTR {utr.strip()} is already on {twin}")
    doc_id = None
    if evidence is not None:
        saved = files.save_file(
            db,
            tenant or db.info.get("slug") or "",
            evidence.data,
            filename=evidence.filename,
            content_type=evidence.content_type,
            doc_type="payment_evidence",
            uploaded_by=user_id,
            linked_type="payment",
            linked_id=payment_no,
            commit=False,
        )
        doc_id = saved.id
    db.execute(
        text(
            "update payment set status = :st, utr = coalesce(:u, utr), value_date = :d, recorded_by = :by, "
            "recorded_at = now(), evidence_document_id = :e where no = :n"
        ),
        {
            "st": RECORDED,
            "u": (utr or "").strip() or None,
            "d": value_date,
            "by": str(user_id),
            "e": doc_id,
            "n": payment_no,
        },
    )
    if pay["type"] == "advance":  # the tax on an advance is booked when it is paid (or recorded, whichever first)
        if not db.execute(text("select 1 from tds_entry where payment_no = :p"), {"p": payment_no}).first():
            tds.propose_advance(db, payment_no)
    audit.record(
        db, user(user_id), "payment.record", "payment", payment_no,
        after={"utr": (utr or "").strip() or None, "value_date": value_date, "evidence": doc_id},
    )  # fmt: skip
    if utr:
        _remit(db, payment_no, value_date)
    emails.commit_and_send(db)
    return {"status": RECORDED, "payment": payment_no}


# ---- settle ----------------------------------------------------------------------------------


def _line_for(db: Session, line_id: int, payment_no: str) -> dict[str, Any]:
    """The bank line, locked, if it is still free for this payment: open, or kept for it by this statement's import.
    A line that settled, returned or refunded anything is used and refused, as `bank_statement.confirm` refuses it."""
    row = (
        db.execute(text("select * from bank_statement_line where id = :i for update"), {"i": line_id})
        .mappings()
        .first()
    )
    if row is None:
        raise InvoiceError(f"bank line {line_id} does not exist")
    free = row["status"] == "open" or (row["status"] == "waiting" and row["payment_no"] == payment_no)
    used = db.execute(
        text("select no from payment where (settled_line_id = :i or fail_line_id = :i) and no <> :p limit 1"),
        {"i": line_id, "p": payment_no},
    ).scalar()
    if not free or used:
        raise InvoiceError(f"bank line {line_id} is already used ({used or row['status']})")
    return dict(row)


def _use_credit_line(db: Session, line_id: int, payment_no: str, user_id: int) -> None:
    """A credit line that shows the bank returning a payment is used up by it."""
    line = _line_for(db, line_id, payment_no)
    if line["direction"] != "credit":
        raise InvoiceError("a returned or reversed payment is a credit line on the bank statement")
    db.execute(
        text(
            "update bank_statement_line set status = 'confirmed', payment_no = :p, confirmed_by = :u, "
            "confirmed_at = now() where id = :i"
        ),
        {"p": payment_no, "u": str(user_id), "i": line_id},
    )


@dataclass(frozen=True)
class Difference:
    """A person settles a payment with a bank line of another amount: why, and the account the difference is booked to."""

    reason: str
    gl_code: str


def settle_by_line(
    db: Session, payment_no: str, line_id: int, user_id: int, *, tenant: str | None = None, how: str = "line",
    difference: Difference | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A debit line of the bank's statement settles its payment: amounts to the paisa unless a person accepted the
    difference, date not in the future."""
    line = _line_for(db, line_id, payment_no)
    return _settle(db, payment_no, user_id, line=line, tenant=tenant, how=how, difference=difference)


def _settle(
    db: Session,
    payment_no: str,
    user_id: int,
    *,
    line: dict[str, Any] | None,
    tenant: str | None,
    how: str,
    difference: Difference | None = None,
) -> dict[str, Any]:
    pay = db.execute(text("select * from payment where no = :n for update"), {"n": payment_no}).mappings().first()
    if pay is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    if pay["status"] not in ("in_file", RECORDED):
        raise InvoiceError(f"{payment_no} is {pay['status']}; only a payment in the bank file settles")
    if line is not None:
        if line["direction"] != "debit":
            raise InvoiceError("a credit line is not a payment")
        if D(line["amount"]) != D(pay["amount"]) and difference is None:
            raise InvoiceError(
                f"the amounts differ: the line is {line['amount']}, payment {payment_no} is {pay['amount']}"
            )
        if line["value_date"] is None or line["value_date"] > business_today():
            raise InvoiceError("the line's date cannot be read or has not come yet")
        if pay["utr"] and line["utr"] and str(pay["utr"]).upper() != str(line["utr"]).upper():
            raise InvoiceError("UTR differs from the one recorded")
        _recorder_ok(db, payment_no, user_id)
        db.execute(
            text(
                "update bank_statement_line set status = 'matched', payment_no = :p, why = :w, gl_code = :g, "
                "confirmed_by = coalesce(:u, confirmed_by), confirmed_at = case when cast(:u as text) is null then confirmed_at "
                "else now() end where id = :i"
            ),
            {
                "p": payment_no,
                "i": line["id"],
                "w": difference.reason if difference else None,
                "g": difference.gl_code if difference else None,
                "u": str(user_id) if difference else None,
            },
        )
        db.execute(
            text(
                "update payment set status = 'settled', settled_line_id = :l, settled_at = now(), "
                "utr = coalesce(utr, :u), value_date = :d, paid_on = :d where no = :n"
            ),
            {"l": line["id"], "u": line["utr"], "d": line["value_date"], "n": payment_no},
        )
    today = pay["run_date"] if line is None else line["value_date"]
    _on_settle(db, payment_no, user_id, today, how, tenant)
    emails.commit_and_send(db)
    return {"payment": payment_no, "status": "settled", "value_date": today}


def settle_zero(db: Session, payment_no: str, actor: Actor) -> None:
    """A payment of nothing (advances or notes cover it) is settled when the run's file is made (12.3.4)."""
    pay = db.execute(text("select p.*, r.run_date from payment p join payment_run r on r.no = p.run_no where p.no = :n"), {"n": payment_no}).mappings().first()  # fmt: skip
    if pay is None or D(pay["amount"]) != 0 or pay["status"] not in ("in_file", "planned"):
        return
    user_id = int(actor.id) if actor.kind == "user" else None
    db.execute(
        text("update payment set status = 'settled', value_date = :d, settled_at = now() where no = :n"),
        {"d": pay["run_date"], "n": payment_no},
    )
    _on_settle(db, payment_no, user_id, pay["run_date"], "nothing to pay", None)


def _on_settle(db: Session, payment_no: str, user_id: int | None, on: date, how: str, tenant: str | None) -> None:
    """The bank has paid: the invoices, the notes, the budget, the case and any advance follow."""
    pay = db.execute(text("select * from payment where no = :n"), {"n": payment_no}).mappings().one()
    actor = user(user_id) if user_id else audit.SYSTEM
    closed: list[str] = []
    orders: list[str] = []
    for a in db.execute(
        text("select a.invoice_no, a.amount, a.discount, i.type, i.total, i.offset_used from payment_allocation a "
             "join invoice i on i.no = a.invoice_no where a.payment_no = :p order by a.invoice_no"),
        {"p": payment_no},
    ).mappings():  # fmt: skip
        if a["type"] == "invoice":
            db.execute(
                text(
                    "update invoice set status = 'paid', paid_on = :d, discount_taken = :x where no = :i and status = 'approved'"
                ),
                {"d": on, "x": a["discount"], "i": a["invoice_no"]},
            )
            budget_ledger.post_payment(db, str(a["invoice_no"]), actor, on)
            orders += _orders_of(db, str(a["invoice_no"]))
        else:
            used = D(a["offset_used"]) + abs(D(a["amount"]))  # netted (negative) or a supplier's debit note paid
            full = used >= D(a["total"])
            db.execute(
                text(
                    "update invoice set offset_used = :u, status = case when :full then 'paid' else status end where no = :i"
                ),
                {"u": used, "full": full, "i": a["invoice_no"]},
            )
            if full:
                from p2p.invoices import notes  # noqa: PLC0415 - notes builds on this module

                notes.settle_note(db, str(a["invoice_no"]), user_id or 0)
    if pay["type"] == "advance":
        db.execute(
            text("update advance set paid_on = :d, settled_on = :d where payment_no = :p"), {"d": on, "p": payment_no}
        )
        req = db.execute(text("select request_id from advance where payment_no = :p"), {"p": payment_no}).scalar()
        db.execute(text("update advance_request set status = 'paid' where id = :i"), {"i": req})
        if not db.execute(text("select 1 from tds_entry where payment_no = :p"), {"p": payment_no}).first():
            tds.propose_advance(db, payment_no)
        from p2p.invoices import advances  # noqa: PLC0415 - advances builds on this module

        advances.use_against_invoices(db, payment_no)
    from p2p.orders import closure  # noqa: PLC0415 - closure reads payments

    for po_no in sorted(set(orders)):  # supply complete and money settled: the order closes (D-12, H12-5)
        if closure.check(db, po_no, actor, tenant=tenant, as_of=on, commit=False)["closed"]:
            closed.append(po_no)
    audit.record(
        db, actor, "payment.settle", "payment", payment_no,
        after={"how": how, "value_date": on, "utr": pay["utr"]},
    )  # fmt: skip
    _run_done(db, str(pay["run_no"]))
    if pay["remittance_sent_at"] is None:
        _remit(db, payment_no, on)
    for po_no in dict.fromkeys(closed):
        payment.notify_closed(db, tenant, po_no)


def _run_done(db: Session, run_no: str) -> None:
    left = db.execute(
        text(
            "select count(*) from payment where run_no = :r and status in ('planned', 'approved', 'in_file', 'recorded')"
        ),
        {"r": run_no},
    ).scalar_one()
    settled = db.execute(
        text("select count(*) from payment where run_no = :r and status = 'settled'"), {"r": run_no}
    ).scalar_one()
    if int(left) == 0 and int(settled) > 0:
        db.execute(
            text("update payment_run set status = 'paid' where no = :r and status <> 'cancelled'"), {"r": run_no}
        )


# ---- failure and reversal ---------------------------------------------------------------------


def failed(
    db: Session,
    payment_no: str,
    user_id: int,
    *,
    reason: str,
    value_date: date,
    bank_line_id: int | None = None,
    evidence: Evidence | None = None,
    tenant: str | None = None,
) -> dict[str, Any]:
    """The bank returned the payment: its invoices are open and due again, and someone is asked to pay again."""
    if not reason.strip():
        raise InvoiceError("a reason is needed")
    if value_date > business_today():
        raise InvoiceError("the value date cannot be in the future")
    pay = db.execute(text("select * from payment where no = :n for update"), {"n": payment_no}).mappings().first()
    if pay is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    if pay["status"] == "settled":
        return reversed(
            db,
            payment_no,
            user_id,
            reason=reason,
            bank_line_id=bank_line_id,
            evidence=evidence,
            require_evidence=False,
            as_failure=True,
            tenant=tenant,
        )
    if pay["status"] not in ("in_file", RECORDED):
        raise InvoiceError(f"{payment_no} is {pay['status']}; only a payment the bank has not settled can fail")
    if bank_line_id is None and evidence is None:
        raise InvoiceError("give the bank's credit line or a proof of the return")
    _recorder_ok(db, payment_no, user_id)
    doc_id = None
    if evidence is not None:
        saved = files.save_file(
            db, tenant or db.info.get("slug") or "", evidence.data, filename=evidence.filename,
            content_type=evidence.content_type, doc_type="payment_evidence", uploaded_by=user_id,
            linked_type="payment", linked_id=payment_no, commit=False,
        )  # fmt: skip
        doc_id = saved.id
    if bank_line_id is not None:
        _use_credit_line(db, bank_line_id, payment_no, user_id)
    db.execute(
        text(
            "update payment set status = 'failed', failed_by = :by, failed_at = now(), fail_reason = :r, "
            "fail_line_id = :l, evidence_document_id = coalesce(:e, evidence_document_id) where no = :n"
        ),
        {"by": str(user_id), "r": reason.strip(), "l": bank_line_id, "e": doc_id, "n": payment_no},
    )
    invoices = _reopen(db, payment_no)
    if pay["type"] == "advance":
        request_id = db.execute(
            text("select request_id from advance where payment_no = :p"), {"p": payment_no}
        ).scalar()
        db.execute(text("delete from advance where payment_no = :p"), {"p": payment_no})
        tds.remove_advance(db, payment_no)
        db.execute(
            text("update advance_request set status = 'approved', payment_no = null where id = :i"), {"i": request_id}
        )
    supplier = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": pay["supplier_code"]}
    ).scalar()
    audit.record(
        db, user(user_id), "payment.fail", "payment", payment_no,
        after={"reason": reason.strip(), "value_date": value_date, "invoices": invoices, "line": bank_line_id},
    )  # fmt: skip
    if tenant:
        tasks.create_task(
            db, tenant, kind="payment_failed",
            title=f"Pay {supplier} again: {reason.strip()}", assignee=users.first_with_role(db, "Finance", "AP"),
            sla_hours=24, payload={"payment": payment_no, "supplier": pay["supplier_code"], "reason": reason.strip()},
            actor=user(user_id),
        )  # fmt: skip
    _run_done(db, str(pay["run_no"]))
    _return_notice(db, payment_no, reason.strip())
    emails.commit_and_send(db)
    return {"status": "failed", "payment": payment_no, "invoices": invoices}


def _reopen(db: Session, payment_no: str) -> list[str]:
    out = []
    for r in db.execute(
        text(
            "select a.invoice_no from payment_allocation a join invoice i on i.no = a.invoice_no "
            "where a.payment_no = :p and i.type = 'invoice'"
        ),
        {"p": payment_no},
    ):
        db.execute(
            text(
                "update invoice set status = 'approved', paid_on = null, discount_taken = 0 "
                "where no = :n and status = 'paid'"
            ),
            {"n": r[0]},
        )
        db.execute(text("update invoice set in_run = null where no = :n"), {"n": r[0]})
        out.append(str(r[0]))
    return out


def reversed(
    db: Session,
    payment_no: str,
    user_id: int,
    *,
    reason: str,
    bank_line_id: int | None = None,
    evidence: Evidence | None = None,
    require_evidence: bool = True,
    as_failure: bool = False,
    tenant: str | None = None,
) -> dict[str, Any]:
    """A settlement is undone: the invoices are open, the budget is taken back, the closed order lines reopen."""
    if not reason.strip():
        raise InvoiceError("a reason is needed")
    pay = db.execute(text("select * from payment where no = :n for update"), {"n": payment_no}).mappings().first()
    if pay is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    if pay["status"] != "settled":
        raise InvoiceError(f"{payment_no} is {pay['status']}; only a settled payment is reversed")
    _recorder_ok(db, payment_no, user_id)
    if require_evidence and bank_line_id is None and evidence is None:
        raise InvoiceError("give the bank's line or a proof of the reversal")
    doc_id = None
    if evidence is not None:
        saved = files.save_file(
            db, db.info.get("slug") or "", evidence.data, filename=evidence.filename,
            content_type=evidence.content_type, doc_type="payment_evidence", uploaded_by=user_id,
            linked_type="payment", linked_id=payment_no, commit=False,
        )  # fmt: skip
        doc_id = saved.id
    if bank_line_id is not None:
        _use_credit_line(db, bank_line_id, payment_no, user_id)
    if pay["type"] == "advance":
        used = (
            db.execute(
                text(
                    "select i.no from advance_adjustment a join invoice i on i.no = a.invoice_no "
                    "where a.advance_payment_no = :p and a.amount > 0"
                ),
                {"p": payment_no},
            )
            .scalars()
            .all()
        )
        if used:
            raise InvoiceError(
                f"the advance was taken off {', '.join(str(n) for n in used)}: raise a debit note to recover it"
            )
    db.execute(
        text(
            "update payment set status = :st, fail_reason = :r, failed_by = :by, failed_at = now(), "
            "fail_line_id = :l, evidence_document_id = coalesce(:e, evidence_document_id) where no = :n"
        ),
        {
            "st": "failed" if as_failure else "reversed",
            "r": reason.strip(),
            "by": str(user_id),
            "l": bank_line_id,
            "e": doc_id,
            "n": payment_no,
        },
    )
    invoices = _reopen(db, payment_no)
    actor = user(user_id)
    orders: list[str] = []
    for a in db.execute(
        text("select a.invoice_no, i.type from payment_allocation a join invoice i on i.no = a.invoice_no "
             "where a.payment_no = :p and i.type = 'invoice'"), {"p": payment_no}
    ):  # fmt: skip
        budget_ledger.reverse_payment(db, str(a[0]), actor, business_today())
        orders += _orders_of(db, str(a[0]))
    if pay["type"] == "advance":
        request_id = db.execute(
            text("select request_id from advance where payment_no = :p"), {"p": payment_no}
        ).scalar()
        db.execute(
            text("update advance set paid_on = null, settled_on = null where payment_no = :p"), {"p": payment_no}
        )
        db.execute(text("update advance_request set status = 'approved' where id = :i"), {"i": request_id})
        tds.remove_advance(db, payment_no)
    audit.record(
        db,
        actor,
        "payment.fail" if as_failure else "payment.reverse",
        "payment",
        payment_no,
        after={"reason": reason.strip(), "invoices": invoices, "line": bank_line_id},
    )
    # a reversal tells the same people as a bank return: the supplier, and Finance to pay again
    supplier = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"),
        {"c": pay["supplier_code"]},
    ).scalar()
    _return_notice(db, payment_no, reason.strip(), reversal=not as_failure)
    tenant = tenant or db.info.get("slug")
    if tenant:
        tasks.create_task(
            db,
            tenant,
            kind="payment_failed",
            title=f"Pay {supplier} again: {reason.strip()}",
            assignee=users.first_with_role(db, "Finance", "AP"),
            sla_hours=24,
            payload={"payment": payment_no, "supplier": pay["supplier_code"], "reason": reason.strip()},
            actor=actor,
        )
    db.commit()
    from p2p.orders import closure  # noqa: PLC0415 - closure reads payments

    closure.recheck(db, orders, f"payment {payment_no} reversed", actor)
    emails.commit_and_send(db)
    return {"status": "failed" if as_failure else "reversed", "payment": payment_no, "invoices": invoices}


def _orders_of(db: Session, invoice_no: str) -> list[str]:
    return [
        str(r[0])
        for r in db.execute(
            text("select distinct po_no from invoice_line where invoice_no = :n and po_no is not null"),
            {"n": invoice_no},
        )
    ]


# ---- the supplier is told ---------------------------------------------------------------------


def _advice_contact(db: Session, supplier: str) -> tuple[str, str | None] | None:
    row = db.execute(
        text(
            "select email, name from supplier_contact where supplier_code = :c and email is not null "
            "order by (role = 'accounts') desc, is_primary desc nulls last, id limit 1"
        ),
        {"c": supplier},
    ).first()
    return (str(row[0]), row[1]) if row else None


def _invoice_advice(db: Session, payment_no: str, *, set_off: bool = False) -> list[str]:
    tax: dict[str, list[str]] = {}
    for row in db.execute(
        text("""
            select e.invoice_no, e.section, e.section_code, e.rate, e.base, e.amount, r.act, r.new_act_ref
            from payment_allocation a
            join tds_entry e on e.invoice_no = a.invoice_no and e.status = 'confirmed'
            left join ref_tds_section r on r.id = e.ref_tds_section_id
            where a.payment_no = :p order by e.invoice_no, e.section_code, e.id
        """),
        {"p": payment_no},
    ).mappings():
        code = row["section_code"]
        section = rules.section_label(code, row["act"], row["new_act_ref"]) if code and row["act"] else row["section"]
        tax.setdefault(row["invoice_no"], []).append(
            f"  TDS {section}, rate {format_qty(row['rate'])}%, base {format_inr(row['base'])}, "
            f"amount {format_inr(row['amount'])}"
        )
    lines = []
    for row in db.execute(
        text("""
            select i.no, i.supplier_invoice_no, i.invoice_date, i.total, i.tds_amount, i.advance_used,
                   a.discount, greatest(a.amount - a.discount, 0) as net_paid
            from payment_allocation a join invoice i on i.no = a.invoice_no
            where a.payment_no = :p and i.type = 'invoice' order by i.no
        """),
        {"p": payment_no},
    ).mappings():
        lines.append(
            f"{row['supplier_invoice_no']} dated {row['invoice_date']:%d %b %Y}: gross {format_inr(row['total'])}, "
            f"TDS {format_inr(row['tds_amount'])}, advance taken off {format_inr(row['advance_used'])}, "
            f"discount {format_inr(row['discount'])}, "
            + ("settled by set-off" if set_off else f"net paid {format_inr(row['net_paid'])}")
        )
        lines.extend(tax.get(row["no"], ()))
    return lines


def _remit(db: Session, payment_no: str, on: date) -> None:
    """The payment advice: fixed words, one line per invoice and note, never a reference nobody gave (12.9)."""
    pay = db.execute(text("select * from payment where no = :n"), {"n": payment_no}).mappings().one()
    contact = _advice_contact(db, str(pay["supplier_code"]))
    if contact is None:
        return
    company, tan = db.execute(text("select coalesce(legal_name, short_name), tan from company limit 1")).first() or (
        None,
        None,
    )
    link = pay["utr"] or pay["no"]
    reference_label = "UTR" if pay["utr"] else "Payment reference"
    set_off = not D(pay["amount"]) and pay["type"] != "advance"  # notes or advances covered all of it: no money moved
    paid = (
        f"has paid nothing on {on:%d %b %Y}: what is owed was set off"
        if set_off
        else f"has paid {format_inr(pay['amount'])} on {on:%d %b %Y}"
    )
    body = (
        f"Payment advice {pay['no']}. {company or 'Our company'} {paid}. {reference_label}: {link}."
        f"\nPayer TAN: {tan or 'Not on file'}."
    )
    if pay["type"] == "advance":
        body += f"\nAdvance against order {pay['po_no']}."
    for a in db.execute(
        text(
            "select i.no, i.supplier_invoice_no, i.invoice_date, i.type, a.amount, a.discount, i.reason "
            "from payment_allocation a join invoice i on i.no = a.invoice_no where a.payment_no = :p "
            "order by i.type, i.no"
        ),
        {"p": payment_no},
    ).mappings():
        if D(a["amount"]) < 0:
            what = "Your credit note" if a["type"] == "credit_note" else "Our debit note"
            extra = f" ({a['reason']})" if a["reason"] else ""
            body += f"\n{what} {a['supplier_invoice_no']}{extra}: -{format_inr(-D(a['amount']))}"
    total_tds = (
        db.execute(
            text("select coalesce(sum(amount), 0) from tds_entry where payment_no = :p"), {"p": payment_no}
        ).scalar_one()
        if pay["type"] == "advance"
        else D(pay["tds_amount"])
    )
    if D(total_tds):
        body += f"\nTax deducted at source: {format_inr(total_tds)}"
        body += "\nThe TDS certificate for the quarter will follow."
    if D(pay["msme_interest"]):
        body += f"\nInterest to a small supplier: {format_inr(pay['msme_interest'])}"
    if pay["type"] != "advance":
        body += "\n\nInvoices covered:\n" + "\n".join(_invoice_advice(db, payment_no, set_off=set_off)) + "\n"
    body += f"\nTotal paid: {format_inr(pay['amount'])}" + (" (nothing to pay: set off)" if set_off else "") + "\n"
    by_bank = db.execute(
        text("select amount from bank_statement_line where id = :i"), {"i": pay["settled_line_id"]}
    ).scalar()
    if by_bank is not None and D(by_bank) != D(pay["amount"]):  # Finance accepted the difference
        body += f"The bank's statement shows {format_inr(by_bank)}.\n"
    emails.send_linked_email(
        db,
        contact[0],
        f"Payment advice {pay['no']}",
        body,
        linked_type="payment",
        linked_ref=payment_no,
        supplier_code=pay["supplier_code"],
    )
    db.execute(text("update payment set remittance_sent_at = :n where no = :p"), {"n": business_now(), "p": payment_no})
    audit.record(db, audit.SYSTEM, "payment.remit", "payment", payment_no, after={"to": contact[0], "ref": link})
    # the caller commits; the outbox sends it then (platform/emails.commit_and_send or the email job)
    db.info.setdefault("queued_mail", []).append(payment_no)


def _return_notice(db: Session, payment_no: str, reason: str, *, reversal: bool = False) -> None:
    """Told only when an advice went before: the payment came back (or was reversed) and the invoices are open again."""
    pay = db.execute(text("select * from payment where no = :n"), {"n": payment_no}).mappings().one()
    if pay["remittance_sent_at"] is None:
        return
    contact = _advice_contact(db, str(pay["supplier_code"]))
    if contact is None:
        return
    on = pay["value_date"] or pay["run_date"]
    what = "was reversed" if reversal else "was returned by the bank"
    body = (
        f"Our payment {pay['no']} of {format_inr(pay['amount'])} on {on:%d %b %Y} "
        f"(reference {pay['utr'] or pay['no']}) {what}: {reason}. "
        "The invoices are open and will be paid again."
    )
    emails.send_linked_email(
        db,
        contact[0],
        f"Payment {pay['no']} was reversed" if reversal else f"Payment {pay['no']} was returned",
        body,
        linked_type="payment",
        linked_ref=payment_no,
        supplier_code=pay["supplier_code"],
    )
    audit.record(
        db,
        audit.SYSTEM,
        "payment.remit",
        "payment",
        payment_no,
        after={"returned": True, "reversal": reversal, "reason": reason},
    )
