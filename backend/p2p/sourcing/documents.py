"""Checking supplier documents and recording an independent person's verification."""

from collections.abc import Iterable
from datetime import date
from typing import TypedDict

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now
from p2p.formulas.suppliers import LABELS, DocumentCheck, SupplierDocument, check_documents, required_documents
from p2p.masters import suppliers
from p2p.platform import audit, permissions
from p2p.platform.read_memo import remembered
from p2p.platform.sod import Actor

VERIFY_PERMISSION = "supplier.verify_docs"


class VerificationError(Exception):
    pass


class VerifiedDocument(TypedDict):
    id: int
    type: str
    label: str


class RefusedDocument(VerifiedDocument):
    reason: str


class VerificationResult(TypedDict):
    supplier_code: str
    verified: list[VerifiedDocument]
    refused: list[RefusedDocument]
    passes_check: bool
    blocking: list[str]


@remembered
def warn_days(db: Session) -> int:
    value = db.execute(text("select value from org_setting where key = 'supplier_document_warn_days'")).scalar()
    return int(value) if value not in (None, "") else 30


@remembered
def check_supplier(db: Session, supplier_code: str, today: date) -> DocumentCheck:
    sup = db.execute(
        text("select gst_reg_type, msme_category from supplier where code = :c"), {"c": supplier_code}
    ).first()
    if sup is None:
        return DocumentCheck(blocking=["the supplier does not exist"])
    docs = [
        SupplierDocument(r[0], r[1], bool(r[2]))
        for r in db.execute(
            text("select doc_type, expires_on, verified from supplier_document where supplier_code = :c"),
            {"c": supplier_code},
        )
    ]
    return check_documents(required_documents(sup[0], sup[1]), docs, today, warn_days(db))


def _locked_documents(db: Session, supplier: str, actor: Actor, doc_id: int | None = None) -> list[RowMapping]:
    return list(
        db.execute(
            text("""
            select d.id, d.doc_type, d.expires_on, d.verified, d.added_by, exists (
                select 1 from audit_event a where a.actor_type = 'user' and a.actor_id = :actor and (
                    (a.entity = 'supplier' and a.entity_id = d.supplier_code
                     and a.action = 'supplier.document_file' and a.after->>'doc' = cast(d.id as text))
                    or (d.added_by is null and a.entity = 'supplier_document' and a.before is null
                        and a.action in ('masters.row_add', 'erp.master')
                        and a.entity_id = concat(d.supplier_code, '/', d.doc_type, '/', coalesce(d.number, '-'))
                        and a.after->>'supplier_code' = d.supplier_code and a.after->>'doc_type' = d.doc_type
                        and (a.after->>'number') is not distinct from d.number)
                )
            ) as uploaded_by_actor
            from supplier_document d where d.supplier_code = :supplier
                and (d.id = :id or (cast(:id as bigint) is null and d.verified is not true))
            order by d.id for update of d
            """),
            {"supplier": supplier, "actor": actor.id, "id": doc_id},
        ).mappings()
    )


def _refusal(row: RowMapping, actor: Actor, created_supplier: bool, today: date) -> str | None:
    if row["added_by"] in (actor.id, actor.identity) or row["uploaded_by_actor"]:
        return "segregation of duties: the person who added or uploaded a document cannot verify it"
    if created_supplier:
        return "segregation of duties: the person who created or imported the supplier cannot verify its documents"
    expiry = row["expires_on"]
    if expiry is not None and expiry < today:
        return f"This document expired on {expiry:%d %b %Y}."
    return None


def _record_verification(
    db: Session, actor: Actor, supplier: str, row: RowMapping, verified: bool, *, method: str = "", note: str = ""
) -> None:
    db.execute(
        text("update supplier_document set verified = :v, verified_by = :u, verified_at = :at where id = :i"),
        {"v": verified, "u": actor.id, "at": business_now(), "i": row["id"]},
    )
    after = {"verified": verified, "id": row["id"]}
    if method:
        after["method"] = method
    audit.record(
        db, actor, "supplier.document_verify" if verified else "supplier.document_unverify", "supplier", supplier,
        before={"verified": bool(row["verified"])}, after=after, reason=note or None,
    )  # fmt: skip


def set_verified(db: Session, actor: Actor, supplier: str, doc_id: int, verified: bool, *, today: date) -> None:
    """Apply a single verification decision after the caller has checked its permission."""
    rows = _locked_documents(db, supplier, actor, doc_id)
    if not rows:
        raise VerificationError(f"document {doc_id} of {supplier} does not exist")
    row = rows[0]
    if verified and (reason := _refusal(row, actor, bool(suppliers.additions_by(db, int(actor.id), supplier)), today)):
        raise VerificationError(reason)
    _record_verification(db, actor, supplier, row, verified)
    db.commit()


def verify_many(
    db: Session, actor: Actor, supplier_codes: Iterable[str], *, method: str, note: str, today: date
) -> list[VerificationResult]:
    """Verify the eligible documents in one transaction and report each refusal."""
    if actor.kind != "user":
        raise permissions.refused(VERIFY_PERMISSION, what="verify supplier documents")
    permissions.need_any(db, int(actor.id), VERIFY_PERMISSION, what="verify supplier documents")
    method, note = method.strip(), note.strip()
    if not method:
        raise VerificationError("Enter how you verified the documents.")
    codes = dict.fromkeys(supplier_codes)
    created = suppliers.additions_by(db, int(actor.id))
    results: dict[str, VerificationResult] = {}
    for code in sorted(codes):  # consistent row lock order for overlapping batches
        verified: list[VerifiedDocument] = []
        refused: list[RefusedDocument] = []
        for row in _locked_documents(db, code, actor):
            doc_type = row["doc_type"]
            document: VerifiedDocument = {"id": row["id"], "type": doc_type, "label": LABELS.get(doc_type, doc_type)}
            if reason := _refusal(row, actor, code in created, today):
                refused.append({**document, "reason": reason})
            else:
                _record_verification(db, actor, code, row, True, method=method, note=note)
                verified.append(document)
        check = check_supplier(db, code, today)
        results[code] = {
            "supplier_code": code,
            "verified": verified,
            "refused": refused,
            "passes_check": check.ok,
            "blocking": check.blocking,
        }
    db.commit()
    return [results[code] for code in codes]
