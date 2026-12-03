"""Deciding a purchase request by replying to its approval email (approvals/email_reply.py): the request side of the
reply reader. The order side, the limit and the refusals are in test_po_email_approvals.py."""

import uuid
from typing import Any

from outbox_support import queued_mails
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import Logins, _audit, _row, db, logins  # noqa: F401 - fixtures
from test_email_approvals import _gasket, _step, outbox  # noqa: F401 - fixtures

from p2p.approvals import approval_email, email_reply
from p2p.platform import emails
from p2p.platform.mailbox import IncomingMail


def _reply(db: Session, no: str, body: str) -> str:
    db.rollback()
    message_id, to, reply_to = db.execute(
        text(
            "select message_id, to_addr, reply_to from email_message where direction = 'out' and linked_type = 'approval' "
            "and subject like :s order by id limit 1"
        ),
        {"s": f"%{no}%"},
    ).one()
    incoming = IncomingMail(
        message_id=f"<{uuid.uuid4().hex}@mail.example>", in_reply_to=message_id, from_addr=to, to_addrs=["someone@x.example"],
        subject=f"Re: Approve request {no}", body=body, sent_at=None, raw=b"raw",  # type: ignore[arg-type]
    )  # fmt: skip
    email_id = emails.ingest(db, db.info["slug"], incoming)  # linked by its thread alone
    assert email_id is not None
    return email_reply.handle(db, db.info["slug"], email_id)


def test_the_request_approval_email_names_its_step_in_the_reply_address_and_says_a_reply_works(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y1", "20000.00")

    (mail,) = [m for m in queued_mails(db) if no in m["subject"]]

    assert approval_email.REPLY_NOTE in mail["body"] and approval_email.REPLY_NOTE in mail["html"]
    reply_to = db.execute(
        text("select reply_to from email_message where linked_type = 'approval' and subject like :s"), {"s": f"%{no}%"}
    ).scalar_one()
    assert str(reply_to).startswith(f"approval+request.{no}.1.1+")


def test_a_reply_approved_from_the_approver_approves_the_request(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y2", "20000.00")

    assert _reply(db, no, "Approved") == "decided"

    assert _row(db, no)["status"] == "approved"
    (row,) = _audit(db, "request.approve", no)
    assert row["after"]["via"] == "email reply"
    comment = db.execute(
        text("select comment from approval_step where request_no = :n and status = 'approved'"), {"n": no}
    ).scalar_one()
    assert comment == "Approved by email reply"


def test_a_reply_send_back_with_a_reason_returns_the_request(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y3", "20000.00")

    assert _reply(db, no, "Send back: wrong gasket size") == "decided"

    assert _row(db, no)["status"] == "returned"
    (row,) = _audit(db, "request.return", no)
    assert row["reason"] == "wrong gasket size (by email reply)" and row["after"]["via"] == "email reply"
