"""The payment screens' API: what is due, planning and approving a run, recording and settling payments, TDS, advances
and notes (4.5). Every read needs a payment permission; a step person may read their own run."""

import csv
import io
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import payment as payment_rules
from p2p.formulas import quantities as input_rules
from p2p.formulas.calendar import business_today
from p2p.invoices import (
    advances,
    bank_cooling,
    bank_details_links,
    bank_statement,
    notes,
    runs,
    settlement,
    statement_columns,
    tds,
    to_pay,
)
from p2p.invoices.service import InvoiceError
from p2p.masters import bank_changes, suppliers
from p2p.platform import input_policy, parsing, permissions, routing
from p2p.platform.permissions import refused, require
from p2p.platform.reconciliation_api import wire
from p2p.platform.rows import rows as _rows

router = APIRouter(prefix="/api", tags=["payments"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
T = TypeVar("T")

TWO_HUNDRED_TWO = (
    "the bank is closed", "a run cannot be dated", "the value date", "give the bank reference",
    "a bank reference is", "the refund must", "say which rows", "a reason is needed to change",
    "the advance must", "the terms allow", "the amounts differ", "the statement needs",
)  # fmt: skip
MAX_CHOSEN = 500  # invoices one run may be asked for by number
FORBIDDEN = (
    "segregation of duties",
    "this run waits",
    "this advance waits",
    "this person approved",
    "only that person",
    "not your step",
)


def _money(value: Any) -> str | None:
    return None if value is None else str(value)


def _date(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(422, f"{field} must be a date like 2026-11-20") from None


def _call[T](call: Callable[[], T]) -> T:
    try:
        return call()
    except InvoiceError as exc:
        message = str(exc)
        if "does not exist" in message:
            raise HTTPException(404, message) from None
        if message.startswith(FORBIDDEN) or any(message.startswith(w) for w in FORBIDDEN):
            raise HTTPException(403, message) from None
        if message.startswith(TWO_HUNDRED_TWO):
            raise HTTPException(422, message) from None
        raise HTTPException(409, message) from None


def _may_read(db: Session, ctx: routing.TenantContext, run_no: str | None = None) -> None:
    if permissions.can_anywhere(db, ctx.user_id, "payment.view") or permissions.can_anywhere(
        db, ctx.user_id, "payment.approve"
    ):
        return
    if run_no:
        from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - a small lookup

        me = org_code_of(db, ctx.user_id)
        if (
            me
            and db.execute(
                text(
                    "select 1 from payment_run_approval where run_no = :r and (approver = :m or delegate = :m) limit 1"
                ),
                {"r": run_no, "m": me},
            ).first()
        ):
            return
    raise refused("payment.view", "payment.approve")


# ---- what is due -------------------------------------------------------------------------------


@router.get("/payment-runs/due")
def due(
    db: Db, ctx: Ctx, on: str | None = None, window: str | None = None, include_later: bool = False
) -> dict[str, Any]:
    """What a run on a date would pay (small suppliers first), and what is held back and why."""
    _may_read(db, ctx)
    run_date = _date(on, "Payment run date") if on else business_today()
    days = _window(window, input_policy.DUE_VIEW_WINDOW_MAX)
    rows: list[dict[str, Any]] = []
    for adv in runs.due_advances(db):
        supplier = _rows(
            db, "select coalesce(trade_name, legal_name) as name from supplier where code = :c", c=adv["supplier_code"]
        )
        hold = tds.preview_advance(db, str(adv["po_no"]), Decimal(str(adv["taxable"])), run_date)
        rows.append(
            {
                "kind": "advance", "invoice": None, "po_no": adv["po_no"],
                "supplier_code": adv["supplier_code"], "supplier": supplier[0]["name"] if supplier else adv["supplier_code"],
                "due_date": run_date.isoformat(), "pay_by": run_date.isoformat(), "msme": False,
                "msme_deadline": None, "total": _money(adv["gross"]), "tds": str(sum((r.amount for r in hold), Decimal(0))),
                "tds_status": None, "credit": None, "advance": None, "discount": None, "interest": None,
                "net": _money(Decimal(str(adv["gross"])) - sum((r.amount for r in hold), Decimal(0))),
                "taxable": _money(adv["taxable"]),
            }
        )  # fmt: skip
    for row in runs.due_invoices(db, run_date, days):
        p = payment_payable(db, row["no"], run_date)
        supplier = _rows(
            db, "select coalesce(trade_name, legal_name) as name from supplier where code = :c", c=row["supplier_code"]
        )
        rows.append(
            {
                "kind": "invoice", "invoice": row["no"], "po_no": None,
                "supplier_code": row["supplier_code"], "supplier": supplier[0]["name"] if supplier else row["supplier_code"],
                "due_date": row["due_date"].isoformat() if row["due_date"] else None,
                "pay_by": (row["pay_by"] or row["due_date"]).isoformat() if row["pay_by"] or row["due_date"] else None,
                "msme": bool(row["msme"]),
                "msme_deadline": row["msme_deadline"].isoformat() if row.get("msme_deadline") else None,
                "tds_status": tds.status_of(db, row["no"]) or "confirmed",
                "total": _money(p.total), "tds": _money(p.tds), "credit": _money(p.credit),
                "advance": _money(p.advance), "discount": _money(p.discount),
                "discount_until": p.window_end.isoformat() if p.window_end else None,
                "interest": _money(p.interest), "net": _money(p.net + p.interest),
            }
        )  # fmt: skip
    held = [
        {
            "item": h["no"],
            "supplier_code": h["supplier_code"],
            "due_date": h["due_date"].isoformat() if h["due_date"] else None,
            "reason": h["reason"],
            "amount": _money(h["total"]),
        }
        for h in runs.held_back(db, run_date, days)
    ]
    result: dict[str, Any] = {"due": rows, "held": held}
    if (
        include_later
        and days is not None
        and days < input_policy.DUE_VIEW_WINDOW_MAX
        and not any(row["kind"] == "invoice" for row in rows)
    ):
        result["later"] = _later_due(db, run_date)
    return result


@router.get("/payment-runs/to-pay")
def to_pay_list(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Every approved invoice not yet in a run, soonest due first, with what stops it being paid now."""
    _may_read(db, ctx)
    return wire(to_pay.to_pay(db, business_today()))  # type: ignore[no-any-return]


@router.get("/supplier-bank-changes")
def bank_change_list(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """Supplier bank-detail changes waiting for verification (account numbers masked)."""
    _may_read(db, ctx)
    return wire(bank_changes.pending(db))  # type: ignore[no-any-return]


def _later_due(db: Session, run_date: date) -> dict[str, Any] | None:
    horizon = input_policy.DUE_VIEW_WINDOW_MAX
    invoices = [
        row
        for row in runs.due_invoices(db, run_date, horizon)
        if (row["pay_by"] or row["due_date"]) <= run_date + timedelta(days=horizon)
    ]
    if not invoices:
        return None
    first = min(invoices, key=lambda row: row["due_date"] or row["pay_by"])
    supplier = db.scalar(
        text("select coalesce(nullif(trade_name, ''), legal_name) from supplier where code = :c"),
        {"c": first["supplier_code"]},
    )
    return {
        "count": len(invoices),
        "first_due_date": (first["due_date"] or first["pay_by"]).isoformat(),
        "supplier": supplier or first["supplier_code"],
        "total": _money(sum((Decimal(row["total"]) for row in invoices), Decimal(0))),
        "window_days": max(((row["pay_by"] or row["due_date"]) - run_date).days for row in invoices),
    }


def payment_payable(db: Session, invoice_no: str, on: date) -> Any:
    from p2p.invoices import payment  # noqa: PLC0415 - kept local so the API's imports stay small

    return payment.payable(db, invoice_no, on)


# ---- runs -------------------------------------------------------------------------------------


@router.get("/payment-runs")
def list_runs(db: Db, ctx: Ctx, mine: bool = False) -> list[dict[str, Any]]:
    _may_read(db, ctx)
    if mine:
        from p2p.approvals.workflow import org_code_of  # noqa: PLC0415

        person = org_code_of(db, ctx.user_id)
        if person is None:
            return []
        return [
            {"id": r["no"], "run_date": r["run_date"].isoformat(), "total": _money(r["total"]), "owner": r["owner"]}
            for r in _rows(
                db,
                """
                select r.no, r.run_date, r.total, o.name as owner
                from payment_run r join lateral (
                    select a.approver, a.delegate from payment_run_approval a
                    where a.run_no = r.no and a.approved_by is null order by a.step limit 1
                ) step on true
                left join org_user o on o.code = coalesce(step.delegate, step.approver)
                where r.status = 'proposed' and (r.proposed_by <> :user_ref or :single)
                  and :person in (step.approver, step.delegate)
                order by r.created_at desc, r.no desc
                """,
                user_ref=str(ctx.user_id),
                person=person,
                single=runs.single_signer(db),
            )
        ]
    rows = _rows(
        db,
        """
        select r.no, r.run_date, r.status, r.total, r.created_at, r.approved_at, r.cancel_reason,
               r.proposed_by, r.proposal_id,
               (select count(*) from payment p where p.run_no = r.no) as payments,
               (select count(*) from payment_allocation a join payment p on p.no = a.payment_no
                join invoice i on i.no = a.invoice_no where p.run_no = r.no and i.type = 'invoice') as invoices,
               (select count(*) from payment p where p.run_no = r.no and p.status in ('failed', 'reversed')) as returned,
               (select count(*) from payment p where p.run_no = r.no and p.status = 'settled'
                and exists (select 1 from bank_statement_line b where b.payment_no = p.no
                            and b.status in ('matched', 'confirmed'))) as bank_matched,
               o.name as next_approver
        from payment_run r
        left join lateral (
            select coalesce(delegate, approver) as person from payment_run_approval
            where run_no = r.no and approved_by is null order by step limit 1
        ) waiting on true
        left join org_user o on o.code = waiting.person
        order by r.created_at desc, r.no desc
        """,
    )
    shown = runs.shown_status(db, {r["no"]: r["status"] for r in rows})
    return [
        {
            "id": r["no"],
            "run_date": r["run_date"].isoformat(),
            "status": r["status"],
            "shown": shown.get(r["no"]),
            "total": _money(r["total"]),
            "payments": r["payments"],
            "invoices": r["invoices"],
            "returned": r["returned"],
            "cancel_reason": r["cancel_reason"],
            "created_at": r["created_at"].isoformat(),
            "approved_at": r["approved_at"].isoformat() if r["approved_at"] else None,
            "bank_matched": r["bank_matched"],
            "next_approver": r["next_approver"],
            "automatic": r["proposed_by"] == runs.AUTOMATIC.id,
            "awaiting_review": runs.awaiting_review(r),
        }
        for r in rows
    ]


@router.get("/payments/{no}/run", dependencies=[Depends(permissions.require_any("payment.view", "payment.approve"))])
def run_for_payment(no: str, db: Db) -> dict[str, str]:
    found = _rows(db, "select run_no from payment where no = :n", n=no)
    run_no = found[0]["run_no"] if found else None
    if not run_no:
        raise HTTPException(404, "Payment run not found")
    return {"run": str(run_no)}


@router.get("/payment-runs/{no}")
def get_run(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    _may_read(db, ctx, no)
    found = _rows(db, "select * from payment_run where no = :n", n=no)
    if not found:
        raise HTTPException(404, "Not found")
    r = found[0]
    automatic = r["proposed_by"] == runs.AUTOMATIC.id
    review = runs.awaiting_review(r)
    evidence = (
        _rows(
            db,
            "select after from audit_event where action = 'payment_run.propose' and entity = 'payment_run' "
            "and entity_id = :n order by id limit 1",
            n=no,
        )
        if automatic
        else []
    )
    selection = (evidence[0]["after"] or {}) if evidence else {}
    priority = {item["invoice"]: n for n, item in enumerate(selection.get("selection", []))}
    cooling = {f["payment"]: f for f in bank_cooling.flags(db, no)}
    payments = []
    for p in _rows(
        db,
        """
        select p.*, coalesce(s.trade_name, s.legal_name) as supplier, s.msme_category, b.account_no,
               failure.owner
        from payment p join supplier s on s.code = p.supplier_code
        left join supplier_bank_account b on b.id = p.bank_account_id and b.supplier_code = p.supplier_code
        left join lateral (
            select u.display_name as owner from task t join user_profile u on u.user_id = t.assignee
            where t.kind = 'payment_failed' and t.status in ('open', 'overdue') and t.payload->>'payment' = p.no
            order by t.id desc limit 1
        ) failure on p.status = 'failed'
        where p.run_no = :n order by p.no
        """,
        n=no,
    ):
        allocations = _rows(
            db,
            """
            select a.invoice_no, a.amount, a.discount, i.supplier_invoice_no, i.type,
                   i.total as gross, coalesce(i.pay_by, i.due_date) as pay_by
            from payment_allocation a join invoice i on i.no = a.invoice_no
            where a.payment_no = :p order by a.invoice_no
            """,
            p=p["no"],
        )
        if priority:
            allocations.sort(key=lambda a: priority.get(a["invoice_no"], len(priority)))
        invoice_total = sum((a["gross"] for a in allocations if a["type"] == "invoice"), Decimal(0))
        deductions = invoice_total + p["msme_interest"] - p["amount"]
        payments.append(
            {
                "id": p["no"],
                "kind": p["type"],
                "po_no": p["po_no"],
                "supplier": p["supplier"],
                "supplier_code": p["supplier_code"],
                "account_mask": suppliers.mask(p["account_no"]) if p["account_no"] else None,
                "msme": str(p["msme_category"] or "").lower() in {"micro", "small"},
                "remittance_sent": p["remittance_sent_at"] is not None,
                "due_date": min(
                    (a["pay_by"].isoformat() for a in allocations if a["type"] == "invoice" and a["pay_by"]),
                    default=None,
                ),
                "invoice_total": _money(invoice_total) if p["type"] == "invoice" else None,
                "discount": _money(sum((a["discount"] for a in allocations), Decimal(0))),
                "deductions": _money(deductions) if p["type"] == "invoice" else None,
                "amount": _money(p["amount"]),
                "tds": _money(p["tds_amount"]),
                "interest": _money(p["msme_interest"]),
                "mode": p["mode"],
                "utr": p["utr"],
                "status": p["status"],
                "value_date": p["value_date"].isoformat() if p["value_date"] else None,
                "recorded_by": p["recorded_by"],
                "evidence": p["evidence_document_id"],
                "fail_reason": payment_rules.bank_return_reason(p["fail_reason"]) if p["fail_reason"] else None,
                "owner_name": p["owner"],
                "settled_at": p["settled_at"].isoformat() if p["settled_at"] else None,
                "bank_changed": _bank_changed(db, cooling.get(p["no"])),
                "invoices": [
                    {
                        "id": a["invoice_no"],
                        "number": a["supplier_invoice_no"],
                        "type": a["type"],
                        "amount": _money(a["amount"]),
                        "discount": _money(a["discount"]),
                    }
                    for a in allocations
                ],
            }
        )
    page = runs.run_page(db, no)
    current = page["current"]
    can_approve = False
    if r["status"] == "proposed" and current is not None:
        from p2p.approvals.workflow import org_code_of  # noqa: PLC0415

        me = org_code_of(db, ctx.user_id)
        can_approve = (
            (str(ctx.user_id) != r["proposed_by"] or runs.single_signer(db))
            and me is not None
            and me in {current["approver"], current["delegate"]}
        )
    removed = [
        {
            "item": (a["after"] or {}).get("item"),
            "reason": (a["after"] or {}).get("reason"),
        }
        for a in _rows(
            db,
            "select after from audit_event where action = 'payment_run.item_removed' and entity_id = :n order by id",
            n=no,
        )
    ]
    amount_keys = ("invoice_total", "discount", "tds")
    totals = {key: str(sum((Decimal(p[key] or "0") for p in payments), Decimal(0))) for key in amount_keys}
    pending = runs.pending_tds(db, runs.run_invoices(db, no)) if review else []
    return {
        "id": r["no"],
        "run_date": r["run_date"].isoformat(),
        "created_at": r["created_at"].isoformat(),
        "approved_at": r["approved_at"].isoformat() if r["approved_at"] else None,
        "cancelled_at": r["cancelled_at"].isoformat() if r["cancelled_at"] else None,
        "totals": totals,
        "bank_preview": _bank_preview(r["file_text"])
        if permissions.can_anywhere(db, ctx.user_id, "payment.view")
        else None,
        "status": r["status"],
        "shown": runs.shown_status(db, {no: r["status"]}).get(no),
        "total": _money(r["total"]),
        "proposed_by": r["proposed_by"],
        "automatic": automatic,
        "awaiting_review": review,
        "can_submit_review": review and permissions.can_anywhere(db, ctx.user_id, "payment.propose"),
        "pending_tds_invoices": pending,
        "proposal_decisions": selection.get("decisions", []),
        "approved_by": r["approved_by"],
        "rule": f"{r['rule_code']} v{r['rule_version']}" if r["rule_code"] else None,
        "cancel_reason": r["cancel_reason"],
        "has_file": bool(r["file_text"]),
        "file_take_back": runs.file_take_back_waiting(db, no),
        "payments": payments,
        "steps": page["steps"],
        "can_approve": can_approve,
        "needs_code": not review and (automatic or Decimal(str(r["total"])) > 0) and runs.needs_signoff_code(db, r),
        "removed": removed,
        "can_file": r["status"] == "approved",
        "can_record": permissions.can_anywhere(db, ctx.user_id, "payment.record"),
        "can_import_statement": permissions.can_anywhere(db, ctx.user_id, "payment.propose"),
        "can_verify_bank": permissions.can_anywhere(db, ctx.user_id, "payment.propose"),
        "can_cancel": r["status"] in ("proposed", "approved"),
    }


def _bank_changed(db: Session, flag: dict[str, Any] | None) -> dict[str, Any] | None:
    """The warning on a payment whose bank account changed too recently (see invoices/bank_cooling.py)."""
    if flag is None:
        return None
    who = (
        db.execute(
            text("select display_name from user_profile where cast(user_id as text) = :u"), {"u": flag["checked_by"]}
        ).scalar()
        if flag["checked_by"]
        else None
    )
    return {
        **{k: flag[k] for k in ("account", "checked", "checked_by", "reason", "wait_days")},
        "checked_by_name": who,
        "changed_on": flag["changed_on"].isoformat(), "paid_from": flag["paid_from"].isoformat(),
    }  # fmt: skip


def _bank_preview(file_text: str | None) -> str | None:
    if not file_text:
        return None
    reader = csv.DictReader(io.StringIO(file_text))
    if reader.fieldnames != list(runs.FILE_HEADER):
        return None
    shown = list(reader)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(runs.FILE_HEADER)
    for row in shown[:3]:
        values = [row.get(key) for key in runs.FILE_HEADER]
        values[2] = suppliers.mask(values[2]) if values[2] else ""
        writer.writerow(values)
    if len(shown) > 3:
        out.write(f"… {len(shown) - 3} more\n")
    return out.getvalue()


def _window(raw: object, maximum: int = input_policy.PAYMENT_WINDOW_MAX) -> int | None:
    if raw in (None, ""):
        return None
    try:
        return input_rules.integer(raw, "Payment window days", maximum=maximum)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/payment-runs")
def propose(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))]
) -> dict[str, Any]:
    run_date = _date(payload.get("run_date") or business_today().isoformat(), "run_date")
    window = _window(payload.get("window_days"))
    chosen = _names(payload, "invoices")
    po_nos = _names(payload, "advances")
    advances_only = bool(po_nos) and not chosen
    include = payload.get("include_advances", chosen is None and po_nos is None) not in (False, "false", "0", 0)
    return _call(lambda: runs.propose_run(
        db, run_date, ctx.user_id,
        window_days=window, invoice_nos=None if advances_only else chosen,
        include_advances=include or bool(po_nos), advances_only=advances_only, po_nos=po_nos or None, tenant=ctx.slug,
    ))  # fmt: skip


def _names(payload: dict[str, Any], key: str) -> list[str] | None:
    """A list of document numbers the caller chose, or None when it named none."""
    chosen = payload.get(key)
    if chosen is not None and not (
        isinstance(chosen, list) and len(chosen) <= MAX_CHOSEN and all(isinstance(no, str) for no in chosen)
    ):
        raise HTTPException(422, f"{key} must be a list of document numbers")
    return chosen


@router.post("/payment-runs/{no}/submit")
def submit_review(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))]
) -> dict[str, Any]:
    return _call(lambda: runs.submit_review(db, no, ctx.user_id, ctx.slug))


@router.post("/payment-runs/{no}/code")
def send_code(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    return {"sent_to": _call(lambda: runs.send_code(db, no, ctx.user_id))}


@router.post("/payment-runs/{no}/approve")
def approve(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    return _call(lambda: runs.approve_step(db, no, ctx.user_id, payload.get("code"), payload.get("note")))


@router.post("/payment-runs/{no}/reject")
def reject(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    reason = str(payload.get("reason") or "")
    if not reason.strip():
        raise HTTPException(422, "a reason is required to reject a run")
    _call(lambda: runs.reject(db, no, ctx.user_id, reason))
    return {"status": "cancelled"}


@router.post("/payment-runs/{no}/payments/{pay_no}/bank-verified")
def bank_verified(
    no: str,
    pay_no: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
) -> dict[str, Any]:
    """Finance ticks 'verified with supplier' for a payment to a bank account changed a few days ago, with a reason."""
    return _call(lambda: bank_cooling.mark_verified(db, no, pay_no, ctx.user_id, str(payload.get("reason") or "")))


@router.post("/payment-runs/{no}/cancel")
def cancel(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))]
) -> dict[str, Any]:
    reason = str(payload.get("reason") or "cancelled").strip()

    def work() -> dict[str, Any]:
        run = _rows(db, "select status, proposed_by from payment_run where no = :n", n=no)
        if not run:
            raise InvoiceError(f"{no} does not exist")
        runs.cancel(db, no, ctx.user_id, reason)
        db.commit()
        return {"status": "cancelled"}

    return _call(work)


@router.post("/payment-runs/{no}/file")
def make_file(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))]
) -> dict[str, Any]:
    return _call(lambda: {"run": no, "status": "file_generated", "file": runs.generate_file(db, no, ctx.user_id)})


@router.post("/payment-runs/{no}/cancel-file")
def cancel_file(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))]
) -> dict[str, Any]:
    """Ask for the bank file to be taken back (wrong, never sent, refused by the bank): a second person decides."""
    reason = str(payload.get("reason") or "")
    if not reason.strip():
        raise HTTPException(422, "a reason is needed")
    pid = _call(lambda: runs.request_cancel_file(db, no, reason, ctx.user_id, tenant=ctx.slug))
    return {"run": no, "proposal_id": pid, "status": "waiting for approval"}


@router.get("/payment-runs/{no}/file")
def get_file(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("payment.view"))]
) -> dict[str, Any]:
    rows = _rows(db, "select file_text, status from payment_run where no = :n", n=no)
    if not rows or not rows[0]["file_text"]:
        raise HTTPException(404, "No bank file has been made for this run")
    return {"run": no, "file": rows[0]["file_text"]}


@router.post("/payment-runs/{no}/paid")
def mark_paid(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    raise HTTPException(
        410,
        "Marking a run paid by hand is gone: record each payment with its bank reference, or import the bank statement",
    )


# ---- record, fail, reverse, statement ---------------------------------------------------------


def _proof(proof: UploadFile | None, need: bool) -> settlement.Evidence | None:
    if proof is None or not proof.filename:
        if need:
            raise HTTPException(422, "give the bank reference or a proof of payment")
        return None
    kind = proof.content_type or ""
    if not (kind == "application/pdf" or kind.startswith("image/")):
        raise HTTPException(422, "the proof is a PDF or an image")
    data = proof.file.read()
    return settlement.Evidence(data, proof.filename, kind)


@router.post("/payments/{no}/record")
def record(
    no: str,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.record"))],
    utr: Annotated[str | None, Form()] = None,
    value_date: Annotated[str | None, Form()] = None,
    proof: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:
    on = _date(value_date or business_today().isoformat(), "value_date")
    evidence = _proof(proof, need=not (utr or "").strip())
    return _call(lambda: settlement.record(
        db, no, ctx.user_id, utr=utr, value_date=on, evidence=evidence, tenant=ctx.slug,
    ))  # fmt: skip


@router.post("/payments/{no}/failed")
def failed(
    no: str,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.record"))],
    reason: Annotated[str, Form()] = "",
    value_date: Annotated[str | None, Form()] = None,
    bank_line_id: Annotated[int | None, Form()] = None,
    proof: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:
    on = _date(value_date or business_today().isoformat(), "value_date")
    evidence = _proof(proof, need=False)
    if not reason.strip():
        raise HTTPException(422, "a reason is needed")
    return _call(lambda: settlement.failed(
        db, no, ctx.user_id, reason=reason, value_date=on, bank_line_id=bank_line_id,
        evidence=evidence, tenant=ctx.slug,
    ))  # fmt: skip


@router.post("/payments/{no}/reverse")
def reverse(
    no: str,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.record"))],
    reason: Annotated[str, Form()] = "",
    bank_line_id: Annotated[int | None, Form()] = None,
    proof: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:
    if not reason.strip():
        raise HTTPException(422, "a reason is needed")
    evidence = _proof(proof, need=bank_line_id is None)
    return _call(lambda: settlement.reversed(
        db, no, ctx.user_id, reason=reason, bank_line_id=bank_line_id, evidence=evidence, tenant=ctx.slug,
    ))  # fmt: skip


@router.post("/payment-runs/statement")
async def import_bank_statement(
    request: Request,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
    account: str | None = None,
) -> dict[str, Any]:
    """The bank's statement as CSV text, or an uploaded CSV or Excel file (our template, or the bank's own layout once
    its columns are confirmed for the account). A debit settles its payment; possible returns are listed."""
    content_type = request.headers.get("content-type", "")
    source: str | bytes | None
    filename: str | None = None
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "upload the statement in 'file'")
        source = await upload.read(2_000_001)
        filename = getattr(upload, "filename", None) or "statement.csv"
        if len(source) > 2_000_000:
            raise HTTPException(422, "the statement is too large")
    else:
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(422, "send the statement as JSON or upload a CSV file") from None
        source = payload.get("csv") if isinstance(payload, dict) else None
        if isinstance(source, str) and len(source) > 2_000_000:
            raise HTTPException(422, "the statement is too large")
    if not source or (isinstance(source, str) and not source.strip()):
        raise HTTPException(422, "send the statement as CSV text in 'csv' or upload a CSV or Excel file")
    try:
        return bank_statement.import_statement(
            db, source, ctx.user_id, today=business_today(), tenant=ctx.slug, filename=filename, account=account
        )
    except statement_columns.NeedsMapping as exc:
        raise HTTPException(409, {"needs_mapping": True, "message": str(exc), "proposal": exc.proposal}) from None
    except (InvoiceError, parsing.UnsupportedDocument) as exc:
        raise HTTPException(422, str(exc)) from None


# ---- TDS --------------------------------------------------------------------------------------


@router.get("/tds")
def tds_rows(
    db: Db, ctx: Annotated[routing.TenantContext, Depends(require("tds.confirm"))], status: str = "proposed"
) -> list[dict[str, Any]]:
    if status != "proposed":
        raise HTTPException(422, "only the rows waiting for confirmation are listed here")
    return tds.pending(db)


@router.get("/tds/sections")
def tds_sections(
    db: Db, ctx: Annotated[routing.TenantContext, Depends(require("tds.confirm"))]
) -> list[dict[str, Any]]:
    """The sections the tax table has a rate for today: the choices when a person changes a row's section."""
    return tds.sections(db, business_today())


@router.get("/tds/monthly", response_model=None)
def monthly_tds(db: Db, ctx: Ctx, download: bool = False) -> Response | dict[str, Any]:
    permissions.need_any(db, ctx.user_id, "tds.confirm", "payment.view")
    current = business_today().replace(day=1)
    previous = (current - timedelta(days=1)).replace(day=1)
    rows = _rows(
        db,
        """
        select section_code, section, rate, sum(amount) as amount
        from tds_entry
        where status = 'confirmed' and booked_on >= :start and booked_on < :end and amount <> 0
        group by section_code, section, rate order by section_code, section, rate
        """,
        start=previous,
        end=current,
    )
    if download:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(("Month", "Section code", "Rate (%)", "Confirmed amount (INR)"))
        for row in rows:
            code = row["section_code"] or ""
            writer.writerow((previous.isoformat()[:7], code if code.isalnum() else "", row["rate"], row["amount"]))
        filename = "tds-" + previous.isoformat()[:7] + ".csv"
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )
    return {
        "month": previous.isoformat()[:7],
        "total": str(sum((row["amount"] for row in rows), Decimal(0))),
        "sections": [{**row, "amount": str(row["amount"]), "rate": str(row["rate"])} for row in rows],
    }


@router.post("/tds/confirm")
def tds_confirm(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("tds.confirm"))]
) -> list[dict[str, Any]]:
    ids = payload.get("ids") or []
    if not isinstance(ids, list) or not ids:
        raise HTTPException(422, "say which rows to confirm")
    section = payload.get("section_code")
    reason = payload.get("reason")
    rows = _call(lambda: tds.confirm(db, [int(i) for i in ids], ctx.user_id, section_code=section, reason=reason))
    db.commit()
    return [
        {"id": r["id"], "status": r["status"], "section": r["section_code"], "amount": _money(r["amount"])}
        for r in rows
    ]


