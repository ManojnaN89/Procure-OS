"""The page behind the links in an approval email: look at the request, then approve, reject or send it back.

No sign-in: the signed link is the key (approvals/email_links.py). Opening the page changes nothing; the decision is a
separate button. The email's buttons open the same page for one decision (`?do=approve|reject|return`); rejecting or
sending back asks for a reason there. Every decision asks for a one-time code, emailed on request to the login the link
names, or the approver opens the request in the app and signs in (D-07). A page
that is not for this person any more, or a link that was altered or has expired, says so and does nothing. Wrong links are
counted per address, so guessing is stopped.
"""

from html import escape
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from p2p.approvals import email_links
from p2p.formulas.words import count
from p2p.platform import routing
from p2p.platform.link_pages import Refused as _Refused
from p2p.platform.link_pages import bad_link, guard, open_company, page, refuse

router = APIRouter(tags=["approval links"])
_page, _refuse = page, refuse
_BUTTONS = {
    "approve": "<button class=ok form=approvalDecision name=action value=approve>Approve</button>",
    "reject": "<button class=no form=approvalDecision name=action value=reject>Reject</button>",
    "return": "<button class=back form=approvalDecision name=action value=return>Send back for changes</button>",
}


def _guard(request: Request) -> str:
    return guard(request, "approve-link")


def _link(token: str, key: str) -> email_links.Link:
    try:
        link = email_links.read(token)
    except email_links.LinkError as exc:
        raise bad_link(key, str(exc)) from None
    open_company(link.tenant)
    return link


def _facts(token: str, request: Request) -> tuple[email_links.Link, dict[str, Any]]:
    link = _link(token, _guard(request))
    with Session(routing.engine_for(link.tenant)) as db:
        try:
            return link, email_links.summary(db, link)
        except email_links.LinkError as exc:
            raise _Refused(409, str(exc)) from None


def _form(token: str, data: dict[str, Any], do: str | None, note: str = "") -> HTMLResponse:
    lines = data["lines"]
    rows = "".join(
        f"<tr><td>{escape(r['item'])}</td><td>{escape(r['qty'])} {escape(r['uom'])}</td>"
        f"<td>{escape(r['need_by'])}</td><td>{escape(r['amount'])}</td></tr>"
        for r in lines
    )
    actions = [action for action in ("approve", "return", "reject") if do not in email_links.ACTIONS or action == do]
    needs_reason = "approve" not in actions
    app = f"<a href='{escape(data['app_url'])}'>Open the request in the app</a>"
    code_action = f"/approve/{escape(token)}/code" + (f"?do={do}" if do in email_links.ACTIONS else "")
    code = (
        "<section class=approval-card><label for=code>One-time code from your email</label>"
        "<p class=approval-muted id=codeHelp>Use the one-time code within 10 minutes to record your decision.</p>"
        "<input id=code name=code type=text inputmode=numeric autocomplete=one-time-code maxlength=6 "
        "pattern='[0-9]{6}' aria-describedby=codeHelp required>"
        + (f"<p class=approval-notice role=status>{escape(note)}</p>" if note else "")
        + f"<button class=plain form=approvalCode formaction='{code_action}' formmethod=post formnovalidate>"
        "Email me a code</button></section>"
        if data["otp"]
        else ""
    )
    prompt = "The requester will see your reason." if needs_reason else "Required to reject or send back."
    title = f"Request {data['no']}"
    item = f"{lines[0]['item']} · {lines[0]['qty']} {lines[0]['uom']}" if len(lines) == 1 and lines[0]["item"] else ""
    need_by = lines[0]["need_by"] if lines and all(line["need_by"] == lines[0]["need_by"] for line in lines) else ""
    items_label = escape(count(data["line_count"], "item"))
    body = (
        f"<section class=approval-card><p class=approval-muted>{escape(title)}</p>"
        f"<h1>{escape(item or 'Purchase request')}</h1>"
        f"<p class=approval-total>{escape(data['total_inr'])}<span class=approval-muted>Estimated total</span></p>"
        f"<dl class=approval-facts><div><dt>Requested by</dt><dd>{escape(data['requester'])}</dd></div>"
        + (f"<div><dt>Need by</dt><dd>{escape(need_by)}</dd></div>" if need_by else "")
        + "</dl>"
        + (f"<p>{escape(data['justification'])}</p>" if data["justification"] else "")
        + f"<details{' open' if len(lines) > 1 else ''}><summary>{items_label}</summary>"
        f"<div class=approval-table tabindex=0 role=region aria-label='Request items'><table><thead><tr>"
        f"<th scope=col>Item</th><th scope=col>Quantity</th><th scope=col>Need by</th><th scope=col>Amount</th>"
        f"</tr></thead><tbody>{rows}</tbody></table></div></details></section>"
        f"<section class=approval-card><h2>Budget and routing</h2><p>{escape(data['budget'])}</p>"
        f"<details><summary>Approval details</summary><p>{escape(data['summary'])}</p><p>{escape(data['why'])}</p></details></section>"
        f"<form id=approvalCode method=post action='{code_action}'></form>"
        f"<form id=approvalDecision method=post action='/approve/{escape(token)}'>{code}"
        f"<section class=approval-card><label for=reason>Reason</label><p id=reasonHelp class=approval-muted>{escape(prompt)}</p>"
        f"<textarea id=reason name=reason rows=2 maxlength=500 aria-describedby=reasonHelp{' required' if needs_reason else ''}>"
        "</textarea></section></form>"
        f"<p class=approval-app>{app}</p>"
    )
    footer = "<footer class=approval-actions>" + "".join(_BUTTONS[a] for a in actions) + "</footer>"
    return _page(title, body, company=data["company"], approval=True, actions=footer, approver=data["approver"])


