"""Supplier portal scenarios against the tenant database and a frozen clock."""

import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.platform import mail, master_api, outbox, routing, supplier_portal_api, supplier_portal_auth, tenants, users
from p2p.platform.tokens import create_access_token

PATH = "/api/supplier-portal"
START = datetime(2026, 11, 6, 11, tzinfo=UTC)
CONTACT = "shop@supplier.example"
PROOF = ("synthetic.pdf", b"%PDF-1.4\nsynthetic proof\n%%EOF", "application/pdf")
QUOTE_TERMS = {"payment_days": 30, "freight_included": True, "warranty_months": 0, "valid_until": "2026-12-10"}
app = FastAPI()
app.include_router(supplier_portal_api.router)
app.include_router(master_api.router)
client = TestClient(app)


@dataclass
class Company:
    slug: str
    db: Session
    buyer: int
    finance: int
    admin: int

    def headers(self, role: str, key: str) -> dict[str, str]:
        identity = getattr(self, role.lower())
        return {"Authorization": "Bearer " + create_access_token(identity, self.slug, role), "Idempotency-Key": key}

    def register(self, supplier: str, *, enabled: bool = True, revision: int | None = None):
        return client.put(
            f"/api/vendors/{supplier}/portal-users",
            headers=self.headers("Buyer", f"{supplier}-{revision}"),
            json={
                "email": CONTACT.upper(),
                "enabled": enabled,
                "expected_revision": revision,
                "reason": "Synthetic contact",
            },
        )


@pytest.fixture
def portal_world(control_db, tmp_path, monkeypatch):
    script = tenants.MIGRATIONS / "tenant"
    config = tenants._config("tenant", "", script)
    heads = ScriptDirectory.from_config(config).get_heads()
    if set(heads) == {"0271", "0277", "0278"}:
        # The worktree intentionally carries independent migration heads. Relink only the fixture copy.
        target = tmp_path / "backend" / "p2p" / "platform" / "migrations" / "tenant"
        shutil.copytree(script, target, ignore=shutil.ignore_patterns("__pycache__"))
        for number, parent in (("0277", "0271"), ("0278", "0277")):
            revision = next((target / "versions").glob(f"{number}_*.py"))
            source = revision.read_text(encoding="utf-8-sig")
            revision.write_text(
                source.replace('down_revision = "0268"', f'down_revision = "{parent}"'), encoding="utf-8"
            )
        script = target
    sent: list[str] = []
    clock = [START]

    def send(address, subject, body, **kwargs):
        if subject == "Supplier portal sign-in":
            sent.append(re.search(r"code is ([0-9]+)", body)[1])
        return "<captured@example.example>"

    monkeypatch.setattr(mail, "send_email", send)
    monkeypatch.setattr(supplier_portal_api, "business_now", lambda: clock[0])
    monkeypatch.setattr(supplier_portal_auth, "business_now", lambda: clock[0])
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    get_settings.cache_clear()
    sessions = []

    def make(label="apex"):
        suffix = uuid4().hex[:8]
        slug = label + suffix
        result = tenants.create_tenant(slug, script_dir=Path(script), load_reference=False)
        assert result.ok, result.error
        with tenants.control_engine().begin() as control:
            control.execute(text("update tenant set state = 'live' where slug = :s"), {"s": slug})
        db = Session(routing.engine_for(slug))
        sessions.append(db)
        identities = [
            users.create_user(slug, f"{role.lower()}-{suffix}@fixture.example", uuid4().hex, role, role)
            for role in ("Buyer", "Finance", "Admin")
        ]
        db.execute(
            text(
                "insert into supplier (code, legal_name, status) values "
                "('A', 'Synthetic supplier', 'active'), ('B', 'Synthetic supplier', 'active')"
            )
        )
        db.execute(
            text(
                "insert into supplier_contact (supplier_code, email, is_primary) "
                "values ('A', :e, true), ('B', :e, true)"
            ),
            {"e": CONTACT},
        )
        db.execute(text("insert into payment_terms (code, name, days) values ('NET30', 'Net 30', 30)"))
        db.commit()
        return Company(slug, db, *identities)

    yield make, clock, sent
    for session in sessions:
        session.close()
    get_settings.cache_clear()


def _credentials(co, supplier="A"):
    return {"company": co.slug, "supplier_code": supplier, "email": f" {CONTACT.upper()} "}


