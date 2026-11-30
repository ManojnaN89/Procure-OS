"""Private supplier submissions and Finance review."""

import base64
import hmac
import mimetypes
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, business_now
from p2p.formulas.suppliers import LABELS
from p2p.masters import documents_and_contracts, suppliers
from p2p.platform import audit, crypto, files, permissions, storage, tasks
from p2p.platform.sod import Actor, user
from p2p.platform.supplier_portal_auth import PolicyVersion, PortalContext, PortalError, keyed_hash, policy_for
from p2p.suppliers import portal

PROOFS = {
    ".pdf": b"%PDF-",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
}


def validate_proof(proof: tuple[str, bytes], limit: int) -> str:
    name, data = proof
    if len(data) > limit:
        raise PortalError(413, "file_too_large", "The proof is too large")
    if not data:
        raise portal.invalid("A proof file is required")
    suffix = Path(name).suffix.lower()
    if suffix not in PROOFS or not data.startswith(PROOFS[suffix]):
        raise PortalError(415, "unsupported_file", "Upload a PDF, JPEG or PNG proof")
    return suffix


def _save_proof(db: Session, tenant: str, proof: tuple[str, bytes], limit: int) -> int:
    suffix = validate_proof(proof, limit)
    payload = crypto.encrypt(base64.b64encode(proof[1]).decode()).encode()
    return files.save_file(
        db,
        tenant,
        payload,
        filename=f"supplier-proof{suffix}",
        content_type="application/octet-stream",
        doc_type="portal_private_proof",
        uploaded_by=None,
        commit=False,
    ).id


def _mask(account: str, version: PolicyVersion) -> str:
    return suppliers.mask(account, version.policy.account_suffix_digits)


def _projection(row: Any) -> dict[str, Any]:
    result = {
        "id": row["id"],
        "kind": row["kind"],
        "status": row["state"],
        "revision": row["revision"],
        "submitted_at": row["submitted_at"].astimezone(UTC).isoformat(),
    }
    if row["kind"] == "document":
        result.update({key: row["protected_fields"].get(key) for key in ("document_type", "expires_on")})
    return result


def details(ctx: PortalContext) -> dict[str, Any]:
    db, params = ctx.db, {"s": ctx.supplier}
    name = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :s"), params
    ).scalar_one()
    live = db.execute(
        text(
            "select account_no from supplier_bank_account where supplier_code = :s and verified order by id desc limit 1"
        ),
        params,
    ).scalar()
    pending = (
        db.execute(
            text(
                "select * from supplier_portal_submission where supplier_code = :s and kind = 'bank' and state = 'pending'"
            ),
            params,
        )
        .mappings()
        .first()
    )
    docs = [
        dict(row)
        for row in db.execute(
            text(
                "select id, doc_type as document_type, expires_on, verified from supplier_document "
                "where supplier_code = :s order by id"
            ),
            params,
        ).mappings()
    ]
    docs.extend(
        _projection(row)
        for row in db.execute(
            text(
                "select * from supplier_portal_submission where supplier_code = :s and kind = 'document' "
                "and state in ('pending', 'rejected') order by id"
            ),
            params,
        ).mappings()
    )
    return {
        "supplier_code": ctx.supplier,
        "name": name,
        "documents": docs,
        "bank": {
            "live_masked_account": _mask(live, ctx.policy_version) if live else None,
            "pending": _projection(pending) if pending else None,
        },
    }


def _lock_supplier(db: Session, supplier: str) -> str:
    row = db.execute(text("select status from supplier where code = :s for update"), {"s": supplier}).first()
    if row is None:
        raise portal.missing()
    return str(row.status)


def _bank_fields(db: Session, supplier: str, fields: dict[str, Any]) -> dict[str, Any]:
    try:
        account, ifsc = suppliers.validate_portal_bank(db, supplier, fields)
    except suppliers.SupplierError as exc:
        raise portal.invalid(str(exc)) from None
    return {"account_no": account, "ifsc": ifsc, "proof_type": fields.get("proof_type")}


