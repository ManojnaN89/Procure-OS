"""Approving a purchase order from its email: the approval email when an order's step opens (four links: approve,
reject, send back, open in ProcureOS), the signed links that work once, and deciding by replying in words (approvals/
email_reply.py), only from the approver's address, only while the step waits, only at or below `approval_otp_above`."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from outbox_support import queued_mails
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_email_reply import raw_with_auth
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_po_tiers import _gate, _order, tiers  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.approvals import approval_email, email_reply
from p2p.main import app
from p2p.orders import approval_links
from p2p.platform import emails, routing, tenants, users
from p2p.platform.mailbox import IncomingMail

D = Decimal
client = TestClient(app)


def _po(db: Session, no: str = "R-E1") -> str:
    """200 castings at 650 = 1,30,000.00 + IGST 18% = 1,53,400.00: the purchase manager's band, below the code limit."""
    _gate(db, "propose")
    return _order(db, no, "RM-01", "200", "650")


def _status(db: Session, po: str) -> str:
    db.rollback()
    return str(db.execute(text("select status from po where no = :n"), {"n": po}).scalar_one())


def _approver(db: Session, po: str) -> tuple[str, int]:
    """The address and login of the person the order waits for."""
    db.rollback()
    email = db.execute(
        text(
            "select lower(u.email) from po_approval_step s join org_user u on u.code = coalesce(s.delegate, s.approver) "
            "join po p on p.no = s.po_no and p.approval_round = s.round where s.po_no = :n and s.status = 'pending'"
        ),
        {"n": po},
    ).scalar_one()
    user_id = users.user_id_by_email(db.info["slug"], str(email))
    assert user_id is not None
    return str(email), user_id


def _mail(db: Session, po: str) -> dict[str, Any]:
    """The approval email for the order, as it will go out."""
    (mail,) = [m for m in queued_mails(db) if f"purchase order {po}" in m["subject"]]
    return mail


def _links(body: str) -> dict[str, str]:
    return {
        a: next(ln for ln in body.splitlines() if f"?do={a}" in ln).split()[-1] for a in ("approve", "reject", "return")
    }


def _token(db: Session, po: str) -> str:
    return _links(_mail(db, po)["body"])["approve"].split("/approve-order/")[1].split("?")[0]


def _code(box: Outbox) -> str:
    return str(box.sent[-1]["body"].split("code is ")[1][:6])


def _reply(db: Session, po: str, body: str, sender: str | None = None, *, into: Session | None = None) -> str:
    """The approver (or `sender`) answers the approval email; `into` stores it in another company's database."""
    db.rollback()
    message_id, to, reply_to = db.execute(
        text(
            "select message_id, to_addr, reply_to from email_message where direction = 'out' and linked_type = 'approval' "
            "and subject like :s order by id limit 1"
        ),
        {"s": f"%{po}%"},
    ).one()
    target = into or db
    incoming = IncomingMail(
        message_id=f"<{uuid.uuid4().hex}@mail.example>", in_reply_to=message_id, from_addr=f"Someone <{sender or to}>",
        to_addrs=[reply_to], subject=f"Re: Approve purchase order {po}", body=body, sent_at=None,
        raw=raw_with_auth(target, "pass"),  # type: ignore[arg-type]
    )  # fmt: skip
    email_id = emails.ingest(target, target.info["slug"], incoming)
    assert email_id is not None
    return email_reply.handle(target, target.info["slug"], email_id)


def _last_answer(box: Outbox, to: str) -> str:
    return str([m for m in box.sent if m["to"] == to][-1]["body"])


def _replies(db: Session, po: str) -> list[dict[str, Any]]:
    db.rollback()
    return [
        dict(r)
        for r in db.execute(
            text("select after from audit_event where action = 'approval.email_reply' and entity_id = :n order by id"),
            {"n": po},
        ).scalars()
    ]


def _limit(db: Session, value: str) -> None:
    db.execute(
        text(
            "insert into org_setting (key, value) values ('approval_otp_above', :v) "
            "on conflict (key) do update set value = excluded.value"
        ),
        {"v": value},
    )
    db.commit()


# ---- the email ------------------------------------------------------------------------------------------------