@router.get("/approve/{token}", response_class=HTMLResponse)
def show(token: str, request: Request, do: str | None = None) -> HTMLResponse:
    try:
        _, data = _facts(token, request)
    except _Refused as error:
        return _refuse(error, approval=True)
    return _form(token, data, do)


@router.post("/approve/{token}/code", response_class=HTMLResponse)
def send_code(token: str, request: Request, do: str | None = None) -> HTMLResponse:
    """Email the approver a one-time code, then show the approval form again to type it in."""
    try:
        link, data = _facts(token, request)
        with Session(routing.engine_for(link.tenant)) as db:
            try:
                address = email_links.send_code(db, link)
            except email_links.LinkError as exc:
                return _form(token, data, do, str(exc))
    except _Refused as error:
        return _refuse(error, approval=True)
    return _form(token, data, do, f"A code was sent to {address}. It works once and expires in 10 minutes.")


@router.post("/approve/{token}", response_class=HTMLResponse)
def decide(
    token: str,
    request: Request,
    action: Annotated[str, Form()],
    reason: Annotated[str, Form()] = "",
    code: Annotated[str, Form()] = "",
) -> HTMLResponse:
    try:
        key = _guard(request)
        link = _link(token, key)
        with Session(routing.engine_for(link.tenant)) as db:
            try:
                status = email_links.decide(db, link, action, reason.strip()[:500] or None, code.strip()[:12] or None)
            except email_links.LinkError as exc:
                raise _Refused(409, str(exc)) from None
    except _Refused as error:
        return _refuse(error, approval=True)
    done = {
        "approved": "Approved. The buyer takes it from here.",
        "submitted": "Approved. It goes on to the next approver.",
        "rejected": "Rejected. The requester has been told.",
        "returned": "Sent back for changes. The requester has been told.",
    }.get(status, f"Recorded: {status}.")
    return _page(
        f"Request {link.request_no}",
        f"<p class=approval-done>{escape(done)}</p><p>You can close this page.</p>",
        approval=True,
    )
