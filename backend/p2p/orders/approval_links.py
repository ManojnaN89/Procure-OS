"""Approving a purchase order from its email: a signed link that works once (the order's side of
approvals/email_links.py, with the same rules).

The link names one person at one step of one round of one version of one order, is signed, and expires. Opening it
changes nothing; the decision is a separate button. It works once because the step stops waiting after the decision,
and a revised order (a new version) refuses the old link. The decision goes through the same service as the screen
(orders/workflow.py: same turn, role, makers never approving, supplier still active) and the audit row says it came by
an emailed link. Every decision from a link needs a one-time code emailed to the login the link names, whatever the
amount (D-07); above `approval_otp_above` it is the order approval code itself. Rejecting or sending back needs a reason.
"""

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.email_links import ACTIONS, EXPIRES_DAYS, VIA, LinkError
from p2p.approvals.workflow import ApprovalError, name_of, org_code_of
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count
from p2p.orders import workflow
from p2p.platform import otp, permissions, public_url
from p2p.platform.signing import SignatureError, Signer

__all__ = ["ACTIONS", "EXPIRES_DAYS", "Link", "LinkError", "app_url", "decide", "facts", "make", "read", "url"]
SIGNER = Signer("po-approval-link")


@dataclass(frozen=True)
class Link:
    tenant: str
    po_no: str
    version: int
    round_no: int
    step: int
    user_id: int
    expires: int

    @property
    def no(self) -> str:
        return self.po_no


def make(
    tenant: str, po_no: str, version: int, round_no: int, step: int, user_id: int, *, now: float | None = None
) -> str:
    expires = int((time.time() if now is None else now) + EXPIRES_DAYS * 86400)
    try:
        return SIGNER.sign([tenant, po_no, version, round_no, step, user_id, expires])
    except SignatureError as exc:
        raise LinkError(str(exc)) from None


def read(token: str, *, now: float | None = None) -> Link:
    """The link a token stands for. Raises LinkError for anything altered, malformed or expired."""
    try:
        tenant, no, version, round_no, step, user_id, expires = SIGNER.read(token)
    except SignatureError as exc:
        raise LinkError(str(exc)) from None
    except ValueError:
        raise LinkError("this link is not valid") from None
    if (time.time() if now is None else now) > int(expires):
        raise LinkError("this link has expired: open the order in ProcureOS")
    return Link(str(tenant), str(no), int(version), int(round_no), int(step), int(user_id), int(expires))


def _waiting(db: Session, link: Link) -> tuple[dict[str, Any], dict[str, Any]]:
    """The order and its step, if the step is still waiting for this person on the version the link was made for."""
    po = db.execute(text("select * from po where no = :n"), {"n": link.po_no}).mappings().first()
    step = (
        db.execute(
            text("select * from po_approval_step where po_no = :p and round = :r and step = :s"),
            {"p": link.po_no, "r": link.round_no, "s": link.step},
        )
        .mappings()
        .first()
    )
    me = org_code_of(db, link.user_id)
    if (
        po is None
        or step is None
        or po["status"] != "submitted"
        or po["approval_round"] != link.round_no
        or int(po["version"]) != link.version
        or step["status"] != "pending"
        or me is None
        or me not in (step["approver"], step["delegate"])
    ):
        raise LinkError("this order is no longer waiting for your decision (it may already be decided or changed)")
    return dict(po), dict(step)