def _new_submission(
    db: Session,
    tenant: str,
    supplier: str,
    actor: Actor,
    version: PolicyVersion,
    *,
    kind: str,
    fields: dict[str, Any],
    proof: tuple[str, bytes] | None,
    now: datetime,
) -> dict[str, Any]:
    _lock_supplier(db, supplier)
    if kind == "bank":
        fields = _bank_fields(db, supplier, fields)
        if proof is not None and fields["proof_type"] not in ("cancelled_cheque", "bank_letter"):
            raise portal.invalid("Select a cancelled cheque or bank letter")
        if proof is None and actor.kind != "user":
            raise portal.invalid("A cancelled cheque or bank letter is required")
        hidden = {**fields, "account_no": crypto.encrypt(fields["account_no"])}
        slot = "bank"
    else:
        slot = fields["document_type"]
        if slot not in LABELS:
            raise portal.invalid("Unknown supplier document type")
        if proof is None:
            raise portal.invalid("A document file is required")
        hidden = fields
    evidence = _save_proof(db, tenant, proof, version.policy.max_upload_bytes) if proof else None
    params = {"s": supplier, "k": kind, "slot": slot}
    previous = db.execute(
        text(
            "update supplier_portal_submission set state = 'superseded' "
            "where supplier_code = :s and kind = :k and slot = :slot and state = 'pending' returning id, task_id"
        ),
        params,
    ).first()
    row = (
        db.execute(
            text(
                "insert into supplier_portal_submission "
                "(supplier_code, kind, slot, author, revision, state, protected_fields, evidence_file_id, submitted_at, "
                "policy_revision) select :s, :k, :slot, :a, coalesce(max(revision), 0) + 1, 'pending', "
                "cast(:f as jsonb), :e, :n, :p from supplier_portal_submission "
                "where supplier_code = :s and kind = :k and slot = :slot returning *"
            ),
            {
                **params,
                "a": actor.identity,
                "f": portal.json_data(hidden),
                "e": evidence,
                "n": now,
                "p": version.revision,
            },
        )
        .mappings()
        .one()
    )
    with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
        if previous and previous.task_id:
            tasks.cancel_task(domain, previous.task_id, reason="A newer supplier submission superseded this one")
        task_id = tasks.create_task(
            domain,
            tenant,
            kind=f"supplier_{kind}_review",
            title=f"Review {kind} evidence for supplier {supplier}",
            assignee=suppliers.portal_finance_assignee(domain),
            sla_hours=db.execute(
                text("select finance_review_sla_hours from supplier_portal_policy_version where revision = :r"),
                {"r": version.revision},
            ).scalar_one(),
            payload={"supplier_code": supplier, "submission_id": row["id"]},
            actor=actor,
            now=now,
            email=False,
            case_key=f"supplier-{kind}-submission:{row['id']}",
        )
    db.execute(text("update supplier_portal_submission set task_id = :t where id = :i"), {"t": task_id, "i": row["id"]})
    audit.record(
        db,
        actor,
        "supplier_portal.detail_submit",
        "supplier_portal_submission",
        row["id"],
        before={"supersedes": previous.id} if previous else None,
        after={
            "supplier": supplier,
            "kind": kind,
            "revision": row["revision"],
            "proof": evidence,
            "task": task_id,
            **({"account": _mask(fields["account_no"], version)} if kind == "bank" else {}),
        },
        rule_version=str(version.revision),
    )
    return _projection(row)


def submit_detail(
    ctx: PortalContext, *, kind: str, fields: dict[str, Any], proof: tuple[str, bytes], key: str
) -> dict[str, Any]:
    now = business_now()
    if kind not in ("bank", "document"):
        raise portal.invalid("Unknown submission kind")
    if kind == "bank":
        # Canonicalize syntax before hashing and repeat mutable duplicate checks under the supplier lock.
        fields = {**fields, "account_no": fields["account_no"].strip(), "ifsc": fields["ifsc"].strip().upper()}
    return portal.replay(
        ctx.db,
        ctx.actor,
        f"detail/{kind}",
        key,
        fields,
        lambda: _new_submission(
            ctx.db,
            ctx.tenant,
            ctx.supplier,
            ctx.actor,
            ctx.policy_version,
            kind=kind,
            fields=fields,
            proof=proof,
            now=now,
        ),
        file=proof[1],
        policy_revision=ctx.policy_version.revision,
    )