def _issue(co, supplier="A"):
    return client.post(f"{PATH}/auth/code", json=_credentials(co, supplier))


def test_staff_draft_bank_edit_saves_unverified_details_and_live_edit_goes_to_finance(portal_world):
    # Given a draft supplier and a supplier in use with a verified account
    make, _, _ = portal_world
    co = make()
    co.db.execute(text("update supplier set status = 'draft' where code = 'B'"))
    co.db.execute(
        text(
            "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified) "
            "values ('A', 'ABCD', '111122221111', 'ABCD0123456', true)"
        )
    )
    co.db.commit()
    fields = {"account_no": "111122223333", "ifsc": "ABCD0123456"}

    # When staff edit the draft without a reason and retry using the same key
    draft = client.post("/api/vendors/B/bank", json=fields, headers=co.headers("Buyer", "draft"))
    retry = client.post("/api/vendors/B/bank", json=fields, headers=co.headers("Buyer", "draft"))
    assert draft.status_code == retry.status_code == 200
    assert draft.json() == retry.json() == {"changed": True, "proposal": None}
    assert co.db.execute(
        text("select account_no, verified from supplier_bank_account where supplier_code = 'B'")
    ).one() == ("111122223333", False)
    assert (
        co.db.execute(
            text("select count(*) from audit_event where action = 'supplier.bank_change' and entity_id = 'B'")
        ).scalar_one()
        == 1
    )
    co.db.rollback()

    # Then the live edit still needs a reason and leaves the verified account in place pending Finance review
    live = "/api/vendors/A/bank"
    live_headers = co.headers("Buyer", "live")
    assert client.post(live, json=fields, headers=live_headers).status_code == 422
    pending = client.post(
        live, json={**fields, "account_no": "111122224444", "reason": "Bank change requested"}, headers=live_headers
    )
    assert pending.status_code == 200, pending.text
    assert pending.json()["submission"]["status"] == "pending"
    assert co.db.execute(
        text("select account_no, verified from supplier_bank_account where supplier_code = 'A'")
    ).one() == ("111122221111", True)


def _verify(co, code, supplier="A"):
    return client.post(f"{PATH}/auth/verify", json={**_credentials(co, supplier), "code": code})


def _login(co, sent, supplier="A"):
    assert co.register(supplier).status_code == 200
    assert _issue(co, supplier).status_code == 202
    result = _verify(co, sent[-1], supplier)
    assert result.status_code == 200, result.text
    return {"Authorization": "Bearer " + result.json()["token"]}


