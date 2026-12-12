"""A supplier's mail and documents are shown to the buyer as HTML in the quote preview. Whatever the supplier writes stays
text: a <script> in the mail's subject or body, in a reply's attachment or in a Word quotation is escaped, with or
without the figures the reading marks. No database: the mail comes from a stub session."""

import io
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import docx
from sqlalchemy.orm import Session

from p2p.sourcing import quote_sources
from p2p.sourcing.quote_preview import ReadingMarks, _WordHtml, file_preview

SCRIPT = "<script>alert(1250.50)</script>"
ESCAPED = "&lt;script&gt;alert(<mark>1250.50</mark>)&lt;/script&gt;"
MARKS = ReadingMarks({Decimal("1250.50")}, {date(2026, 11, 30)})


class _Mailbox:
    """Answers the two reads of quote_sources._email: the mail, then its attachments."""

    def __init__(self, mail: dict[str, Any], attachments: dict[int, str]) -> None:
        self.mail = mail
        self.attachments = attachments

    def execute(self, statement: Any, params: dict[str, Any]) -> Any:
        if "from email_message" in str(statement):
            return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: self.mail))
        return [
            SimpleNamespace(id=i, filename=name, storage_key=f"k/{i}")
            for i, name in self.attachments.items()
            if i in params["ids"]
        ]


def test_the_reading_marks_escape_a_script_with_and_without_a_highlighted_figure() -> None:
    assert ReadingMarks().html('<script>alert("x")</script>') == "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;"
    assert MARKS.html(f"{SCRIPT} until 30/11/2026 & co") == f"{ESCAPED} until <mark>30/11/2026</mark> &amp; co"


def test_a_script_in_a_supplier_mail_subject_body_and_attachment_text_stays_escaped() -> None:
    # given a reply whose subject, body and attachment text carry a script around the quoted price
    mail = {
        "subject": f"Quote {SCRIPT}",
        "from_addr": "sales@supplier.example",
        "body_text": f'<img src=x onerror="alert(1)"> Rs 1250.50 {SCRIPT}',
        "raw_document_id": None,
        "attachment_ids": [7],
    }
    reading = {"lines": [{"unit_price": "1250.50"}], "attachment_text": {"7": f"Rate {SCRIPT}"}}
    db = cast(Session, _Mailbox(mail, {7: "quote.pdf"}))

    # when the buyer opens the preview of the draft read from it
    email, attachment = quote_sources._email(db, "RFQ-1", 1, reading)

    # then every part is text, and only the price is marked
    assert email.preview is not None
    assert email.preview["subject"] == f"Quote {ESCAPED}"
    assert email.preview["html"] == f"&lt;img src=x onerror=&quot;alert(1)&quot;&gt; Rs <mark>1250.50</mark> {ESCAPED}"
    assert attachment.excerpt == f"Rate {ESCAPED}"


def test_a_script_in_a_word_quotation_stays_escaped_in_its_heading_paragraph_and_table() -> None:
    doc = docx.Document()
    doc.add_heading(f"Quotation {SCRIPT}", level=1)
    doc.add_paragraph(f"Seal Rs 1250.50 {SCRIPT}")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = SCRIPT
    with io.BytesIO() as buffer:
        doc.save(buffer)
        result = file_preview(buffer.getvalue(), "quote.docx", MARKS)

    assert result["type"] == "html"
    assert "<script" not in result["html"]
    assert result["html"].count(ESCAPED) == 3
    assert f"<h1>Quotation {ESCAPED}</h1>" in result["html"]
    assert "<table>" in result["html"]


def test_the_word_html_keeps_only_document_structure_from_hostile_markup() -> None:
    # given HTML a converted document could hold: handlers, scripts, frames, links, odd attributes and comments
    parser = _WordHtml(MARKS)
    parser.feed(
        '<p onclick="steal()">Rs 1250.50</p><script>alert(1)</script><img src=x onerror=alert(1)>'
        '<img src="data:image/png;base64,AAAA" alt=\'"><script>alert(2)</script>\'>'
        "<table><tr><td colspan='2 onmouseover=alert(3)'>a</td><td colspan=\"2\">b</td></tr></table>"
        '<a href="javascript:alert(4)">link</a><svg onload=alert(5)></svg><iframe src=x></iframe>'
        "<!-- <script>c</script> -->&lt;script&gt;"
    )
    parser.close()

    # then only the allowed tags remain, without attributes except a numeric span and an inline image
    assert "".join(parser.parts) == (
        "<p>Rs <mark>1250.50</mark></p>alert(1)"
        '<img src="data:image/png;base64,AAAA" alt="&quot;&gt;&lt;script&gt;alert(2)&lt;/script&gt;">'
        '<table><tr><td>a</td><td colspan="2">b</td></tr></table>link&lt;script&gt;'
    )
