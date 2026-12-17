"""Deciding an approval by replying to its email, for a request or a purchase order.

The approver answers the approval email with a word or two above the quoted text: "Approve", "Approved", "OK" or "Yes";
"Reject <reason>"; "Send back <reason>" or "Return <reason>". Code reads it, no model. The reply counts only when it
threads to an approval email we sent (its In-Reply-To, or the plus address naming the step), comes from the address of
the approver or their deputy, our own mail server confirmed that sender (`email_message.auth` verdict pass, see
formulas/sender_auth.py; a From address alone can be forged), the step still waits for them on the version they were sent, and the amount is at or below
`approval_otp_above` (above it a code is needed, so only the buttons decide). The decision goes through the same service
as the screen, so turn, role and segregation of duties are checked there too. Anything else changes nothing and the
sender gets a short answer, except mail from an address that is not the approver's or whose sender check failed, which
is only recorded. Every
outcome writes an audit row `approval.email_reply`.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from email.utils import parseaddr
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import ApprovalError, org_code_of
from p2p.formulas import sender_auth
from p2p.platform import audit, emails, mail, otp, permissions, routing, users, worker
from p2p.platform.sod import Actor

VIA = "email reply"
JOB = "approval_reply"
ACTOR = Actor("service", "approval-reply")
APPROVE = {"approve", "approved", "ok", "okay", "yes"}
REJECT = {"reject", "rejected"}
RETURN = {"return", "returned"}
MIXED = {"not", "no", "don", "dont", "back", "hold", "wait"}  # words that make an approval word doubtful
AUTOMATIC = re.compile(r"^(automatic reply|auto(matic)?[- ]?(reply|response)|out of (the )?office)", re.IGNORECASE)
UNCLEAR = (
    "I could not read a decision. Reply with Approve, Reject <reason> or Send back <reason>, or use the buttons in the "
    "approval email."
)
NEEDS_CODE = "Please use the Approve button: this amount needs a one-time code. Nothing was changed."
NOT_VERIFIED = (
    "We could not confirm this reply came from your address, so it was not used. Use the buttons in the approval email "
    "or open the {noun} in ProcureOS. Nothing was changed."
)
# where the quoted message starts in a reply: "> ...", "On <date> <someone> wrote:", an Outlook header block
_QUOTE = re.compile(r"^(>|On .+wrote:?$|-{2,}\s*Original Message|_{5,}|From:\s|Sent from my )", re.IGNORECASE)


@dataclass(frozen=True)
class Ref:
    """The step an approval email was sent for, as its reply address and thread name it."""

    kind: str  # "request" or "po"
    no: str
    round_no: int
    step: int
    version: int | None  # orders: the version the approver was sent


def ref_of(kind: str, no: str, round_no: int, step: int, version: int | None = None) -> str:
    """The name of one step in the reply address: request.PR-CKN-2627-00001.1.1 or po.PO-1.1.1.2 (the version last)."""
    return ".".join(str(p) for p in (kind, no, round_no, step, version) if p is not None)


def parse_ref(ref: str | None) -> Ref | None:
    parts = (ref or "").split(".")
    try:
        if parts[0] == "request" and len(parts) == 4:
            return Ref("request", parts[1], int(parts[2]), int(parts[3]), None)
        if parts[0] == "po" and len(parts) == 5:
            return Ref("po", parts[1], int(parts[2]), int(parts[3]), int(parts[4]))
    except ValueError:
        return None
    return None


@dataclass(frozen=True)
class Decision:
    action: str | None  # "approve", "reject", "return", or None when no decision can be read
    reason: str


def read_decision(body: str) -> Decision:
    """The decision in the first words above the quoted text. Reject and send back take the rest of that line (or,
    when it is empty, the lines right under it up to a blank line) as the reason."""
    top: list[str] = []
    for line in (body or "").splitlines():
        if _QUOTE.match(line.strip()):
            break
        top.append(line.strip())
    while top and not top[0]:
        top.pop(0)
    if not top:
        return Decision(None, "")
    first = top[0]
    words = re.findall(r"[a-z]+", first.lower())
    if not words:
        return Decision(None, "")
    if words[0] in APPROVE:
        if set(words[1:]) & (REJECT | RETURN | MIXED):  # "Yes, but send it back": not a plain approval
            return Decision(None, "")
        return Decision("approve", _after(first, 1))
    if words[0] in REJECT:
        action, used = "reject", 1
    elif words[0] in RETURN:
        action, used = "return", 1
    elif words[:2] in (["send", "back"], ["sent", "back"]):
        action, used = "return", 2
    else:
        return Decision(None, "")
    reason = _after(first, used)
    if not reason:
        rest = []
        for line in top[1:]:
            if not line:
                break
            rest.append(line)
        reason = " ".join(rest).strip()
    return Decision(action, reason[:500])


def _after(line: str, words: int) -> str:
    """The line after its first `words` words, without the punctuation that joins them (", " or ": ")."""
    rest = re.sub(r"^\W*" + r"[A-Za-z]+\W*" * words, "", line, count=1)
    return rest.strip(" \t:,-.;")


# ---- the step, as each kind of document keeps it ---------------------------------------------------------------


def _step(db: Session, ref: Ref) -> dict[str, Any] | None:
    """The step the email was sent for and whether it still waits: approver, deputy, amount and the noun."""
    if ref.kind == "request":
        row = db.execute(
            text(
                "select s.status as step_status, s.approver, s.delegate, r.status, r.approval_round, r.total_value as amount "
                "from approval_step s join request r on r.no = s.request_no where s.request_no = :n and s.round = :r "
                "and s.step = :s"
            ),
            {"n": ref.no, "r": ref.round_no, "s": ref.step},
        ).mappings().first()  # fmt: skip
        waiting = row is not None and row["status"] == "submitted"
    else:
        row = db.execute(
            text(
                "select s.status as step_status, s.approver, s.delegate, p.status, p.approval_round, p.version, "
                "p.total as amount from po_approval_step s join po p on p.no = s.po_no where s.po_no = :n "
                "and s.round = :r and s.step = :s"
            ),
            {"n": ref.no, "r": ref.round_no, "s": ref.step},
        ).mappings().first()  # fmt: skip
        waiting = row is not None and row["status"] == "submitted" and int(row["version"]) == ref.version
    if row is None:
        return None
    waiting = waiting and row["approval_round"] == ref.round_no and row["step_status"] == "pending"
    return {**dict(row), "waiting": waiting}


def _addresses(db: Session, codes: list[str | None]) -> set[str]:
    rows = db.execute(
        text("select lower(trim(email)) from org_user where code = any(:c) and email is not null"),
        {"c": [c for c in codes if c]},
    ).scalars()
    return {str(r) for r in rows}


def _decide(db: Session, tenant: str, ref: Ref, user_id: int, decision: Decision) -> str:
    """The decision through the same service as the screen. Returns the document's status afterwards."""
    reason = decision.reason or None
    if ref.kind == "request":
        from p2p.approvals import workflow  # noqa: PLC0415 - workflow imports this package's neighbours

        if decision.action == "approve":
            note = f"Approved by email reply: {reason}" if reason else "Approved by email reply"
            return workflow.approve(db, tenant, ref.no, user_id, note, via=VIA)
        why = f"{reason} (by email reply)"
        if decision.action == "reject":
            return workflow.reject(db, ref.no, user_id, why, tenant=tenant, via=VIA)
        return workflow.return_for_changes(db, ref.no, user_id, why, tenant=tenant, via=VIA)
    from p2p.orders import workflow as orders  # noqa: PLC0415 - the order workflow imports approvals

    if decision.action == "approve":
        note = f"Approved by email reply: {reason}" if reason else "Approved by email reply"
        return orders.approve(db, tenant, ref.no, user_id, note, version=ref.version, via=VIA)
    why = f"{reason} (by email reply)"
    if decision.action == "reject":
        return orders.reject(db, ref.no, user_id, why, version=ref.version, via=VIA)
    return orders.send_back(db, tenant, ref.no, user_id, why, version=ref.version, via=VIA)