def test_supplier_messages_are_isolated_even_when_suppliers_share_an_address(portal_world):
    # Given two suppliers sharing an address, another contact of supplier A, and the same supplier codes in Birch
    make, _, sent = portal_world
    apex, birch = make(), make("birch")
    owner = _login(apex, sent)
    owner_code = sent[-1]
    other = _login(apex, sent, "B")
    foreign = _login(birch, sent)
    address = "dispatch@supplier.example"
    apex.db.execute(
        text("insert into supplier_contact (supplier_code, email) values ('A', :address)"), {"address": address}
    )
    apex.db.commit()
    registered = client.put(
        "/api/vendors/A/portal-users",
        headers=apex.headers("Buyer", "dispatch-contact"),
        json={"email": address, "enabled": True, "expected_revision": None, "reason": "Synthetic contact"},
    )
    assert registered.status_code == 200
    credentials = {**_credentials(apex), "email": address}
    assert client.post(f"{PATH}/auth/code", json=credentials).status_code == 202
    session = client.post(f"{PATH}/auth/verify", json={**credentials, "code": sent[-1]})
    assert session.status_code == 200
    colleague = {"Authorization": "Bearer " + session.json()["token"]}

    # When the platform sends mail through the outbox to the different suppliers
    def send(company, supplier, subject, recipient=CONTACT):
        wire_id = outbox.queue_email(
            company.db,
            to=recipient,
            subject=subject,
            body="https://app.example/supplier/signed-example",
            linked_type="po",
            linked_ref="PO-1",
            supplier_code=supplier,
            attachments=[("order.txt", "text/plain", b"Supplier order")],
        )
        company.db.commit()
        assert outbox.deliver(company.db, wire_id, now=START + timedelta(minutes=1)) == "sent"
        company.db.execute(  # a person at the buyer wrote it: only such messages are listed on the portal's Messages
            text(
                "insert into audit_event (actor_type, actor_id, action, entity, entity_id, after) "
                "values ('user', :u, 'po.message_sent', 'po', 'PO-1', cast(:a as jsonb))"
            ),
            {"u": f"user:{company.buyer}", "a": f'{{"message": "{wire_id}"}}'},
        )
        company.db.commit()
        return company.db.execute(
            text("select id from email_message where message_id = :m"), {"m": wire_id}
        ).scalar_one()

    send(apex, "B", "Order for B")
    order = send(apex, "A", "Order for A", address)
    send(birch, "A", "Order in Birch")

    # Then any authenticated contact of A sees A's order (a sign-in code is not a message), and only the recipient opens a code
    path = f"{PATH}/messages"
    rows = client.get(path, headers=owner).json()["items"]
    assert [row["subject"] for row in rows] == ["Order for A"]
    assert [row["subject"] for row in client.get(path, headers=other).json()["items"]] == ["Order for B"]
    assert [row["subject"] for row in client.get(path, headers=foreign).json()["items"]] == ["Order in Birch"]
    signin_id = apex.db.execute(
        text(
            "select e.id from email_message e join email_inbox_recipient r on r.email_id = e.id and r.supplier_code = 'A' "
            "where e.inbox_is_code and r.address = :a order by e.id limit 1"
        ),
        {"a": CONTACT},
    ).scalar_one()
    signin = f"{path}/{signin_id}"
    assert owner_code in client.get(signin, headers=owner).json()["body_text"]
    assert client.get(signin, headers=colleague).status_code == 404
    assert client.get(signin, headers=other).status_code == 404
    assert client.get(f"{path}/{order}", headers=foreign).status_code == 404
    assert client.get(f"{path}/{order}", headers=other).status_code == 404
    detail = client.get(f"{path}/{order}", headers=owner).json()
    assert detail["recipients"] == [address]
    assert "https://app.example/supplier/signed-example" in detail["body_text"]
    file_id = detail["attachments"][0]["id"]
    attachment = f"{path}/{order}/attachments/{file_id}"
    assert client.get(attachment, headers=colleague).content == b"Supplier order"
    assert client.get(attachment, headers=other).status_code == 404
    assert client.post(f"{path}/{order}/read", headers=owner).status_code == 204
    assert client.get(path, headers=owner).json()["items"][0]["unread"] is False
    assert client.get(path, headers=colleague).json()["items"][0]["unread"] is True
    assert client.post(f"{path}/search", headers=owner, json={"q": "Order for B"}).json()["items"] == []


def _invite(co, no, supplier):
    co.db.execute(
        text("insert into rfq (no, status, due_date, sent_at) values (:n, 'sent', :d, :t)"),
        {"n": no, "d": START.date(), "t": START},
    )
    co.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values (:n, :s, :t)"),
        {"n": no, "s": supplier, "t": START},
    )
    co.db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, description, qty, uom) "
            "values (:n, 1, 'REQ-SYNTH', 1, 'Synthetic item', 10, 'EA')"
        ),
        {"n": no},
    )
    co.db.commit()


def test_supplier_membership_scopes_tenant_and_objects_and_revocation_is_immediate(portal_world):
    # Given the same supplier contacts and document references in Apex and Birch
    make, _, sent = portal_world
    apex, birch = make(), make("birch")
    _invite(apex, "RFQ-A", "A")
    _invite(apex, "RFQ-B", "B")
    _invite(birch, "RFQ-B", "A")
    _invite(birch, "RFQ-A", "B")
    a, b = _login(apex, sent), _login(birch, sent)
    other_supplier = _login(apex, sent, "B")
    apex.db.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, "
            "received_on, taxable, total, status) values "
            "('INV-P', 'A', 'SUP-01', 'P', :d, '2026-27', :d, 100, 100, 'part_paid'), "
            "('INV-D', 'A', 'SUP-02', 'D', :d, '2026-27', :d, 100, 100, 'received')"
        ),
        {"d": START.date()},
    )
    apex.db.commit()

    # When both suppliers list their invitations and one guesses the other reference
    assert [r["no"] for r in client.get(f"{PATH}/rfqs", headers=a).json()["items"]] == ["RFQ-A"]
    assert [r["no"] for r in client.get(f"{PATH}/rfqs", headers=b).json()["items"]] == ["RFQ-B"]
    assert client.get(f"{PATH}/rfqs/RFQ-B", headers=a).status_code == 404
    assert client.get(f"{PATH}/rfqs/RFQ-A", headers=other_supplier).status_code == 404
    assert client.get(f"{PATH}/details", headers=apex.headers("Buyer", "employee")).status_code == 401
    assert (
        client.put(
            "/api/vendors/A/portal-users",
            headers=a,
            json={
                "email": CONTACT,
                "enabled": False,
                "expected_revision": 1,
                "reason": "Synthetic attempt",
            },
        ).status_code
        == 401
    )

    # Then payments are projected and revoking the membership invalidates only that company's session
    rows = client.get(f"{PATH}/payments", headers=a).json()["items"]
    assert [(row["invoice_no"], row["status"]) for row in rows] == [("SUP-01", "part_paid")]
    assert apex.register("A", enabled=False, revision=1).status_code == 200
    assert client.get(f"{PATH}/details", headers=a).status_code == 401
    assert client.get(f"{PATH}/details", headers=b).status_code == 200


