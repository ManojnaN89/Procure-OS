"""Independent supplier document verification in bulk, through the tenant API."""

import csv
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.masters import documents_and_contracts, importer
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user

client = TestClient(app)
QUEUE = "/api/supplier-checks"
VERIFY = QUEUE + "/verify-documents"
METHOD = "Checked against the originals"
NOTE = "Original certificates reviewed"


def _login(db: Session, role: str, name: str) -> tuple[int, dict[str, str]]:
    slug = db.info["slug"]
    uid = users.create_user(slug, f"{name}-{slug}@staff.example", PASSWORD, name, role)
    return uid, _headers(slug, uid, role)


def _supplier(db: Session, code: str, status: str = "draft") -> None:
    db.execute(
        text("insert into supplier (code, legal_name, status) values (:code, :name, :status)"),
        {"code": code, "name": f"Synthetic supplier {code}", "status": status},
    )
    db.commit()


def _verify(headers: dict[str, str], *codes: str) -> list[dict[str, Any]]:
    response = client.post(VERIFY, headers=headers, json={"supplier_codes": codes, "method": METHOD, "note": NOTE})
    assert response.status_code == 200, response.text
    return response.json()


def _queue(headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    response = client.get(QUEUE, headers=headers)
    assert response.status_code == 200, response.text
    return {row["code"]: row for row in response.json()}


def _load(db: Session, folder: Path, kind: str, actor_id: int, **fields: str) -> None:
    spec = importer.UPLOAD_TABLES[kind]
    columns = [column for column, _ in spec.columns]
    path = folder / f"{kind}.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerow(fields)
    report, _ = importer.import_master_file(db, path, spec, actor=user(actor_id), dry_run=False, source_name=path.name)
    assert report.added.get(kind) == 1, report.rejected


def test_an_independent_verifier_checks_several_suppliers_in_one_action_and_each_document_is_audited(
    db: Session,
) -> None:
    # Given a draft with its identity checked and a prospect that still needs an identity check.
    loader, _ = _login(db, "Buyer", "loader")
    verifier, headers = _login(db, "Approver", "verifier")
    _supplier(db, "DOC-A")
    _supplier(db, "DOC-B", "prospect")
    db.execute(text("update supplier set identity_checked_at = now() where code = 'DOC-A'"))
    ids = [
        documents_and_contracts.add_document(db, code, doc, None, None, None, loader)
        for code, doc in (("DOC-A", "pan"), ("DOC-A", "insurance"), ("DOC-B", "pan"))
    ]
    before = _queue(headers)
    assert "S1" not in before
    assert (before["DOC-A"]["unverified_documents"], before["DOC-A"]["identity_checked"]) == (2, True)
    assert not before["DOC-A"]["passes_check"] and not before["DOC-A"]["ready_to_activate"]

    # When the approver verifies both suppliers and then retries the same batch.
    results = _verify(headers, "DOC-A", "DOC-B", "DOC-A")
    retry = _verify(headers, "DOC-A", "DOC-B")

    # Then each document was verified and audited once, with readiness still depending on identity.
    assert [row["supplier_code"] for row in results] == ["DOC-A", "DOC-B"]
    assert [doc["id"] for row in results for doc in row["verified"]] == ids
    assert all(row["passes_check"] and not row["refused"] for row in results)
    assert all(not row["verified"] and row["passes_check"] for row in retry)
    after = _queue(headers)
    assert after["DOC-A"]["unverified_documents"] == after["DOC-B"]["unverified_documents"] == 0
    assert after["DOC-A"]["ready_to_activate"] and not after["DOC-B"]["ready_to_activate"]
    assert after["DOC-B"]["passes_check"]
    audited = db.execute(
        text("""
        select entity, entity_id, actor_id, before, after, reason from audit_event
        where action = 'supplier.document_verify' order by id
        """)
    ).all()
    assert audited == [
        ("supplier", code, str(verifier), {"verified": False}, {"verified": True, "id": doc_id, "method": METHOD}, NOTE)
        for code, doc_id in zip(("DOC-A", "DOC-A", "DOC-B"), ids, strict=True)
    ]


def test_a_supplier_loader_and_a_document_loader_each_need_an_independent_verifier(db: Session, tmp_path: Path) -> None:
    # Given a loader who also has the document verification permission.
    loader, headers = _login(db, "Approver", "loader")
    other, _ = _login(db, "Buyer", "other")
    _load(db, tmp_path, "supplier", loader, code="DOC-OWN", legal_name="Synthetic loaded supplier", status="draft")
    owned = documents_and_contracts.add_document(db, "DOC-OWN", "pan", "ABCDE0000F", None, None, other)
    _supplier(db, "DOC-UPLOAD")
    _load(db, tmp_path, "supplier_document", loader, supplier_code="DOC-UPLOAD", doc_type="pan", verified="true")

    # When the loader tries to verify both suppliers' documents.
    own, upload = _verify(headers, "DOC-OWN", "DOC-UPLOAD")

    # Then both documents are refused for the specific duties the loader already performed.
    assert own["verified"] == upload["verified"] == []
    assert own["refused"][0]["id"] == owned
    assert "created or imported the supplier" in own["refused"][0]["reason"]
    assert "added or uploaded a document" in upload["refused"][0]["reason"]
    assert not own["passes_check"] and not upload["passes_check"]
    assert not db.scalar(text("select 1 from audit_event where action = 'supplier.document_verify'"))


def test_one_expired_document_is_refused_with_its_date_while_the_others_are_verified(db: Session) -> None:
    # Given one expired PAN, one document that expires today, and another supplier's valid PAN.
    loader, _ = _login(db, "Buyer", "loader")
    _, headers = _login(db, "Approver", "verifier")
    _supplier(db, "DOC-EXPIRED")
    _supplier(db, "DOC-VALID")
    today = business_today()
    yesterday = today - timedelta(days=1)
    expired = documents_and_contracts.add_document(db, "DOC-EXPIRED", "pan", None, None, yesterday, loader)
    last_day = documents_and_contracts.add_document(db, "DOC-EXPIRED", "licence", None, None, today, loader)
    valid = documents_and_contracts.add_document(db, "DOC-VALID", "pan", None, None, None, loader)

    # When the approver verifies both and also tries the expired PAN through the single action.
    first, second = _verify(headers, "DOC-EXPIRED", "DOC-VALID")
    single = client.post(f"/api/vendors/DOC-EXPIRED/documents/{expired}/verify", headers=headers, json={})

    # Then the expired PAN is still unverified and both valid documents were verified.
    reason = f"This document expired on {yesterday:%d %b %Y}."
    assert first["refused"] == [{"id": expired, "type": "pan", "label": "PAN card", "reason": reason}]
    assert single.status_code == 409 and single.json()["detail"] == reason
    assert [doc["id"] for doc in first["verified"] + second["verified"]] == [last_day, valid]
    assert not first["passes_check"] and second["passes_check"]
    assert db.execute(
        text("select verified, verified_by from supplier_document where id = :id"), {"id": expired}
    ).one() == (
        False,
        None,
    )


def test_a_verifier_cannot_see_or_change_suppliers_in_another_tenant(db: Session) -> None:
    # Given a supplier and its unverified PAN in a different company.
    _, headers = _login(db, "Approver", "verifier")
    slug = "doc" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as other:
            other.info["slug"] = slug
            loader, _ = _login(other, "Buyer", "loader")
            _supplier(other, "OTHER-DOC")
            foreign = documents_and_contracts.add_document(other, "OTHER-DOC", "pan", None, None, None, loader)

            # When the verifier reads their list and submits the foreign supplier code.
            assert "OTHER-DOC" not in _queue(headers)
            (result,) = _verify(headers, "OTHER-DOC")

            # Then the code is treated as missing and the other company retains its unverified document.
            assert result["blocking"] == ["the supplier does not exist"]
            assert not result["passes_check"] and result["verified"] == result["refused"] == []
            assert other.scalar(text("select verified from supplier_document where id = :id"), {"id": foreign}) is False
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_a_role_without_document_verification_permission_is_refused_on_both_endpoints(db: Session) -> None:
    # Given a requester and a draft supplier.
    _, headers = _login(db, "Requester", "requester")
    _supplier(db, "DOC-A")

    # When the requester reads the queue and tries to verify the draft's documents.
    listing = client.get(QUEUE, headers=headers)
    write = client.post(VERIFY, headers=headers, json={"supplier_codes": ["DOC-A"], "method": METHOD, "note": NOTE})

    # Then both calls require the existing verification permission.
    for response in (listing, write):
        assert response.status_code == 403
        assert response.json()["permission"] == "supplier.verify_docs"
