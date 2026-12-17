"""A held invoice whose price cannot be accepted on the invoice (owner decision 3 Dec, invoices/release.py bands).

* Amend PO: the buyer asks for the invoiced price. The amendment band approves it automatically or names a person
  who can approve it. The new version carries the approval and the invoice is matched again.
* Ask the supplier: a message to the supplier for a corrected invoice or a credit note; the invoice stays held, and its
  block says why.
Every step writes an audit row with its reason in words.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr, round_money
from p2p.invoices import release
from p2p.invoices import service as invoices
from p2p.orders import changes, confirmation
from p2p.orders import workflow as po_workflow
from p2p.platform import audit, notifications, permissions, proposals
from p2p.platform.sod import Actor, user

ACTION = "po.invoice_price"
D = Decimal


def _held_price(db: Session, no: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    inv = db.execute(text("select * from invoice where no = :n"), {"n": no}).mappings().first()
    if inv is None:
        raise invoices.InvoiceError(f"{no} does not exist")
    lines = release._price_lines(db, no)  # noqa: SLF001 - the blocked price lines, as the release reads them
    if inv["status"] != "blocked" or not lines:
        raise invoices.InvoiceError(f"{no} is not held for its price")
    return dict(inv), lines


def _new_prices(lines: list[dict[str, Any]]) -> dict[str, dict[int, D]]:
    prices: dict[str, dict[int, D]] = {}
    for r in lines:
        prices.setdefault(str(r["po_no"]), {})[int(r["po_line_no"])] = D(r["unit_price"]) - D(r["discount"])
    return prices


def propose_amendment(db: Session, tenant: str | None, no: str, user_id: int, reason: str) -> int:
    """Submit an amendment for a caller that expects a proposal ID."""
    result = request_amendment(db, tenant, no, user_id, reason, require_person=True)
    assert isinstance(result, int)
    return result


def request_amendment(
    db: Session, tenant: str | None, no: str, user_id: int, reason: str, *, require_person: bool = False
) -> int | dict[str, Any]:
    """Return a proposal ID for a human decision, or the result of an automatic amendment."""
    if not permissions.can_anywhere(db, user_id, "po.create"):
        raise invoices.InvoiceError("this role may not amend an order: a buyer does")
    why = (reason or "").strip()
    if not why:
        raise invoices.InvoiceInputError("give a reason for the amendment")
    _, lines = _held_price(db, no)
    prices = _new_prices(lines)
    if len(prices) != 1:
        raise invoices.InvoiceError(f"{no} is billed against more than one order: amend each order on its own")
    po_no, by_line = next(iter(prices.items()))
    po = dict(db.execute(text("select * from po where no = :n for update"), {"n": po_no}).mappings().one())
    _, lines = _held_price(db, no)
    if _new_prices(lines) != prices:
        raise invoices.InvoiceError(f"{no} changed while the amendment was being requested. Open it again.")
    if db.execute(
        text("select 1 from proposal where action = :a and status = 'pending' and payload->>'invoice' = :n"),
        {"a": ACTION, "n": no},
    ).first():
        raise invoices.InvoiceError(f"an amendment of {po_no} for {no} is already waiting for approval")
    ordered = {
        int(r[0]): (D(r[1]), D(r[2]))
        for r in db.execute(
            text("select line_no, taxable, qty from po_line where po_no = :n and line_no = any(:l)"),
            {"n": po_no, "l": list(by_line)},
        )
    }
    if by_line.keys() != ordered.keys():
        raise invoices.InvoiceError(f"{po_no} changed. Open the invoice again before asking for an amendment.")
    rise = sum((round_money(by_line[n] * qty) - taxable for n, (taxable, qty) in ordered.items()), D(0))
    on = business_today()
    document = confirmation.amendment_document(db, on)
    base = D(po["taxable"])
    try:
        rule = approval_rules.amendment_rule(db, document, rise, base, on, require_person=require_person)
    except approval_rules.ApprovalRuleError as exc:
        raise invoices.InvoiceError(str(exc)) from None
    if document == "po_amendment" and rule.is_automatic:
        decision = approval_rules.automatic_amendment_reason(rule, rise, base)
        result = _apply(
            db, po_no, no, by_line, Actor("service", "po-amendment"), rule.code, rule.version, f"{decision} {why}"
        )
        audit.record(
            db, user(user_id), "po.amendment_automatic", "invoice", no,
            after={"po": po_no, "rise": str(rise), "version": result["version"]},
            reason=decision, rule_version=f"{rule.code} v{rule.version}",
        )  # fmt: skip
        db.commit()
        return {**result, "invoice_status": result["status"], "status": "applied", "decision": decision}
    me = org_code_of(db, user_id)
    exclude = po_workflow.makers(db, po) | ({me} if me else set())
    try:
        steps = approval_rules.resolve_chain(
            db, rule.roles, requester=None, department=None, on_date=on, exclude=frozenset(exclude)
        )
    except approval_rules.ApprovalRuleError:
        steps = []
    if not steps:
        raise invoices.InvoiceError(
            f"the order amendment rule {rule.code} names nobody who may approve this amendment; the rule has to name "
            "someone else"
        )
    step = steps[0]
    decision = (
        f"Amend {po_no} to the price invoiced on {no}: {format_inr(rise)} more on the order before tax; "
        f"{name_of(db, step.approver)} approves it as an order amendment (rule {rule.code} v{rule.version}), then the "
        "invoice is matched again."
    )
    pid = proposals.propose(
        db,
        user(user_id),
        action=ACTION,
        summary=f"{decision} Reason: {why}",
        payload={
            "tenant": tenant, "invoice": no, "po": po_no, "version": int(po["version"]),
            "prices": {str(n): str(p) for n, p in by_line.items()},
            "approver": step.approver, "delegate": step.delegate, "rule": rule.code, "rule_version": rule.version,
            "rise": str(rise), "reason": why, "decision": decision,
        },
        required_permission="po.approve",
        value=rise,
        commit=False,
    )  # fmt: skip
    audit.record(
        db, user(user_id), "po.amendment_proposed", "invoice", no,
        after={"proposal": pid, "po": po_no, "rise": str(rise), "approver": step.approver},
        reason=decision, rule_version=f"{rule.code} v{rule.version}",
    )  # fmt: skip
    db.commit()
    if tenant:
        who = notifications.login_of(db, tenant, step.delegate or step.approver)
        if who:
            notifications.notify(
                db, tenant, who, "po_amendment", f"Approve an amendment of {po_no}: {format_inr(rise)}", decision,
                link="#/decisions",
            )  # fmt: skip
    return pid


@proposals.guard(ACTION)
def _guard(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """Only the named approver (or deputy), never one of the order's makers or the buyer who asked."""
    if actor.kind != "user":
        raise permissions.PermissionDenied("only a person approves an order amendment")
    me = org_code_of(db, int(actor.id))
    if me not in {str(payload.get("approver") or ""), str(payload.get("delegate") or "")}:
        raise permissions.PermissionDenied(
            f"this amendment is for {name_of(db, str(payload.get('approver')))} to approve"
        )
    po = dict(db.execute(text("select * from po where no = :n"), {"n": payload["po"]}).mappings().one())
    po_workflow.refuse_maker(db, po, me)


