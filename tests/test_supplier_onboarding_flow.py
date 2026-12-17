"""Supplier onboarding from import to independent verification and activation."""

import csv
import io
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.masters.schema import BY_NAME
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
ONBOARDING = "/api/supplier-onboarding"
METHOD = "GST portal lookup"
NOTE = "Verified the legal name and tax registration against the portal."
REASON = "The required onboarding checks are complete."


@dataclass(frozen=True)
class Company:
    slug: str
    importer: int
    buyer: int
    manager: int
    approver: int

    def headers(self, role: str) -> dict[str, str]:
        uid, login_role = {
            "importer": (self.importer, "Admin"),
            "buyer": (self.buyer, "Buyer"),
            "manager": (self.manager, "Approver"),
            "approver": (self.approver, "Approver"),
        }[role]
        return {"Authorization": f"Bearer {create_access_token(uid, self.slug, login_role)}"}


def _company(slug: str) -> Company:
    password = "correct horse battery"
    importer = users.create_user(slug, f"admin@{slug}.example", password, "Import admin", "Admin")
    users.grant_role(slug, importer, "Buyer")
    buyer = users.create_user(slug, f"buyer@{slug}.example", password, "Example Buyer", "Buyer")
    manager = users.create_user(slug, f"manager@{slug}.example", password, "Purchase Manager", "Approver")
    approver = users.create_user(slug, f"approver@{slug}.example", password, "Other Approver", "Approver")
    with Session(routing.engine_for(slug)) as db:
        db.execute(
            text(
                "insert into role_permission (role, action) values ('Buyer', 'supplier.verify_docs') on conflict do nothing"
            )
        )
        db.execute(
            text("""
                insert into org_user (code, name, designation, email, active) values
                ('PM', 'Purchase Manager', 'Purchase Manager', :manager, true),
                ('PH', 'Plant Head', 'Plant Head', :approver, true)
                """),
            {"manager": f"manager@{slug}.example", "approver": f"approver@{slug}.example"},
        )
        db.commit()
    return Company(slug, importer, buyer, manager, approver)


@pytest.fixture(scope="module")
def companies(control_db: str) -> Iterator[tuple[Company, Company]]:
    slugs = []
    try:
        for _ in range(2):
            slug = "supply" + uuid.uuid4().hex[:8]
            assert tenants.create_tenant(slug, load_reference=False).ok
            slugs.append(slug)
        yield _company(slugs[0]), _company(slugs[1])
    finally:
        routing.clear_engine_cache()
        for slug in slugs:
            tenants.drop_tenant(slug)


def _load(company: Company, *codes: str, folder: bool = False, status: str = "draft") -> None:
    columns = [column for column, _ in BY_NAME["supplier"].columns]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for code in codes:
        writer.writerow({"code": code, "legal_name": f"Example supplier {code}", "status": status})
    upload = ("supplier.csv", output.getvalue().encode(), "text/csv")
    if folder:
        loaded = client.post(
            "/api/masters/imports/bulk", params={"dry_run": False}, headers=company.headers("importer"),
            files={"files": upload},
        )  # fmt: skip
        assert loaded.status_code == 200, loaded.text
        assert loaded.json()["files"][0]["added"] == len(codes), loaded.text
    else:
        loaded = client.post(
            "/api/masters/imports/supplier", headers=company.headers("importer"), files={"file": upload}
        )
        assert loaded.status_code == 200 and loaded.json()["added"] == len(codes), loaded.text


def _queue(company: Company, role: str) -> dict[str, Any]:
    response = client.get(f"{ONBOARDING}/queue", headers=company.headers(role))
    assert response.status_code == 200, response.text
    return response.json()


def _verify(company: Company, role: str, *codes: str) -> list[dict[str, str]]:
    response = client.post(
        f"{ONBOARDING}/verify",
        headers=company.headers(role),
        json={"supplier_codes": codes, "method": METHOD, "note": NOTE},
    )
    assert response.status_code == 200, response.text
    return response.json()["results"]


def _activate(company: Company, *codes: str) -> list[dict[str, str]]:
    response = client.post(
        f"{ONBOARDING}/activate", headers=company.headers("manager"), json={"supplier_codes": codes, "reason": REASON}
    )
    assert response.status_code == 200, response.text
    return response.json()["results"]


def _pan(company: Company, code: str, expiry: str | None = None) -> None:
    document = client.post(
        f"/api/vendors/{code}/documents",
        headers=company.headers("importer"),
        json={"type": "pan", "expires_on": expiry},
    )
    assert document.status_code == 200, document.text
    verified = client.post(
        f"/api/vendors/{code}/documents/{document.json()['id']}/verify",
        headers=company.headers("buyer"),
        json={},
    )
    assert verified.status_code == 200, verified.text