# ---- advances ---------------------------------------------------------------------------------


@router.post("/purchase-orders/{no}/advance")
def request_advance(
    no: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("advance.request"))],
) -> dict[str, Any]:
    raw_pct = payload.get("pct")
    try:
        pct = (
            input_rules.number(raw_pct, "Advance percentage", maximum=Decimal(100))
            if raw_pct not in (None, "")
            else None
        )
        if pct is not None and pct <= 0:
            raise ValueError("Advance percentage must be more than zero.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return _call(lambda: advances.request(
        db, no, ctx.user_id, pct=pct,
        reason=payload.get("reason"), tenant=ctx.slug,
    ))  # fmt: skip


@router.get("/advances")
def list_advances(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    _may_read(db, ctx)
    return [
        {
            **{
                k: (v.isoformat() if isinstance(v, date) else str(v) if isinstance(v, Decimal) else v)
                for k, v in r.items()
            }
        }
        for r in advances.listing(db)
    ]


@router.post("/advances/{request_id}/recover")
def recover(
    request_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("advance.request"))],
) -> dict[str, Any]:
    return _call(lambda: advances.recover(db, request_id, ctx.user_id, str(payload.get("reason") or "")))


@router.post("/advances/{request_id}/reject")
def reject_advance(
    request_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("advance.approve"))],
) -> dict[str, Any]:
    _call(lambda: advances.reject(db, request_id, ctx.user_id, str(payload.get("reason") or "")))
    return {"id": request_id, "status": "rejected"}


