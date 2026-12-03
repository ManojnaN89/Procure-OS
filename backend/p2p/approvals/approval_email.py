"""The email that asks a person to decide a request or a purchase order: the summary, the lines, the total, the budget
or the supplier, why it came to them, and approve / reject / send back links that are signed and work once
(approvals/email_links.py for requests, orders/approval_links.py for orders).

A deterministic template: no AI step summarises requests or orders, so no model writes or decides any of it. The same
email goes out when a step opens, as the one reminder, and when the step is escalated; only the opening line changes.
The links are put in the email only (the job that sends it), never in the app's notifications. Replies come back to a
plus address naming the step (approvals/email_reply.py reads them), so the approver may also answer in words.
"""

from dataclasses import dataclass
from decimal import Decimal
from html import escape
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import email_links
from p2p.formulas.words import count
from p2p.platform import audit, email_layout, emails, notifications, otp, outbox

OPENING = {
    "new": "A {noun} is waiting for your approval.",
    "reminder": "Reminder: this {noun} is still waiting for your decision.",
    "escalated": "This {noun} has waited too long for a decision, so it has come to you as well.",
}
SHOWN_LINES = 5
SUBJECT = {
    "new": "Approve {noun} {no} ({total})",
    "reminder": "Reminder: {noun} {no} ({total}) is waiting for you",
    "escalated": "Escalated to you: {noun} {no} ({total})",
}
REPLY_NOTE = "You can also reply Approve, Reject with a reason, or Send back with a reason."


@dataclass(frozen=True)
class Mail:
    subject: str
    text: str
    html: str


@dataclass(frozen=True)
class Doc:
    """What one approval email is about, in the words the template needs."""

    noun: str  # "request" or "purchase order"
    no: str
    facts: dict[str, Any]  # email_links.facts or approval_links.facts
    rows: tuple[tuple[str, str], ...]  # the fact list: label and value, the total first or second
    total_label: str
    review_url: str  # the signed page; empty with no signing secret (decide in the app)
    buttons: bool  # one button per decision in the HTML part (orders), else one "Review and decide" button
    reply: bool  # replying in words is accepted (at or below the code limit)

    @property
    def title(self) -> str:
        return f"{self.noun[:1].upper()}{self.noun[1:]} {self.no}"


def _links(review_url: str) -> dict[str, str]:
    return {a: f"{review_url}?do={a}" for a in email_links.ACTIONS} if review_url else {}


def render(doc: Doc, kind: str) -> Mail:
    """The email's subject, text and HTML for one step."""
    f, links = doc.facts, _links(doc.review_url)
    opening = OPENING[kind].format(noun=doc.noun)
    code_note = (
        "Deciding from this email needs a one-time code: the page emails it to you. "
        f"Or open the {doc.noun} in the app and sign in."
        if f["otp"]
        else ""
    )
    shown = f["lines"][:SHOWN_LINES]
    more = f["line_count"] - len(shown)
    lines_text = "\n".join(
        f"  - {ln['item']}: {ln['qty']} {ln['uom']}" + (f" at {ln['price']} = {ln['amount']}" if ln["price"] else "")
        for ln in shown
    ) + (f"\n  ... and {count(more, 'more line')}: open the {doc.noun} to see them." if more > 0 else "")
    text_parts = [
        f"{f['company']}: {opening}" if f["company"] else opening,
        "",
        f"{doc.title}: {f['summary']}",
        *([f"Reason given: {f['justification']}"] if f["justification"] else []),
        "",
        *(f"{label}: {value}" for label, value in doc.rows),
        "",
        "Lines:",
        lines_text,
        "",
        *([code_note, ""] if code_note else []),
    ]
    if links:
        text_parts += [
            f"Review and decide: {doc.review_url}",
            "",
            "Or decide straight away (each link asks for a reason where one is needed):",
            f"  Approve: {links['approve']}",
            f"  Reject: {links['reject']}",
            f"  Send back for changes: {links['return']}",
            "",
            f"Each link works once and expires in {email_links.EXPIRES_DAYS} days. Opening a link decides nothing.",
            f"Or open the {doc.noun} in the app: {f['app_url']}",
        ]
    else:
        text_parts.append(f"Open the {doc.noun} in the app to decide: {f['app_url']}")
    if doc.reply:
        text_parts += ["", REPLY_NOTE]
    subject = SUBJECT[kind].format(noun=doc.noun, no=doc.no, total=f["total_inr"])
    return Mail(subject, "\n".join(text_parts).strip(), _html(doc, opening, links, shown, more, code_note))


def _quiet_button(href: str, label: str) -> str:
    """A second-rank button beside the primary one: outlined, the same size."""
    return (
        f'<a class="em-btn2" href="{escape(href)}" style="display:inline-block;padding:12px 20px;margin:0 8px 8px 0;'
        f"border-radius:8px;border:1px solid {email_layout.BORDER};color:{email_layout.BRAND};text-decoration:none;"
        f'font-weight:600;font-size:16px;line-height:18px;font-family:{email_layout.FONT}">{escape(label)}</a>'
    )