def test_the_importer_cannot_check_suppliers_they_loaded_and_an_independent_buyer_can_in_bulk(
    companies: tuple[Company, Company],
) -> None:
    # Given an importer who also holds the verification permission and suppliers loaded from both upload paths.
    company, _ = companies
    codes = ("VERIFY-FOLDER", "VERIFY-FILE", "VERIFY-PROSPECT")
    _load(company, codes[0], folder=True)
    _load(company, codes[1])
    _load(company, codes[2], status="prospect")

    # When the importer tries to verify them and an independent buyer records the check.
    own_queue = _queue(company, "importer")
    buyer_queue = _queue(company, "buyer")
    refused = _verify(company, "importer", *codes)
    missing_method = client.post(
        f"{ONBOARDING}/verify", headers=company.headers("buyer"),
        json={"supplier_codes": codes, "method": " ", "note": NOTE},
    )  # fmt: skip
    checked = _verify(company, "buyer", *codes)

    # Then only the independent buyer has the work and one successful audit row per supplier.
    assert set(codes).isdisjoint(row["id"] for row in own_queue["to_verify"])
    assert set(codes) <= {row["id"] for row in buyer_queue["to_verify"]}
    assert [row["status"] for row in refused] == ["refused"] * len(codes)
    assert all("created or imported" in row["reason"] for row in refused)
    assert missing_method.status_code == 200
    assert all("verification method is needed" in row["reason"] for row in missing_method.json()["results"])
    assert checked == [{"supplier_code": code, "status": "checked"} for code in codes]
    assert set(codes).isdisjoint(row["id"] for row in _queue(company, "buyer")["to_verify"])
    with Session(routing.engine_for(company.slug)) as db:
        audited = db.execute(
            text("""
                select entity_id, actor_id, after->>'method', reason from audit_event
                where action = 'supplier.identity_check' and entity_id = any(:codes) order by id
                """),
            {"codes": list(codes)},
        ).all()
        assert audited == [(code, str(company.buyer), METHOD, NOTE) for code in codes]


def test_the_purchase_manager_can_open_suppliers_and_bulk_activate_only_eligible_suppliers(
    companies: tuple[Company, Company],
) -> None:
    # Given two eligible suppliers, one with an expired required document, and one without an identity check.
    company, _ = companies
    ready = ("ACTIVATE-FIRST", "ACTIVATE-SECOND")
    expired, unchecked = "ACTIVATE-EXPIRED", "ACTIVATE-UNCHECKED"
    _load(company, *ready, expired, unchecked)
    for code in (*ready, unchecked, expired):
        _pan(company, code)
    assert all(result["status"] == "checked" for result in _verify(company, "buyer", *ready, expired))
    # the expired supplier's PAN was valid when it was uploaded and verified, and has lapsed since
    with Session(routing.engine_for(company.slug)) as db:
        db.execute(
            text("update supplier_document set expires_on = date '2026-09-30' where supplier_code = :c"), {"c": expired}
        )
        db.commit()

    # When the manager opens the supplier register and panel, then selects all four.
    manager = company.headers("manager")
    register = client.get("/api/vendors", headers=manager)
    panel = client.get(f"/api/vendors/{ready[0]}", headers=manager)
    profile = client.get(f"/api/vendors/{ready[0]}/profile", headers=manager)
    waiting = _queue(company, "manager")["to_activate"]  # the queue also lists what is not ready, with its reasons
    queued = {row["id"] for row in waiting if row["ready_to_activate"]}
    wrong_person = client.post(
        f"{ONBOARDING}/activate", headers=company.headers("approver"), json={"supplier_codes": ready, "reason": REASON}
    )
    results = _activate(company, *ready, expired, unchecked)

    # Then the configured manager can read the records and the two refusals explain what needs fixing.
    assert register.status_code == panel.status_code == profile.status_code == 200
    assert set(ready) <= {row["id"] for row in register.json()}
    assert panel.json()["can_activate"] is True
    assert set(ready) <= queued and {expired, unchecked}.isdisjoint(queued)
    assert wrong_person.status_code == 403
    assert _queue(company, "approver")["to_activate"] == []
    assert results[:2] == [{"supplier_code": code, "status": "active"} for code in ready]
    assert results[2]["status"] == "refused" and "PAN card expired 30 Sep 2026" in results[2]["reason"]
    assert results[3]["status"] == "refused" and "identity has not been checked" in results[3]["reason"]
    assert _activate(company, *ready) == [{"supplier_code": code, "status": "unchanged"} for code in ready]
    assert set(ready).isdisjoint(row["id"] for row in _queue(company, "manager")["to_activate"])
    with Session(routing.engine_for(company.slug)) as db:
        audited = db.execute(
            text("""
                select entity_id, actor_id, after->>'status', reason from audit_event
                where action = 'supplier.status_change' and entity_id = any(:codes) order by id
                """),
            {"codes": [*ready, expired, unchecked]},
        ).all()
        assert audited == [(code, str(company.manager), "active", REASON) for code in ready]


def test_supplier_onboarding_queues_and_writes_are_isolated_by_tenant(companies: tuple[Company, Company]) -> None:
    # Given a supplier loaded only in the second company.
    first, second = companies
    code = "OTHER-TENANT"
    _load(second, code)
    _pan(second, code)

    # When the first company's buyer and manager try its code.
    assert code not in {row["id"] for row in _queue(first, "buyer")["to_verify"]}
    assert client.get(f"/api/vendors/{code}", headers=first.headers("manager")).status_code == 404
    assert _verify(first, "buyer", code) == [
        {"supplier_code": code, "status": "refused", "reason": f"supplier {code} does not exist"}
    ]
    assert _activate(first, code) == [
        {"supplier_code": code, "status": "refused", "reason": f"supplier {code} does not exist"}
    ]

    # Then the supplier is still pending for its own company's verifier and there are no decision audits.
    assert code in {row["id"] for row in _queue(second, "buyer")["to_verify"]}
    with Session(routing.engine_for(second.slug)) as db:
        assert db.execute(
            text("select status, identity_checked_at from supplier where code = :code"), {"code": code}
        ).one() == ("draft", None)
        assert (
            db.scalar(
                text("""
                select count(*) from audit_event
                where entity_id = :code and action in ('supplier.identity_check', 'supplier.status_change')
                """),
                {"code": code},
            )
            == 0
        )
