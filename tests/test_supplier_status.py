"""A supplier's status. Activating a new supplier is the purchase manager's own step (D61), only with its documents good;
blocking, unblocking and putting it back under review stay proposals: asked by one person, approved by another."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture

from p2p.main import app
from p2p.platform import permissions, proposals, users
from p2p.platform.sod import user

client = TestClient(app)


def _people(db: Session) -> tuple[dict[str, str], dict[str, str], int, int]:
    slug, sfx = db.info["slug"], db.info["sfx"]
    buyer = users.create_user(slug, f"buyer{sfx}@x.example", PASSWORD, "A Buyer", "Buyer")
    boss = users.create_user(slug, f"boss{sfx}@x.example", PASSWORD, "A Boss", "Approver")
    other = users.create_user(slug, f"req{sfx}@x.example", PASSWORD, "A Requester", "Requester")
    return _headers(slug, buyer, "Buyer"), _headers(slug, other, "Requester"), buyer, boss


def _purchase_manager(db: Session) -> tuple[dict[str, str], int]:
    """An approver who is the company's purchase manager in the organisation's own table."""
    slug, sfx = db.info["slug"], db.info["sfx"]
    email = f"pm{sfx}@x.example"
    uid = users.create_user(slug, email, PASSWORD, "Purchase Manager", "Approver")
    db.execute(
        text(
            "insert into org_user (code, name, designation, email, active) "
            "values ('PM1', 'Pooja Manager', 'Purchase Manager', :e, true)"
        ),
        {"e": email},
    )
    db.execute(text("update supplier set identity_checked_at = now() where code = 'S6'"))
    db.commit()
    return _headers(slug, uid, "Approver"), uid


def _status(db: Session, code: str = "S6") -> str:
    db.expire_all()
    return str(db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar_one())


def test_the_purchase_manager_activates_a_new_supplier_in_one_step(db: Session) -> None:  # noqa: F811
    pm, pm_id = _purchase_manager(db)  # S6 is a draft supplier with its PAN and bank proof on file

    r = client.post("/api/vendors/S6/status", json={"to": "active", "reason": "Onboarding complete"}, headers=pm)

    assert r.status_code == 200 and r.json() == {"supplier_code": "S6", "status": "active"}
    assert _status(db) == "active"
    row = db.execute(text("select from_status, to_status, reason, by_user from supplier_status_history")).one()
    assert row == ("draft", "active", "Onboarding complete", str(pm_id))
    assert db.execute(text("select count(*) from proposal")).scalar_one() == 0
    assert (
        db.execute(text("select count(*) from audit_event where action = 'supplier.status_change'")).scalar_one() == 1
    )


def test_a_buyer_or_another_approver_cannot_activate_and_nothing_waits(db: Session) -> None:  # noqa: F811
    buyer, requester, _, boss = _people(db)
    boss_h = _headers(db.info["slug"], boss, "Approver")

    by_buyer = client.post("/api/vendors/S6/status", json={"to": "active", "reason": "x"}, headers=buyer)
    by_boss = client.post("/api/vendors/S6/status", json={"to": "active", "reason": "x"}, headers=boss_h)

    assert (by_buyer.status_code, by_boss.status_code) == (403, 403)
    assert "supplier activation role" in by_boss.json()["detail"]
    assert (
        client.post("/api/vendors/S6/status", json={"to": "active", "reason": "x"}, headers=requester).status_code
        == 403
    )
    assert client.post("/api/vendors/S6/status", json={"to": "active", "reason": "x"}).status_code == 401
    assert _status(db) == "draft" and db.execute(text("select count(*) from proposal")).scalar_one() == 0


def test_a_supplier_with_a_missing_document_cannot_be_activated(db: Session) -> None:  # noqa: F811
    pm, _ = _purchase_manager(db)
    db.execute(text("delete from supplier_document where supplier_code = 'S6' and doc_type = 'pan'"))
    db.commit()

    r = client.post("/api/vendors/S6/status", json={"to": "active", "reason": "x"}, headers=pm)

    assert r.status_code == 409 and "PAN card is missing" in r.json()["detail"]
    assert _status(db) == "draft"


def test_an_activation_without_a_reason_is_refused(db: Session) -> None:  # noqa: F811
    pm, _ = _purchase_manager(db)

    r = client.post("/api/vendors/S6/status", json={"to": "active", "reason": "  "}, headers=pm)

    assert r.status_code == 422 and _status(db) == "draft"


def test_an_old_activation_proposal_does_not_run(db: Session) -> None:  # noqa: F811
    _, _, buyer_id, boss = _people(db)
    pid = proposals.propose(
        db, user(buyer_id), action="supplier.set_status",
        summary="Activate: Foxtrot Draft (S6) is draft", payload={"supplier": "S6", "to": "active", "reason": "x"},
        required_permission="supplier.activate",
    )  # fmt: skip

    proposals.approve(db, pid, boss)

    assert _status(db) == "draft"
    result = db.execute(text("select result::text from proposal where id = :i"), {"i": pid}).scalar_one()
    assert "configured role" in result


@pytest.mark.parametrize(
    ("code", "to", "reason", "message"),
    [
        ("S6", "blocked", "x", "a supplier that is draft cannot be made blocked"),
        ("S1", "active", "x", "a supplier that is active cannot be made active"),
        ("S1", "blocked", "  ", "a reason is needed"),
        ("S1", "banana", "x", "cannot be made banana"),
        ("NOPE", "blocked", "x", "does not exist"),
    ],
)
def test_a_change_that_makes_no_sense_is_refused(db: Session, code: str, to: str, reason: str, message: str) -> None:  # noqa: F811
    buyer, _, _, _ = _people(db)

    r = client.post(f"/api/vendors/{code}/status", json={"to": to, "reason": reason}, headers=buyer)

    assert r.status_code in (404, 409, 422) and message in r.json()["detail"]
    assert db.execute(text("select count(*) from proposal")).scalar_one() == 0


def test_blocking_and_reactivating_are_proposals_and_one_change_waits_at_a_time(db: Session) -> None:  # noqa: F811
    buyer, _, buyer_id, boss = _people(db)
    first = client.post("/api/vendors/S1/status", json={"to": "blocked", "reason": "Quality problems"}, headers=buyer)
    again = client.post("/api/vendors/S1/status", json={"to": "draft", "reason": "Review"}, headers=buyer)

    assert again.status_code == 409 and "already waiting" in again.json()["detail"]
    detail = client.get("/api/vendors/S1", headers=buyer).json()
    assert detail["pending_change"]["id"] == first.json()["proposal_id"] and detail["can_propose"] is True
    with pytest.raises(permissions.PermissionDenied):  # the person who asked never approves
        proposals.approve(db, first.json()["proposal_id"], buyer_id)

    proposals.approve(db, first.json()["proposal_id"], boss)
    assert _status(db, "S1") == "blocked"
    # a blocked supplier is not asked to quote
    from test_sourcing import TODAY

    from p2p.sourcing import service

    assert "S1" not in [c.code for c in service.eligible_suppliers(db, "C1", ["A"], TODAY)[0]]

    back = client.post("/api/vendors/S1/status", json={"to": "active", "reason": "Fixed"}, headers=buyer)
    proposals.approve(db, back.json()["proposal_id"], boss)
    assert _status(db, "S1") == "active"
    assert db.execute(text("select count(*) from supplier_status_history where supplier_code = 'S1'")).scalar_one() == 2


def _bank_candidate(db: Session, code: str, status: str) -> None:
    db.execute(
        text("""
            insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, status)
            values (:code, '000012340000', 'DEMO0000001', 'user:99', 'staff', 'Verify supplier account', :status)
        """),
        {"code": code, "status": status},
    )
    db.commit()


@pytest.mark.parametrize(("state", "words"), [("pending", "Finance must verify"), ("rejected", "Finance rejected")])
def test_a_supplier_with_an_unfinished_bank_check_cannot_be_activated_directly(
    db: Session, state: str, words: str
) -> None:
    pm, _ = _purchase_manager(db)
    _bank_candidate(db, "S6", state)

    response = client.post("/api/vendors/S6/status", headers=pm, json={"to": "active", "reason": "Ready"})

    assert response.status_code == 409 and words in response.json()["detail"]
    assert _status(db) == "draft"


def test_a_bank_check_that_became_pending_after_proposal_refuses_reactivation(db: Session) -> None:
    buyer, _, _, boss = _people(db)
    db.execute(text("update supplier set status = 'blocked' where code = 'S1'"))
    db.commit()
    response = client.post("/api/vendors/S1/status", headers=buyer, json={"to": "active", "reason": "Review complete"})
    assert response.status_code == 200
    pid = response.json()["proposal_id"]
    _bank_candidate(db, "S1", "pending")

    proposals.approve(db, pid, boss)

    assert _status(db, "S1") == "blocked"
    assert (
        "Finance must verify"
        in db.execute(text("select result::text from proposal where id = :p"), {"p": pid}).scalar_one()
    )


def test_a_supplier_with_no_bank_account_can_still_be_activated(db: Session) -> None:
    pm, _ = _purchase_manager(db)
    db.execute(text("delete from supplier_bank_account where supplier_code = 'S6'"))
    db.commit()

    response = client.post(
        "/api/vendors/S6/status", headers=pm, json={"to": "active", "reason": "Paid via intermediary"}
    )

    assert response.status_code == 200 and _status(db) == "active"


def test_unverified_legacy_bank_details_block_supplier_activation(db: Session) -> None:
    pm, _ = _purchase_manager(db)
    db.execute(
        text(
            "insert into supplier_bank_account (supplier_code, account_no, ifsc) values ('S6', '0000990011', 'DEMO0000001')"
        )
    )
    db.commit()

    response = client.post("/api/vendors/S6/status", headers=pm, json={"to": "active", "reason": "Ready"})

    assert response.status_code == 409 and "Finance must verify" in response.json()["detail"]


def test_a_failed_bank_check_blocks_a_reactivation_proposal_at_creation(db: Session) -> None:
    buyer, _, _, _ = _people(db)
    db.execute(text("update supplier set status = 'blocked' where code = 'S1'"))
    _bank_candidate(db, "S1", "rejected")

    response = client.post("/api/vendors/S1/status", headers=buyer, json={"to": "active", "reason": "Review complete"})

    assert response.status_code == 409 and "Finance rejected" in response.json()["detail"]
    assert _status(db, "S1") == "blocked"
    assert db.execute(text("select count(*) from proposal")).scalar_one() == 0