def test_when_an_order_step_opens_the_approver_gets_one_email_with_four_links_and_a_reply_address(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers)
    to, _ = _approver(tiers, po)

    mail = _mail(tiers, po)

    assert mail["to"].lower() == to and mail["subject"] == f"Approve purchase order {po} (₹ 1,53,400.00)"
    body, html = mail["body"], mail["html"]
    for part in ("Supplier:", "Total with GST: ₹ 1,53,400.00 (1 line)", "Why you:", "PO-02 v1", "Lines:"):
        assert part in body
    links = _links(body)
    tokens = {u.split("/approve-order/")[1].split("?")[0] for u in links.values()}
    assert len(tokens) == 1 and approval_links.read(tokens.pop()).po_no == po
    assert f"/#/purchase-orders/{po}" in body and approval_email.REPLY_NOTE in body
    for label in (">Approve<", ">Send back<", ">Reject<", ">Open in ProcureOS<"):
        assert label in html
    tiers.rollback()
    reply_to = tiers.execute(
        text("select reply_to from email_message where linked_type = 'approval' and subject like :s"), {"s": f"%{po}%"}
    ).scalar_one()
    assert str(reply_to).startswith(f"approval+po.{po}.1.1.1+")
    sent = tiers.execute(
        text("select after from audit_event where action = 'po.approval_email' and entity_id = :n"), {"n": po}
    ).scalar_one()
    assert sent["kind"] == "new" and "/approve-order/" not in str(sent)  # the link is never stored