@pytest.mark.parametrize(("elapsed", "status"), [(599.999, 200), (600, 401)])
def test_code_expiry_is_exclusive_and_success_consumes_the_code(portal_world, elapsed, status):
    # Given a new code
    make, clock, sent = portal_world
    co = make()
    assert co.register("A").status_code == 200
    assert _issue(co).status_code == 202

    # When it is entered on the chosen side of expiry
    clock[0] += timedelta(seconds=elapsed)
    first = _verify(co, sent[-1])

    # Then it has the expected result and cannot be entered again
    assert first.status_code == status
    assert _verify(co, sent[-1]).status_code == 401


def test_resend_window_and_request_limit_have_exclusive_lower_bounds(portal_world):
    # Given a code and an unknown membership that gives the same response
    make, clock, sent = portal_world
    co = make()
    assert co.register("A").status_code == 200
    assert _issue(co).json() == _issue(co, "unknown").json() == {"status": "accepted"}
    assert len(sent) == 1

    # When resending just before, and exactly at, the resend interval
    clock[0] = START + timedelta(seconds=29, milliseconds=999)
    assert _issue(co).status_code == 202 and len(sent) == 1
    clock[0] = START + timedelta(seconds=30)
    assert _issue(co).status_code == 202 and len(sent) == 2

    # Then the fifth request for this email (the unknown supplier's is counted on its own) is throttled until the
    # oldest hit falls out at equality
    assert _issue(co).status_code == 202
    refused = _issue(co)
    assert refused.status_code == 429 and refused.headers["retry-after"] == "570"
    clock[0] = START + timedelta(seconds=600)
    assert _issue(co).status_code == 202


def _issue_for(co, email):
    return client.post(f"{PATH}/auth/code", json={"company": co.slug, "supplier_code": "A", "email": email})


def test_suppliers_behind_one_address_can_each_ask_for_a_code_but_one_email_stays_limited(portal_world):
    # Given four suppliers' staff behind one office address (the test client has a single address)
    make, _, _ = portal_world
    co = make()

    # When each asks for a code, then none of them is blocked by the others
    for n in range(4):
        assert _issue_for(co, f"staff{n}@office.example").status_code == 202

    # And one email is still stopped at its own limit of four requests in the window
    assert [_issue_for(co, "one@office.example").status_code for _ in range(5)] == [202, 202, 202, 202, 429]


def test_one_address_asking_very_often_is_still_stopped_at_ten_times_the_email_limit(portal_world):
    # Given an address that has asked for 40 codes (ten times the limit of four) for 40 different emails
    make, clock, _ = portal_world
    co = make()
    assert supplier_portal_auth.ADDRESS_LIMIT_MULTIPLE == 10
    for n in range(40):
        assert _issue_for(co, f"person{n}@office.example").status_code == 202

    # When it asks again, then the 41st request is refused until the oldest leaves the window
    refused = _issue_for(co, "person40@office.example")
    assert refused.status_code == 429 and refused.headers["retry-after"] == "600"
    clock[0] = START + timedelta(seconds=600)
    assert _issue_for(co, "person40@office.example").status_code == 202


def test_guessing_one_emails_code_is_stopped_at_the_same_count_as_before(portal_world):
    # Given a code for one email: the 12 checks the window allows per email are used up
    make, _, _ = portal_world
    co = make()
    assert co.register("A").status_code == 200 and _issue(co).status_code == 202
    assert [_verify(co, "incorrect").status_code for _ in range(12)] == [401] * 12

    # When the 13th guess is made, then it is refused, though the address (ten times the limit) has room left
    assert _verify(co, "incorrect").status_code == 429