# ---- notes ------------------------------------------------------------------------------------


@router.post("/debit-notes")
def debit_note(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))]
) -> dict[str, Any]:
    supplier = payload.get("supplier")
    if not supplier:
        raise HTTPException(422, "say which supplier the debit note is for")
    taxable = Decimal(str(payload.get("taxable") or "0"))
    if taxable <= 0:
        raise HTTPException(422, "the debit note needs a taxable value")
    gst = Decimal(str(payload.get("gst_pct") or "0"))
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(422, "a reason is needed for a debit note")
    note = _call(lambda: notes.raise_debit_note(
        db=db, supplier=str(supplier), taxable=taxable, gst_pct=gst, reason=reason,
        source_ref=str(payload.get("source_ref") or ""), user_id=ctx.user_id,
        ref_invoice_no=payload.get("ref_invoice_no"),
    ))  # fmt: skip
    db.commit()
    return {"invoice": note, "status": "received"}


@router.post("/invoices/{no}/refund")
def refund(
    no: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.record"))],
) -> dict[str, Any]:
    line = payload.get("bank_line_id")
    amount = payload.get("amount")
    if line is None or amount is None:
        raise HTTPException(422, "give the bank line and the amount")
    return _call(lambda: notes.refund(db, no, int(line), Decimal(str(amount)), ctx.user_id))


@router.post("/invoices/{no}/ask-bank-details")
def ask_bank_details(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("supplier.verify_bank"))]
) -> dict[str, Any]:
    """Finance emails the supplier a link (works once) to give new bank details after the bank returned the payment."""
    return _call(lambda: bank_details_links.ask(db, no, ctx.user_id))
