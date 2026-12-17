"""The look and words of mail and link pages: the company first, the app's teal, one button, terms in words, short
subjects, links built from the public base address, and a form field for every label."""

import re
import sys
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_dispatch import _approved_order
from test_orders import _logins, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import triggers
from p2p.approvals import approval_email
from p2p.config import get_settings
from p2p.formulas.words import delivery_terms_words, payment_terms_words
from p2p.orders import dispatch
from p2p.platform import (
    email_layout,
    exception_cases,
    exceptions,
    link_pages,
    notifications,
    public_url,
    sod,
    supplier_link_api,
    tasks,
)
from p2p.platform import service_entry_api as service_page

# ---- terms in words ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "name", "words"),
    [
        ("NET30", None, "30 days from invoice"),
        ("NET45", "Net 45 days from invoice", "45 days from invoice"),
        ("NET45", "Net 45", "45 days from invoice"),
        ("NET30R", None, "30 days from goods receipt"),
        ("NET45A", None, "45 days from acceptance"),
        ("IMM", None, "Immediate on receipt of invoice"),
        ("IMM", "Immediate on receipt of invoice", "Immediate on receipt of invoice"),
        (None, None, "As agreed"),
        ("", None, "As agreed"),
        ("ADV_50", None, "ADV 50"),
    ],
)
def test_a_payment_terms_code_is_read_in_words(code: str | None, name: str | None, words: str) -> None:
    assert payment_terms_words(code, name) == words


@pytest.mark.parametrize(
    ("code", "words"),
    [
        ("for_destination", "Delivered to our location"),
        ("ex_works", "Collected from your works"),
        ("door_delivery", "Delivered to the door"),
        ("free_on_board", "Free on board"),
        (None, "As agreed"),
    ],
)
def test_a_delivery_terms_code_is_read_in_words(code: str | None, words: str) -> None:
    assert delivery_terms_words(code) == words


# ---- the public base address ------------------------------------------------------------------------------------


def test_links_follow_the_public_base_address_and_a_server_on_another_port_mails_its_own_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "public_base_url", "https://procure.example.com/")
    assert public_url.url("/supplier/abc") == "https://procure.example.com/supplier/abc"
    assert public_url.url("#/requisitions/REQ-1") == "https://procure.example.com/#/requisitions/REQ-1"

    monkeypatch.setattr(get_settings(), "public_base_url", "")
    monkeypatch.setattr(sys, "argv", ["uvicorn", "p2p.main:app", "--port", "8091"])
    assert public_url.base() == "http://127.0.0.1:8091"
    monkeypatch.setattr(sys, "argv", ["uvicorn", "p2p.main:app", "--port=8092"])
    assert public_url.url("/approve/x") == "http://127.0.0.1:8092/approve/x"
    monkeypatch.setattr(sys, "argv", ["pytest"])
    monkeypatch.delenv("PORT", raising=False)
    assert public_url.base() == "http://127.0.0.1:8000"


def test_every_mailed_link_is_built_from_the_one_base_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from p2p.approvals import email_links
    from p2p.orders import supplier_links

    monkeypatch.setattr(get_settings(), "public_base_url", "http://127.0.0.1:8091")
    assert email_links.app_url("REQ-1") == "http://127.0.0.1:8091/#/requisitions/REQ-1"
    assert supplier_links.url("tok").startswith("http://127.0.0.1:8091/supplier/")


def test_supplier_emails_use_the_configured_public_url_in_a_worker_without_server_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from p2p.config import Settings
    from p2p.orders import supplier_links

    monkeypatch.setattr(sys, "argv", ["worker"])
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://review.example.com:8443/")
    monkeypatch.setenv("UVICORN_PORT", "8191")
    configured = Settings(_env_file=None)
    monkeypatch.setattr(public_url, "get_settings", lambda: configured)
    assert supplier_links.url("tok") == "https://review.example.com:8443/supplier/tok"
    configured.public_base_url = ""
    assert supplier_links.url("tok") == "http://127.0.0.1:8191/supplier/tok"


def test_no_mailed_link_is_built_from_the_request_the_server_is_answering() -> None:
    # given the backend's source: a link in an email must come from public_url, never from the caller's host
    # (a tunnel or proxy address the caller used would end up in a supplier's inbox)
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "p2p"
    reading_the_host = re.compile(
        r"request\.base_url|request\.url_for|request\.url(?!\.path)|headers\.get\(.host|x-forwarded", re.I
    )
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "migrations" not in path.parts and reading_the_host.search(path.read_text(encoding="utf-8"))
    ]
    # then no module does
    assert offenders == [], offenders


# ---- the email layout -------------------------------------------------------------------------------------------