@proposals.executor(ACTION)
def _amend(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """Make the amended version (the approval carries), then match the invoice again. The caller commits."""
    _guard(db, payload, actor)
    po_no, no = str(payload["po"]), str(payload["invoice"])
    current = db.execute(text("select version from po where no = :n for update"), {"n": po_no}).scalar_one()
    if int(current) != int(payload["version"]):
        raise proposals.StaleError(f"{po_no} changed after the amendment was asked for: ask again")
    prices = {int(n): D(p) for n, p in payload["prices"].items()}
    _, lines = _held_price(db, no)
    if _new_prices(lines) != {po_no: prices}:
        raise proposals.StaleError(f"{no} changed after the amendment was asked for. Open the invoice again.")
    return _apply(
        db, po_no, no, prices, actor, payload.get("rule"), payload.get("rule_version"),
        f"Amended to the price invoiced on {no}. {payload.get('reason')}",
    )  # fmt: skip


def _apply(
    db: Session,
    po_no: str,
    no: str,
    prices: dict[int, D],
    actor: Actor,
    rule_code: str | None,
    rule_version: int | None,
    reason: str,
) -> dict[str, Any]:
    try:
        made = changes.apply_price(
            db, po_no, prices, approved_by=actor, rule_code=rule_code,
            rule_version=rule_version, band=None, reason=reason,
        )  # fmt: skip
    except changes.ChangeError as exc:
        raise invoices.InvoiceError(str(exc)) from None
    matched = invoices.match_invoice(
        db, no, Actor("service", "po-amendment"), commit=False,
        reason=f"Matched again after {po_no} was amended to version {made['version']} at the invoiced price.",
    )  # fmt: skip
    return {"po": po_no, "version": made["version"], "invoice": no, "status": matched.status}


def ask_supplier(db: Session, tenant: str | None, no: str, user_id: int, note: str) -> dict[str, Any]:
    """Ask the supplier for a corrected invoice or a credit note; the invoice stays held with that reason."""
    if not permissions.can_anywhere(db, user_id, "po.create") and not permissions.can_anywhere(
        db, user_id, "invoice.book"
    ):
        raise invoices.InvoiceError("this role may not ask the supplier: a buyer or accounts payable does")
    inv, lines = _held_price(db, no)
    band = release.variance_band(db, no)
    po = dict(db.execute(text("select * from po where no = :n"), {"n": lines[0]["po_no"]}).mappings().one())
    detail = "; ".join(
        f"{r['description']}: invoiced {format_inr(D(r['unit_price']) - D(r['discount']))} against "
        f"{format_inr(r['order_price'])} on {r['po_no']}"
        for r in lines
    )
    body = (
        f"Your invoice {inv['supplier_invoice_no'] or no} is held: its price is above the order ({detail}). "
        "Please send a corrected invoice at the order price, or a credit note for the difference"
        + (f" ({format_inr(band.variance)})" if band else "")
        + "."
        + (f"\n\n{note.strip()}" if note and note.strip() else "")
    )
    contact = changes.supplier_contact(db, po["supplier_code"])
    if contact is None:
        raise invoices.InvoiceError("the supplier has no email address on file")
    changes.queue_supplier(
        db, po, contact, f"Invoice {inv['supplier_invoice_no'] or no}: corrected invoice or credit note", body
    )
    asked_on: date = business_today()
    why = f"Waiting for a corrected invoice or credit note from the supplier (asked on {asked_on:%d %b %Y})"
    db.execute(text("update invoice set block_reason = :w where no = :n"), {"w": why, "n": no})
    audit.record(
        db, user(user_id), "invoice.supplier_asked", "invoice", no,
        after={"to": contact[0], "variance": str(band.variance) if band else None}, reason=why,
    )  # fmt: skip
    db.commit()
    del tenant
    return {"invoice": no, "status": "blocked", "block_reason": why}