@pytest.mark.parametrize("wrong", [4, 5])
def test_wrong_attempt_ceiling_and_concurrent_use(portal_world, wrong):
    # Given a code and attempts one below or equal to the wrong-attempt ceiling
    make, _, sent = portal_world
    co = make()
    assert co.register("A").status_code == 200 and _issue(co).status_code == 202
    for _ in range(wrong):
        assert _verify(co, "incorrect").status_code == 401

    # When two callers try the correct code at the same time
    with ThreadPoolExecutor(max_workers=2) as pool:
        actual = sorted(pool.map(lambda _: _verify(co, sent[-1]).status_code, range(2)))

    # Then only one session is possible, and no sessions are possible after the ceiling
    assert actual == ([200, 401] if wrong == 4 else [401, 401])


def test_quote_review_canonical_submission_replay_and_cutoff(portal_world):
    # Given two invitations and a supplier-reviewed GST-inclusive offer
    make, clock, sent = portal_world
    co = make()
    _invite(co, "RFQ-A", "A")
    _invite(co, "RFQ-C", "A")
    headers = _login(co, sent)
    lines = [
        {
            "line_no": 1,
            "qty": "10",
            "unit_price": "118.00",
            "gst_rate": "18",
            "currency": "INR",
            "price_includes_gst": True,
            "delivery_on": "2026-11-15",
        }
    ]
    drafts = []
    for rfq in ("RFQ-A", "RFQ-C"):
        answer = client.post(
            f"{PATH}/rfqs/{rfq}/quotes",
            headers={**headers, "Idempotency-Key": rfq},
            json={"rfq_revision": 1, "lines": lines, **QUOTE_TERMS},
        )
        assert answer.status_code == 201, answer.text
        drafts.append(answer.json()["id"])
    assert co.db.execute(text("select count(*) from quote")).scalar_one() == 0
    co.db.rollback()

    # When submitting before the cutoff and repeating the same request
    clock[0] = START.replace(hour=18, minute=29, second=59, microsecond=999000)
    first_path = f"{PATH}/quotes/{drafts[0]}/submit"
    keyed = {**headers, "Idempotency-Key": "submit-offer"}
    first = client.post(first_path, headers=keyed, json={"revision": 1})
    again = client.post(first_path, headers=keyed, json={"revision": 1})

    # Then the original quote is returned and another draft closes at equality
    assert first.status_code == 200, first.text
    assert first.json() == again.json()
    assert first.json()["lines"][0]["unit_price_ex_gst"] == "100.00"
    assert client.post(first_path, headers=keyed, json={"revision": 2}).json()["code"] == "key_reused"
    clock[0] += timedelta(milliseconds=1)
    assert client.post(f"{PATH}/quotes/{drafts[1]}/submit", headers=keyed, json={"revision": 1}).status_code == 409


def test_upload_limit_counts_invalid_attempts_before_the_file_is_parsed(portal_world):
    # Given a signed-in supplier and an invalid document
    make, clock, sent = portal_world
    co = make()
    headers = _login(co, sent)
    form = {"account_no": "111122223333", "ifsc": "ABCD0123456", "proof_type": "bank_letter"}

    # When uploading the wrong signature three times
    for attempt in range(3):
        result = client.post(
            f"{PATH}/details/bank",
            headers={**headers, "Idempotency-Key": str(attempt)},
            data=form,
            files={"file": ("bad.pdf", b"bad")},
        )
        assert result.status_code == 415

    # Then the fourth is limited until the first leaves the window
    assert (
        client.post(
            f"{PATH}/details/bank", headers={**headers, "Idempotency-Key": "fourth"}, data=form, files={"file": PROOF}
        ).status_code
        == 429
    )
    clock[0] += timedelta(seconds=60)
    assert (
        client.post(
            f"{PATH}/details/bank", headers={**headers, "Idempotency-Key": "fourth"}, data=form, files={"file": PROOF}
        ).status_code
        == 201
    )