def test_an_email_has_the_standard_head_the_teal_and_one_primary_button() -> None:
    body = "Dear Sir,\n\nPlease look at the order.\n\nTo answer it, open the order:\nhttps://x.example/supplier/tok\n\nRegards"
    html = email_layout.text_email(
        "Purchase order PO-1",
        body,
        company="Apex Pumps",
        button_label="Answer the order",
    )

    assert html.startswith('<!doctype html><html lang="en"><head><meta charset="utf-8">')
    for part in (
        'name="viewport"',
        'name="color-scheme"',
        'name="supported-color-schemes"',
        "max-width:600px",
    ):
        assert part in html
    assert "#0B5F6A" in html and "#2453C7" not in html and "Inter" in html
    assert "prefers-color-scheme:dark" in html and "font-size:16px" in html
    assert html.count('class="em-btn"') == 1 and ">Answer the order<" in html
    assert html.index("Apex Pumps") < html.index("<h1")  # the company is the first thing
    assert "text-transform" not in html and "uppercase" not in html.lower()
    # the address is under the button as text, once more only as that fallback
    assert html.count("https://x.example/supplier/tok") == 3  # button href, fallback href, fallback text
    assert "If the button does not work" in html


def test_a_second_address_in_a_mail_stays_a_plain_link_not_a_second_button() -> None:
    html = email_layout.text_email("Two", "First:\nhttps://a.example/1\n\nSecond:\nhttps://b.example/2")
    assert html.count('class="em-btn"') == 1 and "https://b.example/2" in html


# ---- the approval email ---------------------------------------------------------------------------------------


def _facts(lines: int) -> dict[str, Any]:
    return {
        "company": "Apex Pumps",
        "line_count": lines,
        "total_inr": "₹ 5,40,000.00",
        "summary": f"Production asks for {lines} lines worth ₹ 5,40,000.00 in all, for delivery at Plant 1.",
        "justification": "",
        "budget": "Within budget",
        "why": "It came to you as plant head (step 1 of 2).",
        "app_url": "http://127.0.0.1:8000/#/requisitions/REQ-1",
        "lines": [
            {
                "item": f"Item {i}",
                "qty": "1",
                "uom": "NOS",
                "price": "₹ 1.00",
                "amount": "₹ 1.00",
                "need_by": "",
            }
            for i in range(lines)
        ],
    }


def test_the_approval_email_shows_the_facts_the_first_lines_and_one_button() -> None:
    f = {**_facts(27), "otp": False}
    doc = approval_email.Doc(
        noun="request", no="REQ-1", facts=f, rows=(("Estimated total", ""), ("Budget", f["budget"])),
        total_label="Estimated total", review_url="http://127.0.0.1:8000/approve/tok", buttons=False, reply=True,
    )  # fmt: skip
    html = approval_email.render(doc, "new").html

    assert html.count('class="em-btn"') == 1 and ">Review and decide<" in html
    assert "?do=" not in html and ">Approve<" not in html and ">Reject<" not in html
    assert "Apex Pumps" in html and "27 lines" in html and "₹ 5,40,000.00" in html
    assert "Item 4" in html and "Item 5" not in html and "and 22 more lines" in html


# ---- notifications ----------------------------------------------------------------------------------------------


def test_a_mail_subject_is_short_and_keeps_whole_words() -> None:
    long = "Moved to you: Rolled oats at PLT-BLR: On hand 0 KGS is at or below the reorder point 50; order up to 200"
    short = notifications.short_subject(long)
    assert len(short) <= notifications.SUBJECT_MAX and short.endswith("…") and short.startswith("Moved to you:")
    assert notifications.short_subject("Approve request REQ-1 (Rs 1,000.00)") == "Approve request REQ-1 (Rs 1,000.00)"


def test_the_text_added_to_a_notification_mail_starts_a_new_paragraph() -> None:
    joined = notifications._joined("Due 28 Nov 2026 18:00.", "Raise the restock request, or say why it should wait")
    assert "18:00.Raise" not in joined and joined.startswith("Due 28 Nov 2026 18:00.\n\nRaise")


# ---- link pages -------------------------------------------------------------------------------------------------

_LINES = [
    {
        "line_no": n,
        "description": f"Item {n}",
        "item_code": f"I{n}",
        "qty": 10,
        "uom": "NOS",
        "unit_price": 100,
        "need_by": None,
        "promised_date": None,
        "left": 10,
    }
    for n in (1, 2)
]
_PO = {
    "no": "PO-1",
    "version": 1,
    "total": 2360,
    "company": "Apex Pumps",
    "masked": "s****@x.example",
    "payment_terms": "Net 30 days from the invoice date",
    "msme_agreement": None,
}


