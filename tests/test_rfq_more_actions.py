"""The RFQ page's "More" actions: adding a supplier to an RFQ already out, resending the request to suppliers that
have not replied, downloading the comparison as Excel, and cancelling a request RFQ before any award. Extending the
closing date, editing a draft's suppliers, inviting a prospect, reminding suppliers and cancelling a period RFQ
already existed (`test_late_bids`, `test_period_rfq`)."""

import io
import uuid
from datetime import date, timedelta
from decimal import Decimal

import openpyxl
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _quote, _sent_rfq, _three_quotes, shop  # noqa: F401 - fixtures and helpers
from test_sourcing import PASSWORD, Outbox, _request, _source, client, db, outbox  # noqa: F401

from p2p.formulas.calendar import business_today
from p2p.orders import quotes
from p2p.platform import routing, sod, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.sourcing import closing, service


def _buyer(session: Session) -> int:
    if "more_buyer" not in session.info:
        session.info["more_buyer"] = users.create_user(
            session.info["slug"],
            f"more{session.info['sfx']}@x.example",
            PASSWORD,
            "More Buyer",
            "Buyer",
        )
    return int(session.info["more_buyer"])


def _requester(session: Session) -> int:
    if "more_requester" not in session.info:
        session.info["more_requester"] = users.create_user(
            session.info["slug"],
            f"req{session.info['sfx']}@x.example",
            PASSWORD,
            "A Requester",
            "Requester",
        )
    return int(session.info["more_requester"])


def _audit(session: Session, action: str, rfq: str) -> list:
    return session.execute(
        text("select before, after, reason from audit_event where action = :a and entity_id = :n order by id"),
        {"a": action, "n": rfq},
    ).all()


def _draft_rfq(session: Session, no: str = "R-DRAFT") -> tuple[str, str, int]:
    """A sourced RFQ nobody has confirmed sending yet (D42): draft, with its sending proposal waiting."""
    saved = session.info.pop("confirm_sends", None)  # an earlier `_sent_rfq` in the test turned auto-send on
    try:
        result = _source(session, _request(session, no, [("B", "5", None, "C1")]))
    finally:
        if saved is not None:
            session.info["confirm_sends"] = saved
    return no, result.rfqs[0], result.proposals[0]


# ---- adding a supplier ----------------------------------------------------------------------------------------------