def test_the_approve_link_needs_a_code_approves_once_and_then_is_refused(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E2")
    token = _token(tiers, po)
    assert client.get(f"/approve-order/{token}").status_code == 200  # opening it decides nothing
    assert _status(tiers, po) == "submitted"
    assert client.post(f"/approve-order/{token}", data={"action": "approve"}).status_code == 409  # no code
    assert client.post(f"/approve-order/{token}/code?do=approve").status_code == 200

    done = client.post(f"/approve-order/{token}", data={"action": "approve", "code": _code(outbox)})

    assert done.status_code == 200 and "Approved" in done.text
    assert _status(tiers, po) in ("approved", "sent")
    after = tiers.execute(
        text("select after from audit_event where action = 'po.approve' and entity_id = :n"), {"n": po}
    ).scalar_one()
    assert after["via"] == "emailed link"
    again = client.post(f"/approve-order/{token}", data={"action": "approve", "code": _code(outbox)})
    assert again.status_code == 409  # the link worked once


def test_the_reject_link_without_a_reason_is_refused_and_with_one_cancels_the_order(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E3")
    token = _token(tiers, po)
    page = client.get(f"/approve-order/{token}?do=reject")
    assert page.status_code == 200 and "required" in page.text and ">Approve<" not in page.text
    client.post(f"/approve-order/{token}/code?do=reject")
    code = _code(outbox)

    assert client.post(f"/approve-order/{token}", data={"action": "reject", "code": code}).status_code == 409
    assert _status(tiers, po) == "submitted"
    done = client.post(f"/approve-order/{token}", data={"action": "reject", "reason": "Too dear", "code": code})

    assert done.status_code == 200 and "Rejected" in done.text
    assert _status(tiers, po) == "cancelled"


def test_the_send_back_link_returns_the_order_to_the_buyer_as_a_draft(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E4")
    token = _token(tiers, po)
    client.post(f"/approve-order/{token}/code?do=return")

    done = client.post(
        f"/approve-order/{token}", data={"action": "return", "reason": "Split it", "code": _code(outbox)}
    )

    assert done.status_code == 200 and "Sent back" in done.text
    assert _status(tiers, po) == "draft"
    row = tiers.execute(
        text("select after, reason from audit_event where action = 'po.return' and entity_id = :n"), {"n": po}
    ).one()
    assert row[0]["via"] == "emailed link" and row[1] == "Split it"


# ---- replying ------------------------------------------------------------------------------------------------


def test_a_reply_approved_from_the_approver_approves_and_the_order_shows_it(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E5")
    to, _ = _approver(tiers, po)

    outcome = _reply(tiers, po, "Approved\n\nThanks\n\nOn Thu, 3 Dec 2026 someone wrote:\n> Reject")

    assert outcome == "decided" and _status(tiers, po) in ("approved", "sent")
    comment = tiers.execute(
        text("select comment from po_approval_step where po_no = :n and status = 'approved'"), {"n": po}
    ).scalar_one()
    assert comment == "Approved by email reply"
    after = tiers.execute(
        text("select after from audit_event where action = 'po.approve' and entity_id = :n"), {"n": po}
    ).scalar_one()
    assert after["via"] == "email reply"
    assert _replies(tiers, po)[-1]["outcome"] == "decided"
    assert "Approved" in _last_answer(outbox, to)


def test_a_reply_from_another_address_changes_nothing_and_is_recorded(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E6")

    outcome = _reply(tiers, po, "Approve", sender="intruder@elsewhere.example")

    assert outcome == "not_the_approver" and _status(tiers, po) == "submitted"
    assert _replies(tiers, po)[-1] == {
        "outcome": "not_the_approver", "from": "intruder@elsewhere.example", "email": _replies(tiers, po)[-1]["email"],
    }  # fmt: skip
    assert not [m for m in outbox.sent if m["to"] == "intruder@elsewhere.example"]


@pytest.mark.parametrize(
    ("limit", "outcome", "status"), [("153400.00", "decided", "approved"), ("153399.99", "needs_code", "submitted")]
)
def test_a_reply_at_the_code_limit_is_accepted_and_one_paisa_above_it_is_not(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
    limit: str,
    outcome: str,
    status: str,
) -> None:
    _logins(tiers)
    _limit(tiers, limit)
    po = _po(tiers, f"R-E7{limit[-1]}")
    to, _ = _approver(tiers, po)

    assert _reply(tiers, po, "OK") == outcome

    assert _status(tiers, po) in ((status, "sent") if status == "approved" else (status,))
    if outcome == "needs_code":
        assert "Please use the Approve button: this amount needs a one-time code" in _last_answer(outbox, to)


def test_reject_with_no_reason_asks_for_one_and_with_a_reason_cancels(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E8")
    to, _ = _approver(tiers, po)

    assert _reply(tiers, po, "Reject\n\nRegards") == "needs_reason"
    assert _status(tiers, po) == "submitted" and "Please give a reason" in _last_answer(outbox, to)
    assert _reply(tiers, po, "Reject: the price is too high") == "decided"

    assert _status(tiers, po) == "cancelled"
    reason = tiers.execute(
        text("select reason from audit_event where action = 'po.reject' and entity_id = :n"), {"n": po}
    ).scalar_one()
    assert reason == "the price is too high (by email reply)"


def test_a_reply_to_a_step_already_decided_says_so_and_an_unclear_one_asks_again(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-E9")
    to, _ = _approver(tiers, po)

    assert _reply(tiers, po, "Can we talk about this?") == "unclear"
    assert "I could not read a decision" in _last_answer(outbox, to)
    assert _reply(tiers, po, "Send back - split by month") == "decided"
    assert _status(tiers, po) == "draft"

    assert _reply(tiers, po, "Approve") == "already_decided"
    assert _status(tiers, po) == "draft" and "no longer waiting" in _last_answer(outbox, to)


def test_a_reply_stored_in_another_company_touches_neither(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-EA")
    other = "b" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as b:
            b.info["slug"] = other
            assert _reply(tiers, po, "Approve", into=b) == "not_an_approval_reply"  # neither the thread nor the address
            assert b.execute(text("select linked_type from email_message where direction = 'in'")).scalar() is None
        assert _status(tiers, po) == "submitted"
    finally:
        routing.clear_engine_cache()


def test_the_approval_email_can_be_sent_again_for_an_order_already_waiting(
    tiers: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    _logins(tiers)
    po = _po(tiers, "R-EB")
    to, _ = _approver(tiers, po)

    assert approval_email.resend(tiers, tiers.info["slug"], po).lower() == to

    (again,) = [m for m in outbox.sent if m["subject"].startswith(f"Reminder: purchase order {po}")]
    assert again["to"].lower() == to and "/approve-order/" in again["body"]
    with pytest.raises(approval_email.ResendError):
        approval_email.resend(tiers, tiers.info["slug"], "PO-NONE")


# ---- reading the reply ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "action", "reason"),
    [
        ("Approve", "approve", ""),
        ("approved.", "approve", ""),
        ("OK thanks", "approve", "thanks"),
        ("Yes", "approve", ""),
        ("\n\nYes\n> Reject it", "approve", ""),
        ("Reject: price too high", "reject", "price too high"),
        ("Rejected\nWrong supplier\n\nRegards", "reject", "Wrong supplier"),
        ("Reject", "reject", ""),
        ("Send back - split by month", "return", "split by month"),
        ("Return, wrong quantity", "return", "wrong quantity"),
        ("Not approved", None, ""),
        ("Yes, but send it back", None, ""),
        ("OK not now", None, ""),
        ("> Approve\nOn Mon someone wrote:", None, ""),
        ("", None, ""),
    ],
)
def test_the_decision_is_read_from_the_first_words_above_the_quoted_text(
    body: str, action: str | None, reason: str
) -> None:
    assert email_reply.read_decision(body) == email_reply.Decision(action, reason)


def test_a_step_reference_survives_the_reply_address_and_a_bad_one_reads_as_nothing() -> None:
    ref = email_reply.ref_of("po", "PO-VAD-2627-00002", 1, 2, 3)
    assert ref == "po.PO-VAD-2627-00002.1.2.3"
    assert email_reply.parse_ref(ref) == email_reply.Ref("po", "PO-VAD-2627-00002", 1, 2, 3)
    assert email_reply.parse_ref("request.REQ-1.1.1") == email_reply.Ref("request", "REQ-1", 1, 1, None)
    for bad in (None, "", "po.PO-1.1.1", "po.PO-1.a.1.1", "rfq.RFQ-1.1.1"):
        assert email_reply.parse_ref(bad) is None