def _inputs_have_labels(html: str) -> list[str]:
    """The fields (not hidden or buttons) with neither a label for their id nor a label around them."""
    bad = []
    labelled = set(re.findall(r"<label for=['\"]?([\w-]+)", html))
    for m in re.finditer(r"<(input|select|textarea)\b([^>]*)>", html):
        attrs = m.group(2)
        if "type=hidden" in attrs or "type=submit" in attrs:
            continue
        ident = re.search(r"\bid=['\"]?([\w-]+)", attrs)
        wrapped = html.rfind("<label>", 0, m.start()) > html.rfind("</label>", 0, m.start())
        if not wrapped and not (ident and ident.group(1) in labelled) and "aria-label" not in attrs:
            bad.append(attrs.strip()[:60])
    return bad


def test_the_supplier_answer_page_leads_with_the_order_and_opens_one_choice_at_a_time() -> None:
    body = supplier_link_api._respond_form("tok", _PO, _LINES)

    assert body.index("placed order PO-1") < body.index("What would you like to do?")
    assert body.count("<details class=choice") == 3 and body.count(" open>") == 1  # Accept is the open one
    for choice in ("Accept the order", "Ask for a change", "Decline the order"):
        assert f"<summary>{choice}</summary>" in body
    assert "<table" not in body  # no table to run off the card on a phone
    assert _inputs_have_labels(body) == []
    # a date typed for a change shows its format; no other field leans on a placeholder
    assert "placeholder" not in body.replace('placeholder="YYYY-MM-DD"', "")
    assert "Email me a code" in body and "name=code" in body


def test_the_link_page_names_the_company_first_and_the_terms_are_not_in_all_capitals() -> None:
    page = link_pages.page(
        "Purchase order PO-1",
        "<table><tr><th>Item</th></tr></table>",
        company="Apex Pumps",
    )
    html = page.body.decode()
    assert html.index("Apex Pumps") < html.index("<h1>") and "name=color-scheme" in html
    assert re.search(r"th[{][^}]*text-transform", html) is None and "#0B5F6A" in html and "Inter" in html


def test_the_service_page_labels_every_field() -> None:
    line = {
        "description": "Calibration",
        "supplier": "Lab",
        "po_no": "PO-1",
        "qty": 1,
        "uom": "",
        "received_qty": 0,
        "amount": 1000,
    }
    html = service_page._form("tok", line, "Apex Pumps").body.decode()
    assert _inputs_have_labels(html) == [] and "Apex Pumps" in html and "Confirm" in html


# ---- the order mail ---------------------------------------------------------------------------------------------


def test_the_order_mail_has_terms_in_words_a_button_and_no_raw_code_or_address(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)
    shop.execute(text("update po set payment_terms_code = 'NET45', delivery_terms = 'for_destination'"))
    shop.commit()
    outbox.sent.clear()

    dispatch.send_po(shop, po_no, sod.user(logins["buyer"]), tenant=shop.info["slug"])

    (mail,) = outbox.sent
    body, html = mail["body"], mail["html"]
    assert "Payment terms: 45 days from invoice" in body and "Delivery terms: Delivered to our location" in body
    assert re.search(r"NET\d|for_destination", body + html) is None
    assert html.count('class="em-btn"') == 1 and ">Answer the order<" in html
    assert '<a class="em-link"' not in html.split("Regards")[0] or "/supplier/" in html
    assert re.search(r">https?://[^<]*/supplier/", html) is not None  # the address appears once, as the fallback text
    assert 'lang="en"' in html and "viewport" in html


# ---- one mail for one event -------------------------------------------------------------------------------------


def test_a_task_that_is_its_own_case_is_not_announced_again_as_moved_to_the_same_person(
    shop: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan signal is a task opened with its own step words ("New task" is mailed). The case sweep then names the step
    the exceptions screen shows; for the same person that is no move, so no second mail ("A case moved to you")."""
    logins = _logins(shop)
    slug = shop.info["slug"]
    key = "below_level:ITEM-1:PLT-1"
    task_id = tasks.create_task(
        shop, slug, kind=triggers.KIND, title="Rolled oats at PLT-1: on hand 0", assignee=logins["stores"],
        sla_hours=8, case_key=key, step="An item is at its reorder level", email=False,
    )  # fmt: skip
    row = exceptions.Stuck(
        "below_level", "ITEM-1", "#/exceptions", "Rolled oats at PLT-1: on hand 0", "Planner: Stores", "Raise the request",
        date(2026, 11, 28), task_id=task_id, case_key=key,
    )  # fmt: skip
    monkeypatch.setattr(exceptions, "collect", lambda _db, _today, _calendar: [row])
    monkeypatch.setattr(exception_cases, "assignee", lambda _db, _tenant, _s: (logins["stores"], False))

    first = exception_cases.sweep(shop, slug, datetime.now(UTC))
    second = exception_cases.sweep(shop, slug, datetime.now(UTC))

    shop.rollback()
    assert first["moved"] == 0 and second["moved"] == 0
    assert shop.execute(text("select count(*) from notification where kind = 'case'")).scalar_one() == 0
    assert shop.execute(text("select step from task where id = :i"), {"i": task_id}).scalar_one() == "Planner: Stores"
