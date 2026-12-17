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

AUTHSERV = "mx.cbcpl.example"  # our own receiving mail server, whose Authentication-Results header is trusted


def raw_with_auth(db: Session, verdict: str | None, server: str = AUTHSERV) -> bytes:
    """A raw mail with `server`'s Authentication-Results saying dmarc=`verdict` (None: no header), and our own server
    named in the setting `mail_authserv_id`, so intake reads the sender check as our mail server would."""
    db.execute(
        text(
            "insert into org_setting (key, value) values ('mail_authserv_id', :v) "
            "on conflict (key) do update set value = excluded.value"
        ),
        {"v": AUTHSERV},
    )
    db.commit()
    header = f"Authentication-Results: {server}; dmarc={verdict} header.from=x.example\r\n" if verdict else ""
    return f"{header}\r\nbody".encode()


def _reply(db: Session, no: str, body: str, *, auth: str | None = "pass", server: str = AUTHSERV) -> str:
    """The approver answers the approval email; `auth` is what our mail server said of the sender (None: nothing)."""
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
        subject=f"Re: Approve request {no}", body=body, sent_at=None, raw=raw_with_auth(db, auth, server),  # type: ignore[arg-type]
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


# ---- the sender check: a From address alone can be forged ------------------------------------------------------


def _answers(outbox: list[dict[str, Any]], db: Session, no: str) -> list[dict[str, Any]]:
    """The answers our reply reader sent to the approver about this request."""
    approver = db.execute(
        text(
            "select to_addr from email_message where direction = 'out' and linked_type = 'approval' "
            "and subject like :s order by id limit 1"
        ),
        {"s": f"%{no}%"},
    ).scalar_one()
    return [m for m in outbox if m["to"] == approver and m["subject"].startswith("Re:")]


def test_a_reply_from_the_approvers_address_whose_pass_comes_from_another_server_changes_nothing(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    # given a reply in the approver's name carrying a header the sender wrote itself (not our mail server's)
    no = _gasket(db, "R-Y4", "20000.00")

    # when it is read
    outcome = _reply(db, no, "Approved", server="mx.forger.example")

    # then it decides nothing, says so, and is recorded with the verdict
    assert outcome == "sender_not_verified"
    assert _row(db, no)["status"] == "submitted" and not _audit(db, "request.approve", no)
    (answer,) = _answers(outbox, db, no)
    assert "could not confirm this reply came from your address" in answer["body"]
    assert "Nothing was changed" in answer["body"]
    (row,) = _audit(db, "approval.email_reply", no)
    assert row["after"]["outcome"] == "sender_not_verified" and row["after"]["verdict"] == "none"


def test_a_reply_with_no_sender_check_gets_an_answer_and_changes_nothing(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y5", "20000.00")

    assert _reply(db, no, "Reject: too dear", auth=None) == "sender_not_verified"

    assert _row(db, no)["status"] == "submitted" and not _audit(db, "request.reject", no)
    (answer,) = _answers(outbox, db, no)
    assert "Use the buttons in the approval email or open the request in ProcureOS" in answer["body"]


def test_a_reply_whose_sender_check_failed_is_only_recorded(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y6", "20000.00")

    assert _reply(db, no, "Approved", auth="fail") == "sender_not_verified"

    assert _row(db, no)["status"] == "submitted" and not _audit(db, "request.approve", no)
    assert not _answers(outbox, db, no)  # a forged sender gets no answer
    (row,) = _audit(db, "approval.email_reply", no)
    assert row["after"]["verdict"] == "fail"


def test_a_reply_whose_sender_passed_our_mail_servers_check_decides(
    db: Session,
    logins: Logins,  # noqa: F811
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    no = _gasket(db, "R-Y7", "20000.00")

    assert _reply(db, no, "OK", auth="pass") == "decided"

    assert _row(db, no)["status"] == "approved"
