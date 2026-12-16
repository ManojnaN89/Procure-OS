"""The pages behind signed links that need no login (an approver's decision, a supplier's answer to an order).

One look for all of them: the app's tokens (ui/css/tokens.css, light) inlined, one card on a quiet canvas with the
company and the full amount in it, a brand bar, 44 px buttons that go full width on a phone, and tables that scroll
rather than squeeze at 360 px. Headers keep the page out of caches, search engines and referrers, and a count of wrong
links per address stops guessing.

Body HTML a page may use (styled here; nothing else is needed): `h1`, `h2`, `p`, `a`, `ul`/`li`, `table` (its last
column right-aligned), `table.facts` (a label-and-value fact list, the amount in `<b>`), `label`, `input`, `textarea`,
`select`, buttons `.ok` (the one yes), `.no` (the stop), `.back` (a quiet step), `.plain` (an in-place helper such as
emailing a code), and the paragraphs `.note` (what to do next), `.done` (it worked) and `.muted` (the fine print).
"""

from html import escape

from fastapi import Request
from fastapi.responses import HTMLResponse

from p2p.platform import ratelimit

WINDOW = 600.0
MAX_BAD = 30

STYLE = (
    # The app's tokens (ui/css/tokens.css, light — a link page has no theme switch), inlined: one teal for the
    # commitment the page is about, warm paper behind one white card, hairline borders, no other colours.
    ":root{--brand:#0B5F6A;--brand-hover:#094F58;--brand-soft:#E2EFF0;--ring:rgba(11,95,106,.28);"
    "--text:#1B1D1F;--text-2:#474C52;--muted:#62686F;--border:#E2E2DC;--border-strong:#CFCFC7;"
    "--canvas:#F6F6F3;--surface:#fff;--surface-muted:#FBFBF9;--hover:#F4F4F0;"
    "--success:#1F7A44;--success-dark:#1A6B3A;--success-soft:#E3F1E7;"
    "--danger:#B8322A;--danger-dark:#A1261E;"
    "--warning:#B26B00;--warning-soft:#FAEED3;--warning-text:#855000;--placeholder:#8C9198;--on-color:#fff;"
    "--link:#0B5F6A;color-scheme:light dark}"
    # The same tokens for a phone set to dark (ui/css/tokens.css, dark).
    "@media (prefers-color-scheme:dark){:root{--brand-soft:#12383D;--ring:rgba(108,195,206,.4);"
    "--text:#ECEDEE;--text-2:#C9CDD1;--muted:#9AA1A8;--border:#2E3235;--border-strong:#454A4F;"
    "--canvas:#121415;--surface:#1B1E20;--surface-muted:#22262A;--hover:#262A2E;--link:#6CC3CE;"
    "--success-soft:#17301F;--success-dark:#7FD39B;--warning-soft:#3A2E12;--warning-text:#F0C674;--placeholder:#7C838A}}"
    # Inter, the app's face, served by this same backend (variable weight); any machine without it falls back to the system sans.
    "@font-face{font-family:Inter;font-style:normal;font-weight:100 900;font-display:swap;"
    "src:url('/vendor/inter/inter-latin-wght-normal.woff2') format('woff2-variations')}"
    # Phone first: the base styles are the 360 px ones; the 481 px block widens the card and frees the buttons.
    "*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}"
    "body{margin:0;background:var(--canvas);color:var(--text);"
    "font:14px/1.55 Inter,'Segoe UI',system-ui,sans-serif;font-feature-settings:'cv02','cv03','cv04','cv11';font-variant-numeric:tabular-nums;"
    "-webkit-font-smoothing:antialiased}"
    "b,strong{font-weight:600}"
    # The brand bar and the one card.
    "header{display:flex;align-items:center;gap:10px;max-width:600px;margin:0 auto;padding:16px 16px 12px;"
    "font-size:14px;font-weight:600}"
    "header b{display:inline-flex;flex:none;width:28px;height:28px;align-items:center;justify-content:center;"
    "border-radius:7px;background:var(--brand);color:var(--on-color);font-size:14px;font-weight:700}"
    "main{display:block;max-width:600px;margin:0 8px 24px;padding:20px 16px;background:var(--surface);"
    "border:1px solid var(--border);border-radius:10px;box-shadow:0 1px 2px rgba(15,23,42,.06)}"
    "main>:last-child{margin-bottom:0}"
    # Type.
    "h1{margin:0 0 12px;font-size:22px;line-height:28px;font-weight:600;letter-spacing:-.01em}"
    "h2{margin:24px 0 8px;font-size:16px;line-height:22px;font-weight:600}"
    "p{margin:0 0 12px}"
    # A server sentence may start in lower case ("this link is not valid"); the page shows it as a sentence.
    "main>h1+p::first-letter{text-transform:uppercase}"
    # The page's opening words carry the company and the full amount; give them a lead-paragraph size, wherever
    # a note or a done callout sits ahead of them.
    "main>p:first-of-type:not(.note):not(.done):not(.muted),main>p.note+p:not(.note):not(.done):not(.muted),"
    "main>p.done+p:not(.muted){font-size:15px;line-height:1.5}"
    "a{color:var(--link);text-decoration:underline;text-underline-offset:2px}a:hover{color:var(--brand-hover)}"
    "ul{margin:0 0 12px;padding-left:20px}li{margin-bottom:4px}"
    # Tables: a quiet working table, amounts right, a fact list with the amount prominent.
    "table{width:100%;border-collapse:collapse;margin:8px 0 16px;font-size:14px;font-variant-numeric:tabular-nums}"
    "th{background:var(--surface-muted);color:var(--muted);font-size:12px;font-weight:600}"
    "td,th{padding:9px 10px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}"
    "td:last-child,th:last-child{text-align:right}"
    "table.facts td{border:0;padding:4px 12px 4px 0;text-align:left;vertical-align:top}"
    "table.facts td:first-child{color:var(--muted);width:40%}"
    "table.facts td:last-child{text-align:left;font-weight:500}table.facts b{font-size:15px}"
    # Forms: 44 px touch fields, the brand ring on focus.
    "label{display:block;margin:12px 0 6px;font-weight:500}"
    "textarea,input,select{display:block;width:100%;min-height:44px;margin:0 0 12px;padding:10px 12px;"
    "background:var(--surface);color:var(--text);border:1px solid var(--border-strong);border-radius:7px;font:inherit}"
    "textarea{resize:vertical}::placeholder{color:var(--placeholder);opacity:1}"
    "textarea:focus,input:focus,select:focus{outline:none;border-color:var(--brand);box-shadow:0 0 0 3px var(--ring)}"
    # Buttons: one yes, one stop, a quiet step, an in-place helper; full width and 44 px tall on a phone.
    "button{display:block;width:100%;min-height:44px;margin:0 0 8px;padding:11px 20px;"
    "border:1px solid var(--border-strong);border-radius:8px;background:var(--surface);color:var(--text);"
    "font:inherit;font-weight:600;cursor:pointer}"
    "button:hover{background:var(--hover)}"
    "button:focus-visible{outline:2px solid var(--brand);outline-offset:2px}"
    ".ok{background:var(--success);border-color:var(--success);color:var(--on-color)}.ok:hover{background:var(--success-dark)}"
    ".no{background:var(--danger);border-color:var(--danger);color:var(--on-color)}.no:hover{background:var(--danger-dark)}"
    ".plain{background:var(--brand-soft);border-color:var(--brand-soft);color:var(--link)}"
    ".plain:hover{background:rgba(11,95,106,.18);border-color:rgba(11,95,106,.18)}"
    # One choice at a time (supplier answer): each choice is a closed card that opens its own form.
    "details.choice{margin:0 0 10px;border:1px solid var(--border-strong);border-radius:8px;background:var(--surface)}"
    "details.choice[open]{border-color:var(--brand);box-shadow:0 0 0 1px var(--brand)}"
    "details.choice>summary{display:flex;align-items:center;min-height:44px;padding:10px 14px;font-weight:600;"
    "cursor:pointer;list-style:none}details.choice>summary::-webkit-details-marker{display:none}"
    "details.choice>summary:focus-visible{outline:2px solid var(--brand);outline-offset:2px}"
    "details.choice>summary::after{content:'+';margin-left:auto;color:var(--muted);font-size:18px}"
    "details.choice[open]>summary::after{content:'−'}"
    "details.choice>div{padding:0 14px 8px}"
    # One line (a fact or a changed value) per field, for a form that must not scroll sideways on a phone.
    "fieldset.line{margin:0 0 12px;padding:10px 12px;border:1px solid var(--border);border-radius:8px;min-width:0}"
    "fieldset.line legend{padding:0 4px;font-weight:600}fieldset.line label{margin:8px 0 4px;font-weight:400;"
    "color:var(--muted);font-size:13px}fieldset.line input{margin-bottom:4px}"
    # A callout on the amber note, the green done, the fine print.
    ".muted{color:var(--muted);font-size:12.5px;line-height:18px}"
    ".note{margin:0 0 12px;padding:10px 12px;background:var(--warning-soft);color:var(--warning-text);"
    "border:1px solid rgba(178,107,0,.25);border-left:4px solid var(--warning);border-radius:8px}"
    ".note .plain{background:var(--surface);border-color:var(--border-strong)}"
    ".note .plain:hover{background:var(--hover)}"
    ".done{margin:0 0 12px;padding:12px 14px;background:var(--success-soft);color:var(--success-dark);"
    "border:1px solid rgba(31,122,68,.25);border-left:4px solid var(--success);border-radius:8px}"
    # On a phone a table scrolls inside the card rather than stretching the page; inputs keep a usable width.
    "@media (max-width:480px){table{display:block;overflow-x:auto}"
    "td input{margin-bottom:0;min-width:120px}td input[type=date]{min-width:130px}"
    "textarea,input,select{font-size:16px}}"
    "@media (min-width:481px){main{margin:0 auto 32px;padding:28px}"
    "button{display:inline-block;width:auto;margin:0 8px 8px 0}}"
)
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