DONE = {
    "approved": "Approved. Thank you: it goes on from here.",
    "submitted": "Approved. It goes on to the next approver.",
    "rejected": "Rejected. The requester has been told.",
    "cancelled": "Rejected. The order is cancelled and its lines can be ordered again.",
    "returned": "Sent back for changes. The requester has been told.",
    "draft": "Sent back for changes. The buyer has been told.",
}


def handle(db: Session, tenant: str, email_id: int) -> str:
    """Read one reply to an approval email and act on it. Returns the outcome (for the audit row and the tests)."""
    row = db.execute(
        text(
            "select message_id, from_addr, subject, body_text, linked_type, linked_id, auth from email_message where id = :i"
        ),
        {"i": email_id},
    ).mappings().first()  # fmt: skip
    if row is None or row["linked_type"] != "approval":
        return "not_an_approval_reply"
    sender = parseaddr(str(row["from_addr"] or ""))[1].strip().lower()
    ref = parse_ref(row["linked_id"])
    step = _step(db, ref) if ref else None
    noun = "purchase order" if ref and ref.kind == "po" else "request"
    automatic = bool(AUTOMATIC.match(str(row["subject"] or "")))  # an out-of-office answer is never answered

    def outcome(name: str, answer: str | None = None, **extra: Any) -> str:
        audit.record(
            db, ACTOR, "approval.email_reply", ref.kind if ref else "email", ref.no if ref else str(row["message_id"]),
            after={"outcome": name, "from": sender, "email": row["message_id"], **extra},
        )  # fmt: skip
        if answer and sender and sender != parseaddr(mail.sender_address())[1].lower() and not automatic:
            subject = str(row["subject"] or f"{noun} {ref.no if ref else ''}").strip()
            emails.send_linked_email(
                db, sender, subject if subject.lower().startswith("re:") else f"Re: {subject}", answer,
                linked_type="approval", linked_ref=str(row["linked_id"]),
            )  # fmt: skip
        emails.commit_and_send(db)
        return name

    if ref is None or step is None:
        return outcome("unknown_step")
    if sender not in _addresses(db, [step["approver"], step["delegate"]]):
        return outcome("not_the_approver")  # recorded only: no answer to an address that is not the approver's
    verdict = str((row["auth"] or {}).get("verdict") or sender_auth.NONE)
    if verdict == sender_auth.FAIL:  # a forged sender is recorded only, never answered
        return outcome("sender_not_verified", verdict=verdict)
    if verdict != sender_auth.PASS:
        return outcome("sender_not_verified", NOT_VERIFIED.format(noun=noun), verdict=verdict)
    if not step["waiting"]:
        return outcome(
            "already_decided", f"{noun.capitalize()} {ref.no} is no longer waiting for your decision (it may already "
            "be decided or changed). Nothing was changed by your reply.",
        )  # fmt: skip
    decision = read_decision(str(row["body_text"] or ""))
    if decision.action is None:
        return outcome("unclear", UNCLEAR)
    if decision.action != "approve" and not decision.reason:
        word = "Reject" if decision.action == "reject" else "Send back"
        return outcome(
            "needs_reason", f"Please give a reason: reply with {word} and the reason, for example \"{word}: the price "
            "is too high\". Nothing was changed.", action=decision.action,
        )  # fmt: skip
    if otp.needed(db, Decimal(step["amount"])):
        return outcome("needs_code", NEEDS_CODE, action=decision.action)
    user_id = users.user_id_by_email(tenant, sender, active_only=True)  # a deactivated login decides nothing
    if user_id is None or org_code_of(db, user_id) not in (step["approver"], step["delegate"]):
        return outcome("no_login", f"Your reply could not be recorded: open the {noun} in ProcureOS to decide.")
    try:
        status = _decide(db, tenant, ref, user_id, decision)
    except (ApprovalError, permissions.PermissionDenied) as exc:
        db.rollback()
        return outcome("refused", f"Your decision was not recorded: {exc}. Nothing was changed.", error=str(exc))
    return outcome(
        "decided", f"{DONE.get(status, f'Recorded: {status}.')} ({noun.capitalize()} {ref.no}.)",
        action=decision.action, status=status, user_id=user_id,
    )  # fmt: skip


@worker.register(JOB)
def _job(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        handle(db, ctx.tenant, int(ctx.payload["email_id"]))
