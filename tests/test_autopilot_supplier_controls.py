"""Supplier controls of Autopilot step 3 (D61), through the API: the buyer enters a new bank account as a candidate, the
verified account in force is paid into until Finance (and only Finance) checks the candidate against a cancelled cheque
or bank letter and makes it live in one step; the purchase manager activates a new supplier alone."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_prospects import _proof
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture

from p2p.invoices import runs
from p2p.main import app
from p2p.masters import suppliers
from p2p.platform import demo, supplier_controls_api, users
from p2p.platform.sod import user

if not any(getattr(r, "path", "").startswith("/api/suppliers/{code}/bank-candidates") for r in app.routes):
    # main.py registers it once the orchestrator adds the router; until then, ahead of the app's catch-all routes
    _before = list(app.router.routes)
    app.include_router(supplier_controls_api.router)
    app.router.routes[:] = [r for r in app.router.routes if r not in _before] + _before
client = TestClient(app)
PROOF = {"evidence": ("cheque.pdf", b"%PDF-1.4 a cancelled cheque", "application/pdf")}


class People:
    """Different people for each duty, and an AP clerk whose role was given the Finance permission by mistake."""

    def __init__(self, db: Session) -> None:
        slug, sfx = db.info["slug"], db.info["sfx"]
        self.db, self.slug = db, slug
        self.buyer = users.create_user(slug, f"b{sfx}@x.example", PASSWORD, "A Buyer", "Buyer")
        self.finance = users.create_user(slug, f"f{sfx}@x.example", PASSWORD, "A Finance", "Finance")
        self.ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP Clerk", "AP")
        self.admin = users.create_user(slug, f"ad{sfx}@x.example", PASSWORD, "An Admin", "Admin")
        self.pm = users.create_user(slug, f"pm{sfx}@x.example", PASSWORD, "Purchase Manager", "Approver")
        self.plant = users.create_user(slug, f"ph{sfx}@x.example", PASSWORD, "A Plant Head", "Approver")
        users.grant_role(slug, self.buyer, "Approver")  # a buyer who also approves is still not the purchase manager
        db.execute(text("insert into role_permission (role, action) values ('AP', 'supplier.verify_bank')"))
        db.execute(
            text(
                "insert into org_user (code, name, designation, email, active) values "
                "('PM1', 'Pooja Manager', 'Purchase Manager', :pm, true), ('PH1', 'Vikram Head', 'Plant Head', :ph, true)"
            ),
            {"pm": f"pm{sfx}@x.example", "ph": f"ph{sfx}@x.example"},
        )
        db.execute(text("update supplier set identity_checked_at = now() where code = 'S6'"))
        db.execute(
            text(
                "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified, verified_on, "
                "submitted_by, verified_by) values ('S1', 'HDFC', '000011111111', 'HDFC0001111', true, '2026-01-05', "
                "'0', '0')"
            )
        )
        db.commit()

    def h(self, user_id: int, role: str) -> dict[str, str]:
        return _headers(self.slug, user_id, role)


@pytest.fixture
def people(db: Session) -> Iterator[People]:  # noqa: F811
    yield People(db)


def _candidate(p: People, account: str = "000022222222") -> dict:
    r = client.post(
        "/api/suppliers/S1/bank-candidates",
        data={"account_no": account, "ifsc": "ICIC0002222", "reason": "Moved to ICICI"},
        headers=p.h(p.buyer, "Buyer"),
    )
    assert r.status_code == 201, r.text
    return r.json()


def _paid_into(p: People) -> str:
    p.db.expire_all()
    account = runs._bank_account(p.db, "S1")  # noqa: SLF001 - the account a run pays into
    return str(
        p.db.execute(text("select account_no from supplier_bank_account where id = :i"), {"i": account}).scalar()
    )


def test_a_candidate_waits_while_the_verified_account_is_still_paid(people: People) -> None:
    p = people

    made = _candidate(p)

    assert made["status"] == "pending" and made["account_mask"] == "****2222"
    assert _paid_into(p).endswith("1111")
    listed = client.get("/api/suppliers/S1/bank-candidates", headers=p.h(p.finance, "Finance")).json()["candidates"]
    assert [(c["candidate_id"], c["status"], c["account_mask"]) for c in listed] == [
        (made["candidate_id"], "pending", "****2222")
    ]
    entry = p.db.execute(text("select after from audit_event where action = 'supplier.bank_candidate'")).scalar_one()
    assert "000022222222" not in str(entry) and "****2222" in str(entry)


def test_only_finance_makes_it_live_with_evidence_once(people: People) -> None:
    p = people
    cid = _candidate(p)["candidate_id"]
    path = f"/api/suppliers/S1/bank-candidates/{cid}/verify"
    form = {"method": "cancelled_cheque"}

    refused = {
        "buyer": client.post(path, data=form, files=PROOF, headers=p.h(p.buyer, "Buyer")).status_code,
        "ap with a stray grant": client.post(path, data=form, files=PROOF, headers=p.h(p.ap, "AP")).status_code,
        "purchase manager": client.post(path, data=form, files=PROOF, headers=p.h(p.pm, "Approver")).status_code,
        "admin": client.post(path, data=form, files=PROOF, headers=p.h(p.admin, "Admin")).status_code,
    }
    no_proof = client.post(path, data=form, headers=p.h(p.finance, "Finance"))

    assert refused == dict.fromkeys(refused, 403)
    assert no_proof.status_code == 422 and _paid_into(p).endswith("1111")

    done = client.post(path, data=form, files=PROOF, headers=p.h(p.finance, "Finance"))

    assert done.status_code == 200, done.text
    assert done.json()["status"] == "live" and done.json()["candidate_id"] == cid and done.json()["evidence_id"]
    assert _paid_into(p).endswith("2222")
    p.db.expire_all()
    row = p.db.execute(
        text("select verified, verified_by, verification_method from supplier_bank_account where id = :i"),
        {"i": done.json()["account_id"]},
    ).one()
    assert row == (True, str(p.finance), "cancelled_cheque")
    (entry,) = p.db.execute(text("select after from audit_event where action = 'supplier.bank_live'")).scalars()
    assert entry["account"].startswith("****2222") and "000022222222" not in str(entry)
    twice = client.post(path, data=form, files=PROOF, headers=p.h(p.finance, "Finance"))
    assert twice.status_code == 409 and _paid_into(p).endswith("2222")


def test_a_superseded_candidate_cannot_be_made_live(people: People) -> None:
    p = people
    first = _candidate(p)["candidate_id"]
    second = _candidate(p, "000033333333")["candidate_id"]

    stale = client.post(
        f"/api/suppliers/S1/bank-candidates/{first}/verify",
        data={"method": "bank_letter"},
        files=PROOF,
        headers=p.h(p.finance, "Finance"),
    )

    assert stale.status_code == 409 and _paid_into(p).endswith("1111")
    statuses = {
        c["candidate_id"]: c["status"]
        for c in client.get("/api/suppliers/S1/bank-candidates", headers=p.h(p.buyer, "Buyer")).json()["candidates"]
    }
    assert statuses == {first: "superseded", second: "pending"}
    unknown = client.post(
        "/api/suppliers/S1/bank-candidates/999999/verify",
        data={"method": "bank_letter"},
        files=PROOF,
        headers=p.h(p.finance, "Finance"),
    )
    assert unknown.status_code == 404


def test_the_proof_attached_by_the_buyer_is_enough_for_finance(people: People) -> None:
    p = people
    r = client.post(
        "/api/suppliers/S1/bank-candidates",
        data={"account_no": "000044444444", "ifsc": "ICIC0002222", "reason": "New bank"},
        files=PROOF,
        headers=p.h(p.buyer, "Buyer"),
    )
    cid = r.json()["candidate_id"]

    done = suppliers.verify_candidate(p.db, p.slug, "S1", cid, p.finance, "bank_letter")

    assert done["status"] == "live" and _paid_into(p).endswith("4444")


def test_finance_never_makes_live_an_account_they_entered(people: People) -> None:
    p = people
    users.grant_role(p.slug, p.finance, "Buyer")  # Finance who may also enter bank details
    made = suppliers.submit_bank(
        p.db, p.slug, "S1", user(p.finance), "000055555555", "ICIC0002222", "x", channel="staff"
    )

    with pytest.raises(suppliers.SupplierError, match="segregation"):
        suppliers.verify_candidate(
            p.db, p.slug, "S1", made["candidate_id"], p.finance, "bank_letter",
            evidence=suppliers.Evidence(p.slug, b"%PDF-1.4", "x.pdf", "application/pdf"),
        )  # fmt: skip


def test_bad_bank_details_or_no_reason_are_refused(people: People) -> None:
    p = people
    h = p.h(p.buyer, "Buyer")

    bad = client.post(
        "/api/suppliers/S1/bank-candidates", data={"account_no": "x", "ifsc": "y", "reason": "r"}, headers=h
    )
    blank = client.post(
        "/api/suppliers/S1/bank-candidates",
        data={"account_no": "000022222222", "ifsc": "ICIC0002222", "reason": " "},
        headers=h,
    )
    missing = client.post(
        "/api/suppliers/NOPE/bank-candidates",
        data={"account_no": "000022222222", "ifsc": "ICIC0002222", "reason": "r"},
        headers=h,
    )

    assert (bad.status_code, blank.status_code, missing.status_code) == (422, 422, 404)
    assert client.get("/api/suppliers/S1/bank-candidates", headers=p.h(p.ap, "AP")).status_code == 200
    assert p.db.execute(text("select count(*) from supplier_bank_candidate")).scalar_one() == 0


def test_only_the_purchase_manager_activates_a_supplier(people: People) -> None:
    p = people
    body = {"reason": "Onboarding complete"}

    assert client.post("/api/suppliers/S6/activate", json=body, headers=p.h(p.buyer, "Buyer")).status_code == 403
    assert client.post("/api/suppliers/S6/activate", json=body, headers=p.h(p.plant, "Approver")).status_code == 403
    assert client.post("/api/suppliers/S6/activate", json=body, headers=p.h(p.admin, "Admin")).status_code == 403
    assert (
        client.post("/api/suppliers/S6/activate", json={"reason": ""}, headers=p.h(p.pm, "Approver")).status_code == 422
    )

    done = client.post("/api/suppliers/S6/activate", json=body, headers=p.h(p.pm, "Approver"))

    assert done.status_code == 200 and done.json() == {"supplier_code": "S6", "status": "active"}
    again = client.post("/api/suppliers/S6/activate", json=body, headers=p.h(p.pm, "Approver"))
    assert again.status_code == 200
    p.db.expire_all()
    assert p.db.execute(text("select count(*) from supplier_status_history where supplier_code = 'S6'")).scalar() == 1


def test_an_expired_document_blocks_the_activation(people: People) -> None:
    p = people
    p.db.execute(
        text("update supplier_document set expires_on = '2020-01-01' where supplier_code = 'S6' and doc_type = 'pan'")
    )
    p.db.commit()

    r = client.post("/api/suppliers/S6/activate", json={"reason": "x"}, headers=p.h(p.pm, "Approver"))

    assert r.status_code == 409
    p.db.expire_all()
    assert p.db.execute(text("select status from supplier where code = 'S6'")).scalar() == "draft"


def test_a_draft_with_valid_documents_waits_for_an_independent_identity_check(people: People) -> None:
    p = people
    p.db.execute(
        text("update supplier set identity_checked_at = null, registered_by = :buyer where code = 'S6'"),
        {"buyer": user(p.buyer).identity},
    )
    proof = _proof(p.db, "S6")
    p.db.commit()
    activate = "/api/suppliers/S6/activate"
    body = {"reason": "Onboarding complete"}
    pm = p.h(p.pm, "Approver")

    refused = client.post(activate, json=body, headers=pm)

    assert refused.status_code == 409 and "identity has not been checked" in refused.json()["detail"]
    assert p.db.execute(text("select status from supplier where code = 'S6'")).scalar_one() == "draft"
    check = {"method": "pan_and_gstin_online", "document_ids": [proof], "note": "PAN evidence checked"}
    path = "/api/vendors/S6/identity-check"
    assert client.post(path, json=check, headers=p.h(p.buyer, "Approver")).status_code == 403
    assert client.post(path, json=check, headers=p.h(p.plant, "Approver")).status_code == 200
    assert client.post(activate, json=body, headers=pm).status_code == 200


def test_brightwave_selects_its_cfo_and_settings_can_select_another_role(people: People) -> None:
    p = people
    p.db.execute(text("update org_user set designation = 'Chief Financial Officer' where code = 'PH1'"))
    demo.configure(p.db, demo.company("brightwave"), p.slug)
    activate = "/api/suppliers/S6/activate"
    setting = "/api/setup/policies/supplier_activation_role"
    body = {"reason": "Onboarding complete"}
    admin = p.h(p.admin, "Admin")
    cfo = p.h(p.plant, "Approver")

    assert client.post(activate, json=body, headers=p.h(p.pm, "Approver")).status_code == 403
    assert client.get("/api/vendors/S6", headers=cfo).json()["can_activate"] is True
    change = client.put(
        setting,
        json={"value": "purchase_manager", "reason": "Assign activation to Purchasing"},
        headers=admin,
    )
    assert change.status_code == 200, change.text
    assert client.post(activate, json=body, headers=cfo).status_code == 403
    change = client.put(setting, json={"value": "cfo", "reason": "Assign activation to the CFO"}, headers=admin)
    assert change.status_code == 200, change.text
    done = client.post("/api/vendors/S6/status", json={**body, "to": "active"}, headers=cfo)
    assert done.status_code == 200, done.text


def test_penny_drop_requires_an_explicit_company_setting(people: People) -> None:
    p = people
    cid = _candidate(p)["candidate_id"]
    path = f"/api/suppliers/S1/bank-candidates/{cid}/verify"
    form = {"method": "penny_drop"}
    finance = p.h(p.finance, "Finance")

    refused = client.post(path, data=form, files=PROOF, headers=finance)

    assert refused.status_code == 422 and "cancelled_cheque, bank_letter" in refused.json()["detail"]
    assert _paid_into(p).endswith("1111")
    changed = client.put(
        "/api/setup/policies/bank_verification_methods",
        json={"value": "cancelled_cheque,bank_letter,penny_drop", "reason": "Allow documented penny drops"},
        headers=p.h(p.admin, "Admin"),
    )
    assert changed.status_code == 200, changed.text
    assert client.post(path, data=form, files=PROOF, headers=finance).status_code == 200
