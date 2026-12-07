"""The look of every email the platform sends: one calm, branded HTML layout around the plain-text message.

Each email keeps its plain-text body (what is stored, searched and read by mail programs that show text only); this adds
the HTML version beside it. The colours match the app (ui/css/tokens.css); everything is inline, as mail programs need.
`from_text` turns the plain text into HTML without changing a word: paragraphs, "Label: value" lines, lists, quotes and
links. Nothing in the text is ever treated as markup.
"""

import re
from html import escape

BRAND = "#0B5F6A"  # the app's teal (ui/css/tokens.css)
TEXT = "#1B1D1F"
MUTED = "#62686F"
BORDER = "#E2E2DC"
CANVAS = "#F6F6F3"
FONT = "Inter,'Segoe UI',system-ui,-apple-system,Roboto,Helvetica,Arial,sans-serif"
# Mail programs that honour a style block get the dark palette; the rest keep the inline light colours.
_DARK = (
    "@media (prefers-color-scheme:dark){"
    ".em-bg{background:#121415!important}.em-card{background:#1B1E20!important;border-color:#2E3235!important}"
    ".em-text{color:#ECEDEE!important}.em-muted{color:#9AA1A8!important}.em-line{border-color:#2E3235!important}"
    ".em-link{color:#6CC3CE!important}.em-btn{background:#0B5F6A!important;color:#ffffff!important}}"
)

_URL = re.compile(r"https?://[^\s<>\"']+")
_BARE_URL = re.compile(r"^https?://\S+$")
_LABEL = re.compile(r"^([A-Z][\w ,'()/-]{0,30}): (.+)$")


def button(href: str, label: str) -> str:
    """The one primary button of an email: a link styled as a solid block, 44 px tall, that works in every mail program."""
    return (
        f'<a class="em-btn" href="{escape(href)}" style="display:inline-block;padding:13px 24px;margin:0 8px 8px 0;'
        f"border-radius:8px;background:{BRAND};color:#ffffff;text-decoration:none;font-weight:600;font-size:16px;"
        f'line-height:18px;font-family:{FONT}">{escape(label)}</a>'
    )


def fallback_link(url: str) -> str:
    """Under a button: the same address as text, for a mail program that does not show the button."""
    return (
        f'<p class="em-muted" style="margin:0 0 16px;color:{MUTED};font-size:14px">If the button does not work, copy this '
        f'link into your browser:<br><a class="em-link" href="{escape(url)}" style="color:{BRAND};word-break:break-all">'
        f"{escape(url)}</a></p>"
    )


def _inline(text: str) -> str:
    """Escape a line and make its web addresses links."""
    out, last = [], 0
    for m in _URL.finditer(text):
        out.append(escape(text[last : m.start()]))
        url = m.group(0).rstrip(".,)")
        out.append(f'<a class="em-link" href="{escape(url)}" style="color:{BRAND}">{escape(url)}</a>')
        last = m.start() + len(url)
    out.append(escape(text[last:]))
    return "".join(out)


def _block(lines: list[str], action: list[tuple[str, str]]) -> str:
    """One paragraph, list or quote. `action` is [(label, url)] while the email's one button is still to be made: a block
    that ends in a bare address shows that address as the button (and, below it, as text for a program that hides it)."""
    if all(ln.lstrip().startswith(("- ", "* ", "• ")) for ln in lines):
        items = "".join(f'<li style="margin:0 0 4px">{_inline(ln.lstrip()[2:])}</li>' for ln in lines)
        return f'<ul style="margin:0 0 16px;padding-left:20px">{items}</ul>'
    if all(ln.startswith(">") for ln in lines):
        quoted = "<br>".join(_inline(ln[1:].strip()) for ln in lines)
        return (
            f'<blockquote class="em-muted em-line" style="margin:0 0 16px;padding:8px 14px;border-left:3px solid {BORDER};'
            f'color:{MUTED}">{quoted}</blockquote>'
        )
    tail = ""
    if action and _BARE_URL.match(lines[-1].strip()):
        label, url = action.pop()[0], lines[-1].strip()
        lines, tail = lines[:-1], f'<p style="margin:0 0 8px">{button(url, label)}</p>{fallback_link(url)}'
    rendered = []
    for ln in lines:
        m = _LABEL.match(ln.strip())
        rendered.append(
            f'<span class="em-muted" style="color:{MUTED}">{escape(m.group(1))}:</span> <strong>{_inline(m.group(2))}</strong>'
            if m
            else _inline(ln)
        )
    return (f'<p style="margin:0 0 16px">{"<br>".join(rendered)}</p>' if rendered else "") + tail


def from_text(body: str, button_label: str = "Open") -> str:
    """The plain-text body as HTML paragraphs, lists and quotes, every word kept. The first address that stands alone
    on a line becomes the email's one button, labelled `button_label`."""
    blocks: list[list[str]] = [[]]
    for line in body.replace("\r\n", "\n").split("\n"):
        if line.strip():
            blocks[-1].append(line.rstrip())
        elif blocks[-1]:
            blocks.append([])
    action = [(button_label, "")]
    return "".join(_block(b, action) for b in blocks if b)


def wrap(title: str, inner_html: str, *, footer: str = "", company: str = "", preheader: str = "") -> str:
    """A complete HTML email: 600 px, one column, the company (else the product) first, the title, the message and a quiet
    footer. `inner_html` is already safe. The head carries charset, viewport, language and the colour-scheme hints."""
    note = footer or "Sent by ProcureOS. You can reply to this email; your reply reaches the purchasing team."
    name = escape(company or "ProcureOS")
    hidden = (
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{escape(preheader)}</div>'
        if preheader
        else ""
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">'
        f"<title>{escape(title)}</title><style>:root{{color-scheme:light dark;supported-color-schemes:light dark}}{_DARK}"
        "</style></head>"
        f'<body class="em-bg" style="margin:0;padding:0;background:{CANVAS}">{hidden}'
        f'<table role="presentation" class="em-bg" width="100%" cellpadding="0" cellspacing="0" style="background:{CANVAS}">'
        '<tr><td align="center" style="padding:24px 12px">'
        '<table role="presentation" class="em-card em-text" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:600px;background:#ffffff;border:1px solid {BORDER};border-radius:10px;font-family:{FONT};'
        f'font-size:16px;line-height:1.55;color:{TEXT}">'
        f'<tr><td class="em-line" style="padding:16px 24px;border-bottom:1px solid {BORDER}">'
        '<span style="display:inline-block;width:28px;height:28px;line-height:28px;text-align:center;border-radius:7px;'
        f'background:{BRAND};color:#ffffff;font-weight:700;font-size:14px;vertical-align:middle">P</span>'
        f'<span class="em-text" style="font-weight:600;font-size:16px;margin-left:10px;vertical-align:middle">{name}</span>'
        "</td></tr>"
        f'<tr><td style="padding:24px 24px 8px"><h1 class="em-text" style="margin:0 0 16px;font-size:20px;line-height:1.35;'
        f'font-weight:600;color:{TEXT}">{escape(title)}</h1>{inner_html}</td></tr>'
        f'<tr><td class="em-line em-muted" style="padding:14px 24px;border-top:1px solid {BORDER};color:{MUTED};'
        f'font-size:13px">{escape(note)}</td></tr>'
        "</table></td></tr></table></body></html>"
    )


def text_email(
    subject: str, body: str, *, footer: str = "", company: str = "", button_label: str = "Open", preheader: str = ""
) -> str:
    """The HTML version of a plain-text email."""
    return wrap(subject, from_text(body, button_label), footer=footer, company=company, preheader=preheader)