def submit_buyer_bank(
    db: Session,
    tenant: str,
    supplier: str,
    user_id: int,
    fields: dict[str, Any],
    reason: str,
    key: str,
    *,
    proof: tuple[str, bytes] | None = None,
) -> dict[str, Any]:
    draft_edit = _lock_supplier(db, supplier) == "draft" and proof is None
    if draft_edit:
        permissions.need(db, user_id, "supplier.propose")
    else:
        portal.scoped_buyer(db, user_id)
    now = business_now()
    version = None if draft_edit else policy_for(db, now.astimezone(IST).date())
    actor = user(user_id)

    def write() -> dict[str, Any]:
        if version is None:
            # Keep the draft edit and its replay record in the same transaction.
            with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
                return suppliers.change_bank(
                    domain, supplier, fields, actor, _redact(reason, str(fields.get("account_no") or ""))
                )
        if not reason.strip():
            raise portal.invalid("A reason is required")
        result = _new_submission(db, tenant, supplier, actor, version, kind="bank", fields=fields, proof=proof, now=now)
        audit.record(
            db,
            actor,
            "supplier_portal.staff_bank_submit",
            "supplier_portal_submission",
            result["id"],
            after={"supplier": supplier},
            reason=_redact(reason, fields.get("account_no")),
        )
        return {"changed": False, "proposal": None, "submission": result}

    return portal.replay(
        db,
        actor,
        f"staff-bank/{supplier}",
        key,
        [fields, reason.strip()],
        write,
        file=proof[1] if proof else None,
        policy_revision=version.revision if version is not None else None,
    )


def _row(db: Session, supplier: str, kind: str, identity: int, *, lock: bool = False) -> Any:
    statement = "select * from supplier_portal_submission where id = :i and supplier_code = :s and kind = :k"
    row = (
        db.execute(text(statement + (" for update" if lock else "")), {"i": identity, "s": supplier, "k": kind})
        .mappings()
        .first()
    )
    if row is None:
        raise portal.missing()
    return row


def review(db: Session, user_id: int, supplier: str, kind: str, identity: int) -> dict[str, Any]:
    suppliers.need_portal_finance(db, user_id)
    row = _row(db, supplier, kind, identity)
    path = f"/api/vendors/{supplier}/{kind}-submissions/{identity}/proof" if row["evidence_file_id"] else None
    result = {**_projection(row), "proof_path": path}
    if kind == "bank":
        version = policy_for(db, business_now().astimezone(IST).date())
        fields = row["protected_fields"]
        result.update(
            masked_account=_mask(crypto.decrypt(fields["account_no"]), version),
            ifsc=fields["ifsc"],
            proof_type=fields["proof_type"],
        )
    return result


def read_proof(
    db: Session, tenant: str, user_id: int, supplier: str, kind: str, identity: int
) -> tuple[bytes, str, str]:
    suppliers.need_portal_finance(db, user_id)
    row = _row(db, supplier, kind, identity)
    proof = db.execute(
        text("select storage_key, filename from document where id = :i and doc_type = 'portal_private_proof'"),
        {"i": row["evidence_file_id"]},
    ).first()
    if proof is None:
        raise portal.missing()
    try:
        encoded = storage.get_storage().get(tenant, proof.storage_key)
    except storage.StorageError:
        raise portal.missing() from None
    content = base64.b64decode(crypto.decrypt(encoded.decode()))
    audit.record(
        db,
        user(user_id),
        "supplier_portal.proof_read",
        "supplier_portal_submission",
        identity,
        after={"supplier": supplier, "evidence": row["evidence_file_id"]},
    )
    db.commit()
    return content, proof.filename, mimetypes.guess_type(proof.filename)[0] or "application/octet-stream"


def _redact(reason: str, account: str | None) -> str:
    return reason.strip().replace(account, "****") if account else reason.strip()