def about_code(message: str) -> bool:
    """A refusal about the one-time code (missing, wrong, expired): the link itself is still good, so the page shows
    the form again with the message instead of saying the link cannot be used."""
    return "code" in message and not message.startswith("this link")


class Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


def page(
    title: str,
    body: str,
    status: int = 200,
    company: str = "",
    *,
    approval: bool = False,
    supplier: bool = False,
    actions: str = "",
    approver: str = "",
) -> HTMLResponse:
    """A link page. The company the page is about is the first thing in it (else the product's name)."""
    head = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<meta name=color-scheme content='light dark'>"
        f"<title>{escape(title)}</title>"
    )
    if approval:
        head += (
            "<script>try{const saved=localStorage.getItem('procureos_theme');"
            "document.documentElement.dataset.theme=saved==='dark'||(!saved&&matchMedia('(prefers-color-scheme:dark)').matches)"
            "?'dark':'light'}catch{}</script>"
            "<link rel=stylesheet href=/css/tokens.css><link rel=stylesheet href=/css/base.css>"
            "<link rel=stylesheet href=/css/layout.css><link rel=stylesheet href=/css/approval-link.css>"
        )
        name = f"<span class=approval-person>{escape(approver)}</span>" if approver else ""
        heading = "" if actions else f"<h1>{escape(title)}</h1>"
        content = (
            "</head><body class=approval-link><header class=approval-brand>"
            "<span class=brandmark aria-hidden=true><i></i><i></i><i></i></span>"
            "<span class=brand><span class=wordmark>Procure<span>OS</span></span></span>"
            f"{f'<strong>{escape(company)}</strong>' if company else ''}{name}</header>"
            f"<main><div class=approval-content>{heading}{body}</div>{actions}</main>"
        )
    elif supplier:
        content = (
            "<script>try{const saved=localStorage.getItem('procureos_theme');"
            "document.documentElement.dataset.theme=saved==='dark'||(!saved&&matchMedia('(prefers-color-scheme:dark)').matches)"
            "?'dark':'light'}catch{}</script>"
            "<link rel=stylesheet href=/css/tokens.css>"
            f"<style>{STYLE}</style><link rel=stylesheet href=/css/layout.css><link rel=stylesheet href=/css/portal.css>"
            "</head><body class=supplier-link><header>"
            "<span class=brandmark aria-hidden=true><i></i><i></i><i></i></span>"
            "<span class=brand><span class=wordmark>Procure<span>OS</span></span></span>"
            f"<span class=portal-brand-label>{escape(company or 'Supplier portal')}</span></header>"
            f"<main><h1>{escape(title)}</h1>{body}</main>"
        )
    else:
        content = (
            f"<style>{STYLE}</style></head><body><header><b aria-hidden=true>P</b>{escape(company or 'ProcureOS')}</header>"
            f"<main><h1>{escape(title)}</h1>{body}</main>"
        )
    return HTMLResponse(head + content + "</body></html>", status_code=status, headers=HEADERS)


