"""The email that asks a person to decide a request: the summary, the lines, the estimated total, the budget, why it came
to them, and approve / reject / return buttons that are signed links working once (approvals/email_links.py).

A deterministic template: no AI step summarises requests, so no model writes or decides any of it. The same email goes out
when a step opens, as the one reminder, and when the step is escalated; only the opening line changes. The links are put in
the email only (the job that sends it), never in the app's notifications.
"""

from dataclasses import dataclass
from html import escape
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import email_links
from p2p.formulas.words import count
from p2p.platform import audit, email_layout, notifications, outbox

OPENING = {
    "new": "A request is waiting for your approval.",
    "reminder": "Reminder: this request is still waiting for your decision.",
    "escalated": "This request has waited too long for a decision, so it has come to you as well.",
}
SHOWN_LINES = 5
SUBJECT = {
    "new": "Approve request {no} ({total})",
    "reminder": "Reminder: request {no} ({total}) is waiting for you",
    "escalated": "Escalated to you: request {no} ({total})",
}


@dataclass(frozen=True)
class Mail:
    subject: str
    text: str
    html: str


def compose(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int, kind: str = "new") -> Mail:
    from p2p.approvals import workflow  # noqa: PLC0415 - workflow sends this email

    f = email_links.facts(db, no, round_no, step, workflow.org_code_of(db, user_id))
    try:
        base = email_links.url(tenant, no, round_no, step, user_id)
        links = {a: f"{base}?do={a}" for a in email_links.ACTIONS}
    except email_links.LinkError:  # no signing secret: decide in the app
        base, links = "", {}
    code_note = (
        "Deciding from this email needs a one-time code: the page emails it to you. "
        "Or open the request in the app and sign in."
        if f["otp"]
        else ""
    )
    shown = f["lines"][:SHOWN_LINES]
    more = f["line_count"] - len(shown)
    lines_text = "\n".join(
        f"  - {ln['item']}: {ln['qty']} {ln['uom']}" + (f" at {ln['price']} = {ln['amount']}" if ln["price"] else "")
        for ln in shown
    ) + (f"\n  ... and {count(more, 'more line')}: open the request to see them." if more > 0 else "")
    text_parts = [
        f"{f['company']}: {OPENING[kind]}" if f["company"] else OPENING[kind],
        "",
        f"Request {no}: {f['summary']}",
        *([f"Reason given: {f['justification']}"] if f["justification"] else []),
        "",
        f"Estimated total: {f['total_inr']} ({count(f['line_count'], 'line')})",
        f"Budget: {f['budget']}",
        f"Why you: {f['why']}",
        "",
        "Lines:",
        lines_text,
        "",
        *([code_note, ""] if code_note else []),
    ]
    if links:
        text_parts += [
            f"Review and decide: {base}",
            "",
            "Or decide straight away (each link asks for a reason where one is needed):",
            f"  Approve: {links['approve']}",
            f"  Reject: {links['reject']}",
            f"  Send back for changes: {links['return']}",
            "",
            f"Each link works once and expires in {email_links.EXPIRES_DAYS} days. Opening a link decides nothing.",
            f"Or open the request in the app: {f['app_url']}",
        ]
    else:
        text_parts.append(f"Open the request in the app to decide: {f['app_url']}")
    html = _html(f, kind, no, base if links else "", shown, more, code_note)
    subject = SUBJECT[kind].format(no=no, total=f["total_inr"])
    return Mail(subject, "\n".join(text_parts).strip(), html)


def _html(
    f: dict[str, Any], kind: str, no: str, review_url: str, shown: list[dict[str, str]], more: int, code_note: str
) -> str:
    """The email's page: the facts first (what, how much, why you), the first lines, and one button."""
    cell = f"padding:8px 8px;border-bottom:1px solid {email_layout.BORDER}"
    head = f"{cell};color:{email_layout.MUTED};font-size:14px;font-weight:600"
    rows = "".join(
        f"<tr><td style='{cell}'>{escape(ln['item'])}</td><td style='{cell}'>{escape(ln['qty'])} {escape(ln['uom'])}</td>"
        f"<td style='{cell};text-align:right'>{escape(ln['amount'])}</td></tr>"
        for ln in shown
    )
    rest = (
        f"<tr><td colspan='3' style='{cell};color:{email_layout.MUTED}'>and {escape(count(more, 'more line'))}: "
        "open the request to see them</td></tr>"
        if more > 0
        else ""
    )
    fact = "<tr><td style='padding:3px 16px 3px 0;color:{m};vertical-align:top;white-space:nowrap'>{k}</td><td style='padding:3px 0'>{v}</td></tr>"
    facts = "".join(
        fact.format(m=email_layout.MUTED, k=escape(k), v=v)
        for k, v in (
            (
                "Estimated total",
                f"<strong>{escape(f['total_inr'])}</strong> ({escape(count(f['line_count'], 'line'))})",
            ),
            ("Budget", escape(f["budget"])),
            ("Why you", escape(f["why"])),
        )
    )
    action = (
        f"<p style='margin:8px 0 8px'>{email_layout.button(review_url, 'Review and decide')}</p>"
        + email_layout.fallback_link(review_url)
        if review_url
        else f"<p>Open the request in the app to decide: <a href='{escape(f['app_url'])}'>{escape(f['app_url'])}</a></p>"
    )
    inner = (
        f"<p style='margin:0 0 12px'>{escape(OPENING[kind])}</p>"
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
        + action
        + f"<p class='em-muted' style='margin:0 0 12px;font-size:14px'>Or <a class='em-link' href='{escape(f['app_url'])}' "
        "style='color:#0B5F6A'>open the request in the app</a> and sign in.</p>"
    )
    return email_layout.wrap(
        f"Request {no}",
        inner,
        company=f["company"],
        preheader=f"{f['summary']}",
        footer=f"Each link works once and expires in {email_links.EXPIRES_DAYS} days. Opening a link decides nothing.",
    )


def send(db: Session, tenant: str, no: str, round_no: int, step: int, user_id: int, kind: str = "new") -> bool:
    """Queue the email to the person deciding the step and record that it went (not the links). False if they have no
    email address."""
    address = notifications.email_of(user_id)
    if not address:
        return False
    m = compose(db, tenant, no, round_no, step, user_id, kind)
    outbox.queue_email(
        db, to=address, subject=m.subject, body=m.text,
        record=f"Request {no} waits for a decision at step {step} (the links are only in the email).", html=m.html,
        user_id=user_id, linked_type="request", linked_ref=no,
    )  # fmt: skip
    audit.record(
        db, audit.SYSTEM, "request.approval_email", "request", no,
        after={"to": address, "round": round_no, "step": step, "kind": kind},
    )  # fmt: skip
    db.commit()
    return True