def _decision_row(
    db: Session, actor: Actor, supplier: str, kind: str, identity: int, revision: int, decision: str, reason: str
) -> Any:
    if actor.kind != "user":
        raise PortalError(403, "finance_required", "Finance verification is required")
    suppliers.need_portal_finance(db, int(actor.id))
    _lock_supplier(db, supplier)
    row = _row(db, supplier, kind, identity, lock=True)
    if row["revision"] != revision or row["state"] != "pending":
        raise portal.stale()
    if row["author"] == actor.identity:
        raise PortalError(403, "segregation_of_duties", "The submitter cannot review this submission")
    if decision not in ("verify", "reject") or not reason.strip():
        raise portal.invalid("A decision and reason are required")
    if decision == "verify" and row["evidence_file_id"] is None:
        raise portal.invalid("Verification requires a submitted proof")
    return row


def _finish(
    db: Session, actor: Actor, row: Any, decision: str, reason: str, *, now: datetime, evidence: dict[str, Any]
) -> dict[str, Any]:
    state = "verified" if decision == "verify" else "rejected"
    db.execute(
        text(
            "update supplier_portal_submission set state = :s, decided_at = :n, decision_by = :u, reason = :r "
            "where id = :i"
        ),
        {"s": state, "n": now, "u": int(actor.id), "r": reason, "i": row["id"]},
    )
    if row["task_id"]:
        with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
            tasks.complete_task(domain, row["task_id"], int(actor.id), now=now)
    audit.record(
        db,
        actor,
        f"supplier_portal.{row['kind']}_{state}",
        "supplier_portal_submission",
        row["id"],
        after={
            "supplier": row["supplier_code"],
            "proof": row["evidence_file_id"],
            "revision": row["revision"],
            **evidence,
        },
        reason=reason,
        rule_version=str(row["policy_revision"]),
    )
    return _projection({**row, "state": state})


def decide_bank(
    db: Session,
    finance_actor: Actor,
    supplier: str,
    submission_id: int,
    *,
    revision: int,
    decision: str,
    method: str | None,
    confirmed_account_no: str | None,
    reason: str,
) -> dict[str, Any]:
    row = _decision_row(db, finance_actor, supplier, "bank", submission_id, revision, decision, reason)
    fields = row["protected_fields"]
    account = crypto.decrypt(fields["account_no"])
    reason = _redact(_redact(reason, account), confirmed_account_no)
    now = business_now()
    version = policy_for(db, now.astimezone(IST).date())
    if decision == "verify":
        if method not in suppliers.verification_methods(db):
            raise portal.invalid("Select an approved verification method")
        if not confirmed_account_no or not hmac.compare_digest(account.encode(), confirmed_account_no.strip().encode()):
            raise portal.invalid("The account number on the proof does not match")
        portal.lock(db, keyed_hash(f"supplier bank:{account}"))
        _bank_fields(db, supplier, {"account_no": account, "ifsc": fields["ifsc"]})
        with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
            suppliers.promote_portal_bank(
                domain,
                supplier,
                account,
                fields["ifsc"],
                finance_actor,
                reason,
                str(method),
                row["evidence_file_id"],
                row["author"],
                now,
                version.policy.account_suffix_digits,
            )
            domain.commit()
    return _finish(
        db,
        finance_actor,
        row,
        decision,
        reason,
        now=now,
        evidence={"account": _mask(account, version), "method": method if decision == "verify" else None},
    )


def decide_document(
    db: Session, actor: Actor, supplier: str, identity: int, *, revision: int, decision: str, reason: str
) -> dict[str, Any]:
    row = _decision_row(db, actor, supplier, "document", identity, revision, decision, reason)
    evidence: dict[str, Any] = {}
    if decision == "verify":
        fields = row["protected_fields"]
        expires = date.fromisoformat(fields["expires_on"]) if fields.get("expires_on") else None
        with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
            doc_id = documents_and_contracts.add_document(
                domain,
                supplier,
                fields["document_type"],
                None,
                None,
                expires,
                0,
            )
            documents_and_contracts.set_verified(domain, supplier, doc_id, True, int(actor.id))
        evidence["supplier_document_id"] = doc_id
    return _finish(db, actor, row, decision, reason.strip(), now=business_now(), evidence=evidence)
