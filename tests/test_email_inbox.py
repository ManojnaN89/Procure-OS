"""The employee inbox scopes mail, codes and attachments to their recipients."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import email_links
from p2p.config import get_settings
from p2p.main import app
from p2p.platform import mail, otp, outbox, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PATH = "/api/emails"
NOW = datetime(2026, 11, 6, 8, tzinfo=UTC)


def _make_company(slug: str) -> None:
    assert tenants.create_tenant(slug, load_reference=False).ok
    with tenants.control_engine().begin() as control:
        control.execute(text("update tenant set state = 'live' where slug = :s"), {"s": slug})


def _person(slug: str, address: str, role: str) -> tuple[int, dict[str, str]]:
    uid = users.create_user(slug, address, "A synthetic password", role, role)
    return uid, {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def _message_id(db: Session, wire_id: str) -> int:
    return int(db.execute(text("select id from email_message where message_id = :m"), {"m": wire_id}).scalar_one())


def test_people_only_get_their_own_sent_mail_and_codes(
    control_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Given two staff members in one tenant and a third person in another
    sent: dict[str, str] = {}

    def smtp(to: str, subject: str, body: str, **kwargs: Any) -> str:
        sent[subject] = body
        return str(kwargs["message_id"])

    monkeypatch.setattr(mail, "send_email", smtp)
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path))
    get_settings.cache_clear()
    slug, other_slug = ("mail" + uuid4().hex[:8] for _ in range(2))
    try:
        _make_company(slug)
        _make_company(other_slug)
        mine = f"first@{slug}.example"
        coworker = f"second@{slug}.example"
        overseas = f"person@{other_slug}.example"
        uid, headers = _person(slug, mine, "Requester")
        _, colleague = _person(slug, coworker, "Buyer")
        _, foreign = _person(other_slug, overseas, "Requester")
        link = f"https://app.example/approve/{email_links.make(slug, 'REQ-1', 1, 1, uid)}"

        # When the outbox sends a private message and a message addressed to both staff members
        with Session(routing.engine_for(slug)) as db:
            other = outbox.queue_email(db, to=coworker, subject="Colleague only", body="A separate request.")
            private = outbox.queue_email(
                db, to=mine, subject="Approval needed", body="Please review the request.",
                secret=f"\n\n{link}", linked_type="request", linked_ref="REQ-1",
                attachments=[("review.txt", "text/plain", b"Synthetic review")],
            )  # fmt: skip
            shared = outbox.queue_email(
                db, to=f"Requester <{mine.upper()}>, {coworker}", subject="Shared reminder", body="A reminder."
            )
            db.commit()
            assert client.get(PATH, headers=headers).json()["items"] == []
            for i, message in enumerate((other, private, shared)):
                assert outbox.deliver(db, message, now=NOW + timedelta(minutes=i)) == "sent"
            private_id = _message_id(db, private)
            other_id = _message_id(db, other)
            shared_id = _message_id(db, shared)
            otp.OneTimeCodes("approval").issue(
                db, "REQ-1", uid, subject="Approval code", now=NOW + timedelta(minutes=3)
            )
            code_mail = db.execute(
                text("select id, body_text, inbox_body from email_message where subject = 'Approval code'")
            ).one()
            audit_data = db.execute(text("select after from audit_event")).scalars().all()
        with Session(routing.engine_for(other_slug)) as db:
            message = outbox.queue_email(db, to=overseas, subject="Other tenant only", body="Private to this tenant.")
            db.commit()
            assert outbox.deliver(db, message, now=NOW) == "sent"

        # Then the inbox pages newest first, with scoped search and a private read flag for each recipient
        first = client.get(PATH, headers=headers, params={"limit": 2}).json()
        assert [item["id"] for item in first["items"]] == [code_mail.id, shared_id]
        assert all(item["unread"] for item in first["items"])
        second = client.get(PATH, headers=headers, params={"before_id": first["next_before_id"]}).json()
        assert [item["id"] for item in second["items"]] == [private_id]
        results = client.post(f"{PATH}/search", headers=headers, json={"q": "req-1"}).json()
        assert [item["id"] for item in results["items"]] == [code_mail.id, private_id]
        assert client.post(f"{PATH}/{shared_id}/read", headers=headers).status_code == 204
        assert client.post(f"{PATH}/{shared_id}/read", headers=headers).status_code == 204
        assert client.get(PATH, headers=headers).json()["items"][1]["unread"] is False
        assert client.get(PATH, headers=colleague).json()["items"][0]["unread"] is True
        assert client.get(f"{PATH}/{shared_id}", headers=headers).json()["unread"] is False
        assert client.get(f"{PATH}/{shared_id}", headers=colleague).json()["unread"] is True
        with Session(routing.engine_for(slug)) as db:
            assert db.execute(text("select count(*) from audit_event where action = 'email.read'")).scalar_one() == 1

        # The signed link and attachment survive sending, and only their owner can retrieve them
        message_path = f"{PATH}/{private_id}"
        detail = client.get(message_path, headers=headers)
        assert detail.headers["cache-control"] == "no-store"
        assert detail.json()["body_text"] == sent["Approval needed"]
        assert link in detail.json()["body_text"] and link in detail.json()["body_html"]
        assert detail.json()["linked_id"] == "REQ-1"
        (document,) = detail.json()["attachments"]
        attachment = f"{message_path}/attachments/{document['id']}"
        assert client.get(attachment, headers=headers, params={"preview": True}).content == b"Synthetic review"
        assert client.get(attachment, headers=colleague).status_code == 404
        assert client.get(f"/api/files/{document['id']}", headers=colleague).status_code == 404
        assert client.get(message_path, headers=colleague).status_code == 404
        assert client.get(message_path, headers=foreign).status_code == 404
        assert client.get(f"{PATH}/{other_id}", headers=headers).status_code == 404
        assert [item["subject"] for item in client.get(PATH, headers=foreign).json()["items"]] == ["Other tenant only"]
        assert client.get(PATH).status_code == 401

        # The code is present only in the recipient's opened email and the transport's copy
        code_path = f"{PATH}/{code_mail.id}"
        assert client.get(code_path, headers=headers).json()["body_text"] == sent["Approval code"]
        assert client.get(code_path, headers=colleague).status_code == 404
        assert code_mail.body_text is None and "Your one-time code is" not in code_mail.inbox_body
        assert sent["Approval code"] not in caplog.text
        assert "Your one-time code is" not in json.dumps(audit_data)
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("authenticated", [False, True], ids=["mailpit", "gmail"])
def test_smtp_uses_the_same_message_with_or_without_authentication(
    monkeypatch: pytest.MonkeyPatch, authenticated: bool
) -> None:
    # Given the local SMTP transport or an authenticated Gmail transport
    settings = SimpleNamespace(
        smtp_host="smtp.gmail.com" if authenticated else "127.0.0.1",
        smtp_port=587 if authenticated else 1025,
        smtp_user="sender@company.example" if authenticated else "",
        smtp_password="synthetic-password" if authenticated else "",
        smtp_sender="",
        smtp_starttls=authenticated,
    )
    connection = MagicMock()
    transport = connection.return_value.__enter__.return_value
    monkeypatch.setattr(mail, "get_settings", lambda: settings)
    monkeypatch.setattr(mail.smtplib, "SMTP", connection)

    # When the platform sends both body formats
    mail.send_email(
        "recipient@company.example", "Test email", "Plain", html="<p>HTML</p>", message_id="<test@app.example>"
    )

    # Then Gmail upgrades to TLS before authenticating; the message is the same in both modes
    connection.assert_called_once_with(settings.smtp_host, settings.smtp_port, timeout=10)
    assert [call[0] for call in transport.method_calls] == (
        ["starttls", "login", "send_message"] if authenticated else ["send_message"]
    )
    message = transport.send_message.call_args.args[0]
    assert message["From"] == (settings.smtp_user or mail.DEFAULT_SENDER)
    assert message["To"] == "recipient@company.example"
    assert message.get_body(("plain",)).get_content().strip() == "Plain"
    assert message.get_body(("html",)).get_content().strip() == "<p>HTML</p>"