def test_adding_an_active_supplier_to_an_out_rfq_sends_it_the_same_request(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    subject = outbox.sent[0]["subject"]
    before = len(outbox.sent)

    got = service.add_supplier(shop, rfq, "S4", _buyer(shop), TODAY)

    assert got == {"supplier_code": "S4", "email": "s4@supplier.example", "sent": 1}
    mails = outbox.sent[before:]
    assert [(m["to"], m["subject"]) for m in mails] == [("s4@supplier.example", subject)]
    assert f"Reference: {rfq}" in mails[0]["body"]
    row = shop.execute(
        text("select email, invited_at is not null from rfq_supplier where rfq_no = :n and supplier_code = 'S4'"),
        {"n": rfq},
    ).one()
    assert row == ("s4@supplier.example", True)
    (added,) = _audit(shop, "rfq.supplier_add", rfq)
    assert added[1] == {"supplier": "S4", "email": "s4@supplier.example"}
    assert [row["code"] for row in service.addable_suppliers(shop, rfq, TODAY)] == []


def test_a_supplier_is_not_added_twice_nor_when_it_is_not_active_or_has_no_email(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    buyer = _buyer(shop)
    before = len(outbox.sent)

    for code, words in [
        ("S1", "already invited"),
        ("S6", "not an active supplier"),
        ("S5", "cannot be added"),
        ("NOPE", "does not exist"),
    ]:
        with pytest.raises(service.SourcingError, match=words):
            service.add_supplier(shop, rfq, code, buyer, TODAY)
        shop.rollback()

    assert len(outbox.sent) == before
    assert shop.execute(text("select count(*) from rfq_supplier where rfq_no = :n"), {"n": rfq}).scalar_one() == 3
    assert _audit(shop, "rfq.supplier_add", rfq) == []


def test_a_supplier_is_added_only_while_the_rfq_is_out_and_by_a_sender(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, draft, _proposal = _draft_rfq(shop)
    buyer = _buyer(shop)

    with pytest.raises(service.SourcingError, match="only while the RFQ is out"):
        service.add_supplier(shop, draft, "S4", buyer, TODAY)
    shop.rollback()

    _, rfq = _sent_rfq(shop, outbox, no="R-OUT")
    with pytest.raises(HTTPException) as err:
        service.add_supplier(shop, rfq, "S4", _requester(shop), TODAY)
    assert err.value.status_code == 403
    shop.rollback()
    assert (
        shop.execute(
            text("select count(*) from rfq_supplier where rfq_no = :n and supplier_code = 'S4'"),
            {"n": rfq},
        ).scalar_one()
        == 0
    )


def test_a_supplier_is_not_added_after_the_rfq_has_closed_and_the_page_offers_no_button(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an RFQ out with the suppliers, closing on 13 Nov
    _, rfq = _sent_rfq(shop, outbox)
    buyer = _buyer(shop)
    before = len(outbox.sent)

    # when a supplier is added the day after it closed, then it is refused like a resend and nothing is sent
    with pytest.raises(service.SourcingError, match="closed on 13 Nov 2026"):
        service.add_supplier(shop, rfq, "S4", buyer, date(2026, 11, 14))
    shop.rollback()
    assert len(outbox.sent) == before

    # and the RFQ page offers Add supplier only while the RFQ is open: closed, it is gone
    headers = _headers(shop.info["slug"], buyer, "Buyer")
    assert client.get(f"/api/rfqs/{rfq}", headers=headers).json()["can_add_supplier"] is True
    closed = business_today() - timedelta(days=1)
    shop.execute(text("update rfq set due_date = :d where no = :n"), {"d": closed, "n": rfq})
    shop.commit()
    assert client.get(f"/api/rfqs/{rfq}", headers=headers).json()["can_add_supplier"] is False


def test_an_rfq_sent_without_a_buyers_confirmation_offers_no_add_supplier_as_the_service_refuses_it(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an RFQ out with the suppliers that no buyer confirmed (sent by the autopilot)
    _, rfq = _sent_rfq(shop, outbox)
    shop.execute(text("update rfq set confirmed_at = null, confirmed_by = null where no = :n"), {"n": rfq})
    shop.commit()
    buyer = _buyer(shop)

    # then the service refuses to add a supplier, and the page does not offer it
    with pytest.raises(service.SourcingError, match="no buyer's confirmation"):
        service.add_supplier(shop, rfq, "S4", buyer, TODAY)
    shop.rollback()
    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(shop.info["slug"], buyer, "Buyer")).json()
    assert page["can_add_supplier"] is False and page["addable_suppliers"] == []


def test_a_supplier_whose_request_cannot_be_sent_is_not_left_added(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # given an RFQ out, and the sending of the request failing
    _, rfq = _sent_rfq(shop, outbox)
    before = len(outbox.sent)

    def broken(*_args: object, **_kw: object) -> None:
        raise RuntimeError("the mail could not be written")

    monkeypatch.setattr(service, "invitation_mail", broken)

    # when a supplier is added
    with pytest.raises(RuntimeError):
        service.add_supplier(shop, rfq, "S4", _buyer(shop), TODAY)
    shop.rollback()

    # then nothing of it stays: no invitation row, no audit row, no mail (one transaction with the sending)
    added = shop.execute(
        text("select count(*) from rfq_supplier where rfq_no = :n and supplier_code = 'S4'"), {"n": rfq}
    ).scalar_one()
    assert added == 0
    assert _audit(shop, "rfq.supplier_add", rfq) == []
    assert len(outbox.sent) == before


# ---- resending ------------------------------------------------------------------------------------------------------


def test_resending_sends_the_full_request_again_to_suppliers_who_have_not_replied(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S2", "190")  # S2 has replied
    shop.execute(
        text("update rfq_supplier set declined = true where rfq_no = :n and supplier_code = 'S3'"),
        {"n": rfq},
    )
    shop.commit()
    subject = outbox.sent[0]["subject"]
    before = len(outbox.sent)

    got = closing.resend(shop, rfq, _buyer(shop), today=TODAY)

    assert got == {"mailed": 1, "suppliers": ["S1"]}
    mails = outbox.sent[before:]
    assert [(m["to"], m["subject"]) for m in mails] == [("s1@supplier.example", subject)]
    assert f"Reference: {rfq}" in mails[0]["body"]
    assert len(mails[0]["attachments"]) == 2  # the supplier's page and the Excel form, as the first sending
    (row,) = _audit(shop, "rfq.resend", rfq)
    assert row[1] == {"suppliers": ["S1"], "mailed": 1}
    # a resend is not a reminder: no reminder is counted for S1
    assert (
        shop.execute(
            text("select reminders_sent from rfq_supplier where rfq_no = :n and supplier_code = 'S1'"),
            {"n": rfq},
        ).scalar_one()
        == 0
    )


def test_resending_is_refused_when_the_rfq_is_not_out_or_has_closed(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, draft, _proposal = _draft_rfq(shop)
    buyer = _buyer(shop)

    with pytest.raises(closing.ClosingError, match="only an RFQ that is out") as err:
        closing.resend(shop, draft, buyer, today=TODAY)
    assert err.value.status == 409
    shop.rollback()

    _, rfq = _sent_rfq(shop, outbox, no="R-OUT")
    with pytest.raises(closing.ClosingError, match="closed on 13 Nov 2026") as err:
        closing.resend(shop, rfq, buyer, today=date(2026, 11, 14))
    assert err.value.status == 409
    shop.rollback()


def test_resending_when_every_supplier_has_replied_sends_nothing(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    for code in ("S1", "S2", "S3"):
        _quote(shop, rfq, code, "190")
    before = len(outbox.sent)

    assert closing.resend(shop, rfq, _buyer(shop), today=TODAY) == {
        "mailed": 0,
        "suppliers": [],
    }
    assert len(outbox.sent) == before


def test_a_supplier_that_wrote_back_is_not_waiting_so_resend_is_not_offered_and_mails_nobody(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an RFQ out where S1 and S2 quoted, and S3 has not quoted but wrote back by email
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S1", "200")
    _quote(shop, rfq, "S2", "190")
    shop.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, body_text, linked_type, "
            "linked_id) values ('<s3-reply@x.example>', 'in', 'Sales <s3@supplier.example>', 'buyer@x.example', "
            "'Re: RFQ', 'We will quote', 'rfq', :n)"
        ),
        {"n": rfq},
    )
    shop.commit()
    buyer = _buyer(shop)
    before = len(outbox.sent)

    # then nobody is left who has not replied: the page offers no Resend, and a resend mails nobody
    assert closing.not_replied(shop, rfq) == []
    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(shop.info["slug"], buyer, "Buyer")).json()
    assert page["can_resend"] is False
    assert closing.resend(shop, rfq, buyer, today=TODAY) == {"mailed": 0, "suppliers": []}
    assert len(outbox.sent) == before


def test_the_resend_button_follows_the_same_suppliers_the_resend_mails(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an RFQ out where only S1 has not replied
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S2", "190")
    _quote(shop, rfq, "S3", "195")
    buyer = _buyer(shop)

    # then the page offers Resend, and the resend mails exactly that supplier
    page = client.get(f"/api/rfqs/{rfq}", headers=_headers(shop.info["slug"], buyer, "Buyer")).json()
    assert page["can_resend"] is True and closing.not_replied(shop, rfq) == ["S1"]
    assert closing.resend(shop, rfq, buyer, today=TODAY)["suppliers"] == ["S1"]


# ---- cancelling -----------------------------------------------------------------------------------------------------


def test_cancelling_an_out_rfq_tells_the_suppliers_and_frees_its_lines(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    request, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S2", "190")
    before = len(outbox.sent)

    got = service.cancel_rfq(shop, rfq, sod.user(_buyer(shop)), "the requirement moved to next quarter")

    assert got == {"status": "cancelled", "mailed": 3, "suppliers": ["S1", "S2", "S3"]}
    mails = outbox.sent[before:]
    assert sorted(m["to"] for m in mails) == [
        "s1@supplier.example",
        "s2@supplier.example",
        "s3@supplier.example",
    ]
    assert {m["subject"] for m in mails} == {f"Request for quotation {rfq} cancelled"}
    assert all("will not be placing an order against it" in m["body"] for m in mails)
    assert all("moved to next quarter" not in m["body"] for m in mails)  # the buyer's reason stays internal
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "cancelled"
    # the request line is open again with no decision; the contract line is untouched
    assert shop.execute(text("select count(*) from sourcing_decision where rfq_no = :n"), {"n": rfq}).scalar_one() == 0
    lines = shop.execute(
        text("select line_no, status from request_line where request_no = :n order by line_no"),
        {"n": request},
    ).all()
    assert lines == [(1, "sourcing"), (2, "open")]
    (row,) = _audit(shop, "rfq.cancel", rfq)
    assert row[0] == {"status": "sent"} and row[2] == "the requirement moved to next quarter"
    assert row[1]["mailed"] == 3 and row[1]["lines_freed"] == 1

    with pytest.raises(service.SourcingError, match="no longer be cancelled"):
        service.cancel_rfq(shop, rfq, sod.user(_buyer(shop)), "again")
    shop.rollback()


def test_cancelling_needs_a_reason_and_a_draft_withdraws_its_sending(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    with pytest.raises(service.SourcingError, match="a reason is needed"):
        service.cancel_rfq(shop, rfq, sod.user(_buyer(shop)), "  ")
    shop.rollback()
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"

    _no, draft, proposal = _draft_rfq(shop, no="R-DRAFT")
    before = len(outbox.sent)
    got = service.cancel_rfq(shop, draft, sod.user(_buyer(shop)), "bought on contract instead")

    assert got == {"status": "cancelled", "mailed": 0, "suppliers": []}
    assert len(outbox.sent) == before  # nobody was sent the draft, so nobody is told
    assert shop.execute(text("select status from proposal where id = :i"), {"i": proposal}).scalar_one() == "expired"


def test_cancelling_audits_each_freed_line_with_its_route_and_withdraws_its_pending_proposals(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a draft RFQ whose line the buyer asked to buy directly instead (a proposal waiting for the purchase manager)
    request, draft, sending = _draft_rfq(shop, no="R-FREE")
    buyer = sod.user(_buyer(shop))
    decision = shop.execute(
        text("select route, method, route_rule from sourcing_decision where rfq_no = :n"), {"n": draft}
    ).one()
    asked = service.change_route(
        shop, shop.info["slug"], request, 1, "direct", buyer, reason="one supplier has it in stock", as_of=TODAY,
        supplier_code="S1", price=Decimal("100"),
    )  # fmt: skip
    assert asked["status"] == "proposed"

    # when the RFQ is cancelled
    service.cancel_rfq(shop, draft, buyer, "not needed any more")

    # then the line's proposal and the sending proposal are withdrawn, in the same commit as the cancel
    shop.rollback()
    states = dict(
        shop.execute(
            text("select id, status from proposal where id = any(:i)"), {"i": [asked["proposal_id"], sending]}
        ).all()
    )
    assert states == {asked["proposal_id"]: "expired", sending: "expired"}
    # and the freed line is audited with the route and the rule version it had, before its decision was removed
    (freed,) = shop.execute(
        text(
            "select before, after, reason, rule_version from audit_event where action = 'sourcing.line_freed' "
            "and entity = 'request' and entity_id = :e"
        ),
        {"e": f"{request}/1"},
    ).all()
    assert freed[0]["route"] == decision[0] and freed[0]["method"] == decision[1]
    assert freed[0]["route_rule"] == decision[2] and freed[3] == decision[2] and freed[0]["rfq"] == draft
    assert freed[1] == {"status": "open"} and freed[2] == "not needed any more"
    assert (
        shop.execute(text("select count(*) from sourcing_decision where rfq_no = :n"), {"n": draft}).scalar_one() == 0
    )


def test_an_awarded_rfq_cannot_be_cancelled(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), as_of=TODAY)

    with pytest.raises(service.SourcingError, match="no longer be cancelled"):
        service.cancel_rfq(shop, rfq, sod.user(_buyer(shop)), "changed our minds")
    shop.rollback()
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "awarded"


def test_an_rfq_with_one_line_awarded_cannot_be_cancelled(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1"), ("B", "5", None, "C1")])
    _quote(shop, rfq, "S1", "200")
    _quote(shop, rfq, "S2", "190")
    quotes.award(shop, rfq, {1: "S2"}, sod.user(7), as_of=TODAY)  # line 2 still out: the RFQ stays sent
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"

    with pytest.raises(service.SourcingError, match="already has an award"):
        service.cancel_rfq(shop, rfq, sod.user(_buyer(shop)), "changed our minds")
    shop.rollback()
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"


# ---- the comparison download ----------------------------------------------------------------------------------------


def test_the_comparison_workbook_is_the_pages_comparison(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)

    empty = openpyxl.load_workbook(io.BytesIO(quotes.comparison_workbook(shop, rfq, TODAY)))
    assert empty.sheetnames == ["Comparison", "Suppliers"]
    assert empty["Comparison"]["A1"].value == f"Comparison for {rfq}"

    _quote(shop, rfq, "S1", "200")
    _quote(shop, rfq, "S2", "190")
    book = openpyxl.load_workbook(io.BytesIO(quotes.comparison_workbook(shop, rfq, TODAY)))
    sheet = book["Comparison"]
    rows = [tuple(cell.value for cell in row) for row in sheet.iter_rows()]
    header = next(row for row in rows if row[0] == "Line")
    compared = {
        row[header.index("Supplier code")]: row[header.index("Compared (Rs)")]
        for row in rows
        if isinstance(row[0], int)
    }
    assert compared == {"S1": pytest.approx(1000), "S2": pytest.approx(950)}

    totals = book["Suppliers"]
    total_rows = [tuple(cell.value for cell in row) for row in totals.iter_rows()]
    assert {row[0] for row in total_rows[1:]} == {"S1", "S2"}
    assert next(row for row in total_rows if row[0] == "S2")[12] == pytest.approx(950)  # compared, as on the page

    # a supplier name that looks like a formula stays text in the download
    shop.execute(text("update supplier set trade_name = '=1+1' where code = 'S1'"))
    shop.commit()
    guarded = openpyxl.load_workbook(io.BytesIO(quotes.comparison_workbook(shop, rfq, TODAY)))
    named = [c for page in guarded for row in page.iter_rows() for c in row if c.value == "=1+1"]
    assert named and all(c.data_type == "s" for c in named)


# ---- over the API, and another company's RFQ is not theirs to download ----------------------------------------------


def _headers(slug: str, user_id: int, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, slug, role)}"}


def test_the_more_actions_over_the_api(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    slug = shop.info["slug"]
    headers = _headers(slug, _buyer(shop), "Buyer")
    _, rfq = _sent_rfq(shop, outbox)

    added = client.post(f"/api/rfqs/{rfq}/add-supplier", json={"supplier_code": "S4"}, headers=headers)
    assert added.status_code == 200 and added.json()["sent"] == 1, added.text
    refused = client.post(f"/api/rfqs/{rfq}/add-supplier", json={"supplier_code": "S4"}, headers=headers)
    assert refused.status_code == 409 and "already invited" in refused.text

    resent = client.post(f"/api/rfqs/{rfq}/resend", json={}, headers=headers)
    assert resent.status_code == 200 and resent.json() == {
        "mailed": 4,
        "suppliers": ["S1", "S2", "S3", "S4"],
    }, resent.text

    assert client.post(f"/api/rfqs/{rfq}/cancel", json={"reason": ""}, headers=headers).status_code == 422
    cancelled = client.post(f"/api/rfqs/{rfq}/cancel", json={"reason": "plan changed"}, headers=headers)
    assert (
        cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled" and cancelled.json()["mailed"] == 4
    )

    download = client.get(f"/api/rfqs/{rfq}/comparison.xlsx", headers=headers)
    assert download.status_code == 200 and download.content[:2] == b"PK"


def test_another_companys_rfq_comparison_download_is_not_found(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    other = "oth" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        foreign = users.create_user(other, f"buyer.{other}@x.example", PASSWORD, "Foreign Buyer", "Buyer")
        headers = _headers(other, foreign, "Buyer")
        assert client.get(f"/api/rfqs/{rfq}/comparison.xlsx", headers=headers).status_code == 404
        assert client.post(f"/api/rfqs/{rfq}/cancel", json={"reason": "x"}, headers=headers).status_code == 404
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "sent"