def _actions(doc: Doc, links: dict[str, str]) -> str:
    f = doc.facts
    if not links:
        return (
            f"<p>Open the {escape(doc.noun)} in the app to decide: "
            f"<a href='{escape(f['app_url'])}'>{escape(f['app_url'])}</a></p>"
        )
    if doc.buttons:
        return (
            "<p style='margin:8px 0 8px'>"
            + email_layout.button(links["approve"], "Approve")
            + _quiet_button(links["return"], "Send back")
            + _quiet_button(links["reject"], "Reject")
            + _quiet_button(f["app_url"], "Open in ProcureOS")
            + "</p>"
            + email_layout.fallback_link(doc.review_url)
        )
    return (
        f"<p style='margin:8px 0 8px'>{email_layout.button(doc.review_url, 'Review and decide')}</p>"
        + email_layout.fallback_link(doc.review_url)
        + f"<p class='em-muted' style='margin:0 0 12px;font-size:14px'>Or <a class='em-link' "
        f"href='{escape(f['app_url'])}' style='color:#0B5F6A'>open the {escape(doc.noun)} in the app</a> and sign in.</p>"
    )


def _html(doc: Doc, opening: str, links: dict[str, str], shown: list[dict[str, str]], more: int, code_note: str) -> str:
    """The email's page: the facts first (what, how much, why you), the first lines, and the buttons."""
    f = doc.facts
    cell = f"padding:8px 8px;border-bottom:1px solid {email_layout.BORDER}"
    head = f"{cell};color:{email_layout.MUTED};font-size:14px;font-weight:600"
    rows = "".join(
        f"<tr><td style='{cell}'>{escape(ln['item'])}</td><td style='{cell}'>{escape(ln['qty'])} {escape(ln['uom'])}</td>"
        f"<td style='{cell};text-align:right'>{escape(ln['amount'])}</td></tr>"
        for ln in shown
    )
    rest = (
        f"<tr><td colspan='3' style='{cell};color:{email_layout.MUTED}'>and {escape(count(more, 'more line'))}: "
        f"open the {escape(doc.noun)} to see them</td></tr>"
        if more > 0
        else ""
    )
    fact = "<tr><td style='padding:3px 16px 3px 0;color:{m};vertical-align:top;white-space:nowrap'>{k}</td><td style='padding:3px 0'>{v}</td></tr>"
    total = f"<strong>{escape(f['total_inr'])}</strong> ({escape(count(f['line_count'], 'line'))})"
    facts = "".join(
        fact.format(m=email_layout.MUTED, k=escape(k), v=total if k == doc.total_label else escape(v))
        for k, v in doc.rows
    )
    footer = f"Each link works once and expires in {email_links.EXPIRES_DAYS} days. Opening a link decides nothing."
    inner = (
        f"<p style='margin:0 0 12px'>{escape(opening)}</p>"
        f"<p style='margin:0 0 12px'>{escape(f['summary'])}</p>"
        + (
            f"<p style='margin:0 0 12px'><b>Reason given:</b> {escape(f['justification'])}</p>"
            if f["justification"]
            else ""
        )
        + f"<table role='presentation' style='border-collapse:collapse;margin:0 0 16px'>{facts}</table>"
        + "<table role='presentation' style='border-collapse:collapse;width:100%;margin:0 0 16px;font-size:15px'>"
        f"<tr><th align='left' style='{head}'>Item</th><th align='left' style='{head}'>Quantity</th>"
        f"<th align='right' style='{head}'>Amount</th></tr>{rows}{rest}</table>"
        + (f"<p style='margin:0 0 12px'><b>{escape(code_note)}</b></p>" if code_note else "")
        + _actions(doc, links)
    )
    return email_layout.wrap(
        doc.title,
        inner,
        company=f["company"],
        preheader=f"{f['summary']}",
        footer=f"{footer} {REPLY_NOTE}" if doc.reply else footer,
    )


def _review_url(make: Any) -> str:
    try:
        return str(make())
    except email_links.LinkError:  # no signing secret: decide in the app
        return ""


def request_doc(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int) -> Doc:
    from p2p.approvals import workflow  # noqa: PLC0415 - workflow sends this email

    f = email_links.facts(db, no, round_no, step, workflow.org_code_of(db, user_id))
    return Doc(
        noun="request",
        no=no,
        facts=f,
        rows=(
            ("Estimated total", f"{f['total_inr']} ({count(f['line_count'], 'line')})"),
            ("Budget", f["budget"]),
            ("Why you", f["why"]),
        ),
        total_label="Estimated total",
        review_url=_review_url(lambda: email_links.url(tenant, no, round_no, step, user_id)),
        buttons=False,
        reply=not otp.needed(db, Decimal(f["total"])),
    )