def test_bank_proof_stays_pending_until_finance_verifies_only_the_current_revision(portal_world):
    # Given a live account and two successive submissions
    make, _, sent = portal_world
    co = make()
    co.db.execute(
        text(
            "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified) "
            "values ('A', 'ABCD', '111122221111', 'ABCD0123456', true)"
        )
    )
    co.db.execute(
        text(
            "insert into payment_run (no, run_date, proposed_by, status, file_text) "
            "values ('RUN-SYNTH', :day, 'fixture', 'file_generated', 'synthetic file')"
        ),
        {"day": START.date()},
    )
    co.db.execute(
        text(
            "insert into payment (no, run_no, supplier_code, amount, bank_account_id) "
            "select 'PAY-SYNTH', 'RUN-SYNTH', 'A', 100, id from supplier_bank_account where supplier_code = 'A'"
        )
    )
    co.db.commit()
    headers = _login(co, sent)
    submitted = []
    for number in ("111122222222", "111122223333"):
        response = client.post(
            f"{PATH}/details/bank",
            headers={**headers, "Idempotency-Key": number[-4:]},
            data={"account_no": number, "ifsc": "ABCD0123456", "proof_type": "bank_letter"},
            files={"file": PROOF},
        )
        assert response.status_code == 201, response.text
        submitted.append(response.json())
    assert client.get(f"{PATH}/details", headers=headers).json()["bank"]["live_masked_account"] == "****1111"
    assert co.db.execute(text("select file_text from payment_run where no = 'RUN-SYNTH'")).scalar_one()
    co.db.rollback()

    # When the buyer, a stale review, and a proof mismatch try to verify
    old, new = [f"/api/vendors/A/bank-submissions/{item['id']}" for item in submitted]
    decision = {
        "revision": submitted[1]["revision"],
        "decision": "verify",
        "method": "bank_letter",
        "confirmed_account_no": "111122223333",
        "reason": "Checked the synthetic bank letter",
    }
    assert client.post(f"{new}/decide", headers=co.headers("Buyer", "buyer"), json=decision).status_code == 403
    assert client.post(f"{new}/decide", headers=co.headers("Admin", "admin"), json=decision).status_code == 403
    assert (
        client.post(
            f"{old}/decide",
            headers=co.headers("Finance", "stale"),
            json={**decision, "revision": submitted[0]["revision"]},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{new}/decide",
            headers=co.headers("Finance", "mistyped"),
            json={**decision, "confirmed_account_no": "111122223334"},
        ).status_code
        == 422
    )

    # Then Finance can retrieve the private proof and promote once, with a masked audit record
    proof = client.get(f"{new}/proof", headers=co.headers("Finance", "read"))
    assert proof.content == PROOF[1] and proof.headers["cache-control"] == "no-store"
    first = client.post(f"{new}/decide", headers=co.headers("Finance", "verify"), json=decision)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "verified"
    assert client.post(f"{new}/decide", headers=co.headers("Finance", "verify"), json=decision).json() == first.json()
    assert client.get(f"{PATH}/details", headers=headers).json()["bank"]["live_masked_account"] == "****3333"
    assert co.db.execute(text("select status, file_text from payment_run where no = 'RUN-SYNTH'")).one() == (
        "cancelled",
        None,
    )
    audit = co.db.execute(
        text("select after from audit_event where action = 'supplier_portal.bank_verified'")
    ).scalar_one()
    assert audit["account"] == "****3333" and audit["supplier"] == "A" and audit["proof"]


def test_document_submission_opens_a_review_and_finance_can_verify_it(portal_world):
    # Given a supplier document and the role-separated Finance user
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)

    # When the supplier submits a cancelled cheque as a supplier document
    response = client.post(
        f"{PATH}/details/documents",
        headers={**headers, "Idempotency-Key": "document"},
        data={"document_type": "cancelled_cheque"},
        files={"file": PROOF},
    )
    assert response.status_code == 201, response.text
    pending = response.json()
    path = f"/api/vendors/A/document-submissions/{pending['id']}"

    # Then Finance reviews the proof and the existing master service verifies it
    assert client.get(path, headers=co.headers("Finance", "read")).json()["proof_path"] == path + "/proof"
    result = client.post(
        path + "/decide",
        headers=co.headers("Finance", "document-review"),
        json={"revision": pending["revision"], "decision": "verify", "reason": "Checked the document"},
    )
    assert result.status_code == 200, result.text
    assert co.db.execute(text("select verified from supplier_document where supplier_code = 'A'")).scalar_one()