def refuse(error: Refused, *, approval: bool = False, supplier: bool = False) -> HTMLResponse:
    return page(
        "This link cannot be used",
        f"<p>{escape(error.message)}</p>"
        "<p class=muted>Opening this link changed nothing. If you still need to act, reply to the email it came in.</p>",
        error.status,
        approval=approval,
        supplier=supplier,
    )


def supplier_acceptance_fields(payment_terms: str, msme_agreement: str | None) -> str:
    msme = (
        "<label><input type=checkbox name=msme_agreement required style='width:auto;min-height:0'> "
        f"I agree to the MSME payment terms. {escape(msme_agreement)}</label>"
        f"<input type=hidden name=msme_agreement_text value='{escape(msme_agreement, quote=True)}'>"
        if msme_agreement
        else ""
    )
    return (
        "<label>Name<input name=acceptor_name maxlength=150 autocomplete=name required></label>"
        "<label>Designation<input name=acceptor_designation maxlength=150 autocomplete=organization-title required></label>"
        "<label><input type=checkbox name=payment_terms required style='width:auto;min-height:0'> "
        f"I accept the order and its payment terms. {escape(payment_terms)}.</label>"
        f"<input type=hidden name=payment_terms_text value='{escape(payment_terms, quote=True)}'>" + msme
    )


def guard(request: Request, kind: str) -> str:
    """The key wrong links from this address are counted under; refused once there were too many."""
    key = f"{kind}-bad:{request.client.host if request.client else 'unknown'}"
    if ratelimit.count(key, WINDOW) >= MAX_BAD:
        raise Refused(429, "Too many wrong links from this address; try again in a little while.")
    return key


def open_company(slug: str) -> None:
    """A company in cutover or suspended takes no action through a signed link (D-04)."""
    from p2p.platform import company_state  # noqa: PLC0415 - company_state builds on the routing this page avoids

    if company_state.is_closed(slug):
        raise Refused(403, company_state.NOT_TAKING_ACTIONS)


def bad_link(key: str, message: str) -> Refused:
    """Count a wrong link against the address and say why it cannot be used."""
    ratelimit.add(key)
    return Refused(400, message)