def facts(db: Session, no: str, round_no: int, step_no: int, me: str | None) -> dict[str, Any]:
    """What the approver is shown, in the email and on the page: the order, its supplier, lines and total with GST, and
    why it came to this person. A plain template: no model writes any of it."""
    po = (
        db.execute(
            text(
                "select p.*, coalesce(s.trade_name, s.legal_name) as supplier_name, l.name as location, a.role, a.approver, "
                "(select count(*) from po_approval_step x where x.po_no = p.no and x.round = a.round "
                "and x.status <> 'cancelled') as steps from po p join po_approval_step a on a.po_no = p.no "
                "and a.round = :r and a.step = :s left join supplier s on s.code = p.supplier_code "
                "left join location l on l.code = p.ship_to_location where p.no = :n"
            ),
            {"n": no, "r": round_no, "s": step_no},
        )
        .mappings()
        .one()
    )
    lines = [
        {
            "item": str(r[0] or ""),
            "qty": format_qty(r[1]),
            "uom": r[2] or "",
            "price": format_inr(r[3]),
            "amount": format_inr(Decimal(r[4])),
            "need_by": "" if r[5] is None else f"{r[5]:%d %b %Y}",
        }
        for r in db.execute(
            text(
                "select coalesce(i.name, l.description, l.item_code), l.qty, l.uom, l.unit_price, l.taxable, l.need_by "
                "from po_line l left join item i on i.code = l.item_code where l.po_no = :n and l.status <> 'cancelled' "
                "order by l.line_no"
            ),
            {"n": no},
        )
    ]
    total = Decimal(po["total"]).quantize(Decimal("0.01"))
    supplier = str(po["supplier_name"] or po["supplier_code"])
    why = f"It came to you as {str(po['role']).replace('_', ' ')} (step {step_no} of {po['steps']})"
    if me and me != po["approver"]:
        why += f", standing in for {name_of(db, po['approver'])}"
    why += f". Orders of this value need it under rule {po['rule_code']} v{po['rule_version']}."
    if not po["touchless"] and po["touchless_note"]:
        why += f" Not issued automatically: {str(po['touchless_note']).rstrip('.')}."
    buyer = name_of(db, po["buyer"]) if po["buyer"] else "The system"
    where = po["location"] or po["ship_to_location"]
    summary = (
        f"{buyer} ordered {count(len(lines), 'line')} from {supplier} worth {format_inr(total)} with GST, "
        f"for delivery at {where}."
    )
    return {
        "no": po["no"],
        "company": str(db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or ""),
        "line_count": len(lines),
        "requester": buyer,
        "supplier": supplier,
        "version": int(po["version"]),
        "total": str(total),
        "total_inr": format_inr(total),
        "justification": "",
        "lines": lines,
        "why": why,
        "summary": summary,
        "otp": True,  # every decision from an email link needs a code (D-07)
        "app_url": app_url(po["no"]),
    }


def summary(db: Session, link: Link) -> dict[str, Any]:
    """What the page shows. Changes nothing."""
    _waiting(db, link)
    person = org_code_of(db, link.user_id)
    return {
        **facts(db, link.po_no, link.round_no, link.step, person),
        "approver": name_of(db, person) if person else "",
    }


def send_code(db: Session, link: Link) -> str:
    """Email the approver a one-time code for this step of this version. Returns the address it went to."""
    po, step = _waiting(db, link)
    try:
        return workflow.CODES.issue(
            db, workflow.code_ref(po, step), link.user_id, subject=f"Your code to decide purchase order {link.po_no}"
        )
    except otp.CodeError as exc:
        raise LinkError(str(exc)) from None


def decide(db: Session, link: Link, action: str, reason: str | None, code: str | None = None) -> str:
    """Approve, reject or send back for the person the link names, through the same service as the screen. The code
    is checked first (D-07) and used up only when the decision goes through."""
    po, step = _waiting(db, link)
    if action not in ACTIONS:
        raise LinkError("the decision must be approve, reject or send back")
    if not (code or "").strip():
        raise LinkError("this needs a one-time code: ask for one (a code works once)")
    try:
        if action == "approve" and workflow.needs_code(db, po):  # the order approval code: approve checks it
            return workflow.approve(
                db, link.tenant, link.po_no, link.user_id, reason, version=link.version, code=code, via=VIA
            )
        workflow.CODES.verify(db, workflow.code_ref(po, step), link.user_id, code)
        if action == "approve":
            return workflow.approve(db, link.tenant, link.po_no, link.user_id, reason, version=link.version, via=VIA)
        if action == "reject":
            return workflow.reject(db, link.po_no, link.user_id, reason, version=link.version, via=VIA)
        return workflow.send_back(db, link.tenant, link.po_no, link.user_id, reason, version=link.version, via=VIA)
    except (ApprovalError, permissions.PermissionDenied, otp.CodeError) as exc:
        db.rollback()
        raise LinkError(str(exc)) from None


def app_url(po_no: str) -> str:
    """The order in the app, where the approver signs in and decides there."""
    return f"{public_url.base()}/#/purchase-orders/{po_no}"


def url(tenant: str, po_no: str, version: int, round_no: int, step: int, user_id: int) -> str:
    return f"{public_url.base()}/approve-order/{make(tenant, po_no, version, round_no, step, user_id)}"