def po_doc(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int) -> Doc:
    from p2p.approvals import workflow  # noqa: PLC0415 - workflow sends the request email
    from p2p.orders import approval_links  # noqa: PLC0415 - the order side reads the order workflow

    f = approval_links.facts(db, no, round_no, step, workflow.org_code_of(db, user_id))
    return Doc(
        noun="purchase order",
        no=no,
        facts=f,
        rows=(
            ("Supplier", f["supplier"]),
            ("Total with GST", f"{f['total_inr']} ({count(f['line_count'], 'line')})"),
            ("Why you", f["why"]),
        ),
        total_label="Total with GST",
        review_url=_review_url(lambda: approval_links.url(tenant, no, f["version"], round_no, step, user_id)),
        buttons=True,
        reply=not otp.needed(db, Decimal(f["total"])),
    )


def compose(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int, kind: str = "new") -> Mail:
    """The request approval email (kept for the callers and tests that compose one)."""
    return render(request_doc(db, tenant, no, round_no, step, user_id), kind)


def _queue(db: Session, doc: Doc, ref: str, user_id: int, kind: str, step: int, round_no: int) -> str | None:
    """Queue the email (sent by the email job), audit that it went, commit. The Message-ID, or None with no address."""
    address = notifications.email_of(user_id)
    if not address:
        return None
    m = render(doc, kind)
    entity = "request" if doc.noun == "request" else "po"
    message_id = outbox.queue_email(
        db, to=address, subject=m.subject, body=m.text,
        record=f"{doc.title} waits for a decision at step {step} (the links are only in the email).", html=m.html,
        user_id=user_id, linked_type="approval", linked_ref=ref,
        reply_to=emails.plus_address("approval", ref, tenant=outbox.tenant_of(db)),
    )  # fmt: skip
    audit.record(
        db, audit.SYSTEM, f"{entity}.approval_email", entity, doc.no,
        after={"to": address, "round": round_no, "step": step, "kind": kind},
    )  # fmt: skip
    db.commit()
    return message_id


def send(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int, kind: str = "new") -> bool:
    """Queue the request email to the person deciding the step and record that it went (not the links). False if they
    have no email address."""
    doc = request_doc(db, tenant, no, round_no, step, user_id)
    return _queue(db, doc, _ref("request", doc, round_no, step), user_id, kind, step, round_no) is not None


class ResendError(Exception):
    """Nothing to send: the document is not waiting for anybody, or the person has no login or email address."""


_WAITING = {
    "request": "select s.round, s.step, coalesce(s.delegate, s.approver) from approval_step s join request r "
    "on r.no = s.request_no and r.approval_round = s.round where r.no = :n and r.status = 'submitted' "
    "and s.status = 'pending' order by s.step limit 1",
    "po": "select s.round, s.step, coalesce(s.delegate, s.approver) from po_approval_step s join po p "
    "on p.no = s.po_no and p.approval_round = s.round where p.no = :n and p.status = 'submitted' "
    "and s.status = 'pending' order by s.step limit 1",
}


def resend(db: Session, tenant: str, no: str) -> str:
    """Send the approval email again, as a reminder, to the person a request or purchase order waits for now (a step
    that opened before order approval emails existed, or a lost mail), at once. Returns the address it went to."""
    for kind, sql in _WAITING.items():
        row = db.execute(text(sql), {"n": no}).first()
        if row is None:
            continue
        round_no, step, who = int(row[0]), int(row[1]), str(row[2])
        user_id = notifications.login_of(db, tenant, who)
        if user_id is None:
            raise ResendError(f"{no} waits for {who}, who has no login")
        doc = (request_doc if kind == "request" else po_doc)(db, tenant, no, round_no, step, user_id)
        message_id = _queue(db, doc, _ref(kind, doc, round_no, step), user_id, "reminder", step, round_no)
        if message_id is None:
            raise ResendError(f"{no} waits for {who}, whose login has no email address")
        outbox.send_now(tenant, [message_id], engine=db.get_bind().engine)
        return str(notifications.email_of(user_id))
    raise ResendError(f"{no} is not a request or purchase order waiting for an approver")


def _ref(kind: str, doc: Doc, round_no: int, step: int) -> str:
    from p2p.approvals import email_reply  # noqa: PLC0415 - the reply reader names the step the same way

    return email_reply.ref_of(kind, doc.no, round_no, step, doc.facts["version"] if kind == "po" else None)


def send_po(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int, kind: str = "new") -> bool:
    """Queue the purchase order email to the person deciding the step. False if they have no email address."""
    doc = po_doc(db, tenant, no, round_no, step, user_id)
    return _queue(db, doc, _ref("po", doc, round_no, step), user_id, kind, step, round_no) is not None