@pytest.mark.parametrize(
    ("answer", "status"), [("accept", "accepted"), ("decline", "declined"), ("change", "change_pending")]
)
def test_current_sent_order_answers_reuse_domain_history_and_replay(portal_world, answer, status, monkeypatch):
    # Given the supplier has the current sent version of a synthetic order
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    co.db.execute(text("insert into location (code, name) values ('LOC', 'Synthetic receiving place')"))
    co.db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, version, sent_at) "
            "values ('PO-A', 'A', 'LOC', 'sent', 2, :sent)"
        ),
        {"sent": START},
    )
    co.db.execute(
        text(
            "insert into po_version (po_no, version, made_by, snapshot, sent_at) "
            "values ('PO-A', 2, 'fixture', '{\"lines\": []}', :sent)"
        ),
        {"sent": START},
    )
    co.db.execute(
        text(
            "insert into po_line (po_no, line_no, qty, unit_price, gst_rate, taxable, source, need_by) "
            "values ('PO-A', 1, 10, 100, 18, 1000, 'award', :day)"
        ),
        {"day": START.date()},
    )
    co.db.commit()
    monkeypatch.setattr("p2p.requests.material.after_event", lambda *args, **kwargs: None)

    # When an old version is refused and the current answer is posted twice
    path = f"{PATH}/orders/PO-A/answer"
    body = {
        "po_version": 2,
        "answer": answer,
        "reason": "Synthetic supplier response",
        "changes": ([{"line_no": 1, "field": "unit_price", "value": "101.00"}] if answer == "change" else []),
    }
    if answer == "accept":
        body["acceptance"] = {
            "name": "Synthetic Supplier",
            "designation": "Order Manager",
            "payment_terms": "As agreed",
        }
    assert (
        client.post(path, json={**body, "po_version": 1}, headers={**headers, "Idempotency-Key": "stale"}).status_code
        == 409
    )
    keyed = {**headers, "Idempotency-Key": "answer"}
    first = client.post(path, json=body, headers=keyed)
    second = client.post(path, json=body, headers=keyed)

    # Then both responses identify the same outcome and the audit history has one portal answer
    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    assert first.json()["status"] == status
    assert (first.json()["case_id"] is None) == (answer == "accept")
    assert (
        co.db.execute(
            text("select count(*) from audit_event where action = 'supplier_portal.order_answer'")
        ).scalar_one()
        == 1
    )


def test_future_policy_is_audited_and_is_effective_only_on_its_business_date(portal_world):
    # Given a company starting with the seed portal policy
    make, clock, _ = portal_world
    co = make()
    route = "/api/setup/supplier-portal-policy"
    headers = co.headers("Admin", "policy")
    seed = client.get(route, headers=headers).json()
    tomorrow = START + timedelta(days=1)

    # When an administrator publishes a future version
    payload = {
        **seed["policy"],
        "page_default": 15,
        "expected_revision": seed["revision"],
        "effective_from": tomorrow.date().isoformat(),
        "reason": "Synthetic versioned policy",
    }
    version = client.put(route, json=payload, headers=headers)
    assert version.status_code == 200, version.text

    # Then reads keep today's revision until tomorrow and the change appears in setup history
    assert client.get(route, headers=headers).json() == seed
    clock[0] = tomorrow
    assert client.get(route, headers=headers).json() == version.json()
    assert co.db.execute(text("select count(*) from setup_change where key = 'supplier_portal'")).scalar_one() == 1


def test_erp_owned_payment_uses_the_authorized_imported_status(portal_world, monkeypatch):
    # Given an approved local invoice with an ERP-owned payment status
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    co.db.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, "
            "received_on, taxable, total, status) values "
            "('INV-E', 'A', 'SUP-ERP', 'E', :day, '2026-27', :day, 100, 100, 'approved')"
        ),
        {"day": START.date()},
    )
    co.db.execute(text("insert into field_owner (entity, field, owner) values ('payment_status', 'status', 'erp')"))
    co.db.commit()

    # When the integration has no imported status yet, then the local status is kept private
    assert client.get(f"{PATH}/payments", headers=headers).json() == {"items": [], "next_after_id": None}

    # When Step 5's authorized projection returns a status through its local double
    seen = []

    def imported(db, supplier, invoice):
        seen.append((supplier, invoice))
        return "paid"

    monkeypatch.setattr("p2p.suppliers.portal._erp_payment_status", imported)
    result = client.get(f"{PATH}/payments", headers=headers).json()

    # Then the lookup is scoped to the supplier and its visible invoice
    assert seen == [("A", "SUP-ERP")]
    assert result["items"][0]["status"] == "paid"


def test_erp_payment_observations_show_only_the_suppliers_latest_status(portal_world):
    # Given two suppliers with the same invoice number and ERP-owned payment status.
    make, _, sent = portal_world
    co = make()
    headers = _login(co, sent)
    co.db.execute(
        text("""
            insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy,
                                 received_on, taxable, total, status)
            values ('INV-M', 'A', 'MISSING', 'M', :day, '2026-27', :day, 100, 100, 'paid'),
                   ('INV-A', 'A', 'SHARED', 'A', :day, '2026-27', :day, 100, 100, 'approved'),
                   ('INV-B', 'B', 'SHARED', 'B', :day, '2026-27', :day, 100, 100, 'paid')
        """),
        {"day": START.date()},
    )
    co.db.execute(text("insert into field_owner (entity, field, owner) values ('payment_status', 'status', 'erp')"))
    # When Step 5 observations include a newer reversal and the other supplier's full settlement.
    co.db.execute(
        text("""
            insert into erp_document_observation (external_system, entity, external_key, payload, version_hash, active)
            select 'erp:fixture', 'payment_status', ref,
                   jsonb_build_object('supplier_code', supplier, 'invoice_no', 'SHARED', 'status', status, 'as_of', day),
                   ref, active
            from (values ('a-1', 'A', 'part_paid', '2026-11-04', true),
                         ('a-2', 'A', 'reversed', '2026-11-05', false),
                         ('b-1', 'B', 'paid', '2026-11-06', true)) as observed(ref, supplier, status, day, active)
        """)
    )
    co.db.commit()

    # Then the portal shows the reversal and skips the missing ERP fact even with a one-row page.
    result = client.get(f"{PATH}/payments", headers=headers, params={"limit": 1})
    assert result.status_code == 200, result.text
    assert [(row["invoice_no"], row["status"]) for row in result.json()["items"]] == [("SHARED", "payment_issue")]
    assert result.json()["next_after_id"] is None


def test_rejected_bank_submission_keeps_the_live_account_and_missing_proof_is_refused(portal_world):
    # Given a verified account and an authenticated supplier
    make, _, sent = portal_world
    co = make()
    co.db.execute(
        text(
            "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified) "
            "values ('A', 'ABCD', '111122221111', 'ABCD0123456', true)"
        )
    )
    co.db.commit()
    headers = _login(co, sent)
    data = {"account_no": "111122229999", "ifsc": "ABCD0123456", "proof_type": "bank_letter"}

    # When the supplier omits proof, then the submission is refused
    no_proof = client.post(f"{PATH}/details/bank", headers={**headers, "Idempotency-Key": "missing"}, data=data)
    assert no_proof.status_code == 422

    # When Finance rejects a complete submission
    pending = client.post(
        f"{PATH}/details/bank", headers={**headers, "Idempotency-Key": "rejectable"}, data=data, files={"file": PROOF}
    )
    assert pending.status_code == 201, pending.text
    detail = pending.json()
    bank = client.get(f"{PATH}/details", headers=headers).json()["bank"]
    assert bank["live_masked_account"] == "****1111"
    assert bank["pending"] == {**detail, "ifsc": "ABCD0123456", "masked_account": "****9999"}  # what was sent, masked

    rejection = client.post(
        f"/api/vendors/A/bank-submissions/{detail['id']}/decide",
        headers=co.headers("Finance", "reject"),
        json={"revision": detail["revision"], "decision": "reject", "reason": "The synthetic proof did not match"},
    )

    # The portal retains the decision history, and the verified account remains payable.
    assert rejection.status_code == 200, rejection.text
    latest = {
        "id": detail["id"],
        "kind": "bank",
        "revision": detail["revision"],
        "status": "rejected",
        "submitted_at": detail["submitted_at"],
    }
    assert rejection.json() == latest
    bank = client.get(f"{PATH}/details", headers=headers).json()["bank"]
    assert bank == {"live_masked_account": "****1111", "live_ifsc": "ABCD0123456", "pending": None, "latest": latest}
    assert co.db.execute(
        text("select account_no, verified from supplier_bank_account where supplier_code = 'A'")
    ).one() == ("111122221111", True)
