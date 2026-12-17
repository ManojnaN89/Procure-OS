"""Creating and maintaining supplier records: the onboarding form, edits, and bank details.

A new supplier is always saved as a draft: it cannot be used until its documents are verified and the purchase manager
activates it (see supplier_status.py). A new bank account for a supplier in use is a candidate, entered by the buyer (or,
from step 9, by the supplier with its proof): the verified account in force is still the one paid into until Finance,
the person responsible for payments, checks the candidate against a cancelled cheque or the bank's letter and makes it
live, alone and logged (D61). Every write is audited; an account number is only ever logged by its last four digits.
"""

import hashlib
from dataclasses import dataclass
from typing import Any, TypedDict

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import supplier_master as rules
from p2p.formulas.calendar import business_today
from p2p.invoices import runs
from p2p.platform import audit, company_state, files, outbox, permissions, proposals, settings
from p2p.platform.sod import Actor, user

IDENTITY_FIELDS = (
    "legal_name", "trade_name", "legal_form", "pan", "gst_reg_type", "gstin", "msme_category", "udyam_no",
    "agreed_payment_days", "payment_terms_code",
)  # fmt: skip
FROZEN_WHEN_IN_USE = (
    "pan",
    "gstin",
    "gst_reg_type",
    "msme_category",
    "udyam_no",
)  # these decide which documents are needed


class SupplierError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # the HTTP answer, when the words alone do not say it


def _terms(db: Session) -> set[str]:
    return {str(r[0]) for r in db.execute(text("select code from payment_terms"))}


def _refuse(problems: dict[str, str]) -> None:
    if problems:
        raise SupplierError("; ".join(f"{k}: {v}" for k, v in problems.items()))


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    out = {k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()}
    for key in ("pan", "gstin", "udyam_no", "ifsc"):
        if out.get(key):
            out[key] = str(out[key]).upper()
    if out.get("email"):
        out["email"] = str(out["email"]).lower()
    return out


def not_rejected(code_column: str) -> str:
    """SQL: the supplier in `code_column` is not one whose registration Finance rejected. A rejected registration stays
    on record but is never a duplicate or a related party of a new one, so the Buyer may invite the same PAN again
    (owner, 12 Dec)."""
    return (
        f"not exists (select 1 from supplier_invitation ri where ri.supplier_code = {code_column} "  # noqa: S608 - a fixed column
        "and ri.status = 'rejected')"
    )


def rejected_codes(db: Session) -> set[str]:
    """The suppliers whose registration Finance rejected."""
    return {
        str(r[0])
        for r in db.execute(text("select supplier_code from supplier_invitation where status = 'rejected'"))
        if r[0]
    }


def _duplicate_of(db: Session, data: dict[str, Any], own: str | None = None) -> str | None:
    """A supplier that already has this GSTIN, this PAN (one PAN is one legal person, whatever the name: a blocked
    supplier does not come back under another name, D-03 R7) or this bank account. A rejected registration is none."""
    live = " and " + not_rejected("supplier.code")
    checks = []
    if data.get("gstin"):
        checks.append(("select code from supplier where gstin = :v and code <> :o" + live, data["gstin"], "GSTIN"))  # noqa: S608
    if data.get("pan"):
        checks.append(("select code from supplier where pan = :v and code <> :o" + live, data["pan"], "PAN"))  # noqa: S608
    if data.get("account_no"):
        checks.append((
            "select supplier_code from supplier_bank_account where account_no = :v and supplier_code <> :o and "  # noqa: S608
            + not_rejected("supplier_bank_account.supplier_code"),
            data["account_no"], "bank account",
        ))  # fmt: skip
    for sql, value, what in checks:
        found = db.execute(text(sql), {"v": value, "n": data.get("legal_name"), "o": own or ""}).scalar()
        if found:
            return f"{found} already has this {what}"
    return None


def additions_by(db: Session, user_id: int, code: str | None = None) -> set[str]:
    """The audit trail identifies who created a supplier, including single-file and folder imports."""
    return set(
        db.scalars(
            text("""
                select entity_id from audit_event
                where entity = 'supplier' and actor_type = 'user' and actor_id = :user_id
                and entity_id = coalesce(:code, entity_id)
                and (action in ('supplier.create', 'supplier.prospect_add', 'masters.row_add')
                     or (action = 'erp.master' and before is null))
                """),
            {"user_id": str(user_id), "code": code},
        )
    )


def create_supplier(db: Session, data: dict[str, Any], user_id: int) -> str:
    """Save a new supplier as a draft with its registered address, primary contact and bank account."""
    data = _clean(data)
    problems = {**rules.check_identity(data, _terms(db)), **rules.check_contact(data)}
    wants_bank = bool(data.get("account_no") or data.get("ifsc"))
    if wants_bank:
        problems.update(rules.check_bank(data))
    _refuse(problems)
    dup = _duplicate_of(db, data)
    if dup:
        raise SupplierError(f"possible duplicate: {dup}")
    code = rules.next_code([str(r[0]) for r in db.execute(text("select code from supplier"))])
    gstin = data.get("gstin") or None
    state = rules.state_for(gstin, data.get("state_code"))
    db.execute(
        text(
            "insert into supplier (code, legal_name, trade_name, legal_form, pan, gst_reg_type, gstin, state_code, "
            "msme_category, udyam_no, agreed_payment_days, payment_terms_code, status, registered_by) values "
            "(:c, :ln, :tn, :lf, :pan, :gt, :gstin, :st, :msme, :ud, :days, :terms, 'draft', :by)"
        ),
        {
            "c": code, "ln": data["legal_name"], "tn": data.get("trade_name") or data["legal_name"],
            "lf": data.get("legal_form") or None, "pan": data["pan"], "gt": data.get("gst_reg_type") or "unregistered",
            "gstin": gstin, "st": state, "msme": data.get("msme_category") or "none", "ud": data.get("udyam_no") or None,
            "days": int(data["agreed_payment_days"]) if data.get("agreed_payment_days") not in (None, "") else None,
            "terms": data.get("payment_terms_code") or None, "by": user(user_id).identity,
        },
    )  # fmt: skip
    if data.get("address") or data.get("city") or data.get("pincode"):
        db.execute(
            text(
                "insert into supplier_address (supplier_code, type, gstin, address, city, state_code, pincode) "
                "values (:c, 'registered', :g, :a, :ci, :st, :pin)"
            ),
            {
                "c": code, "g": gstin, "a": data.get("address"), "ci": data.get("city"), "st": state,
                "pin": data.get("pincode"),
            },
        )  # fmt: skip
    if data.get("email") or data.get("phone") or data.get("contact_name"):
        db.execute(
            text(
                "insert into supplier_contact (supplier_code, name, role, email, phone, is_primary) "
                "values (:c, :n, 'sales', :e, :p, true)"
            ),
            {"c": code, "n": data.get("contact_name") or "Sales Desk", "e": data.get("email"), "p": data.get("phone")},
        )
    if wants_bank:
        db.execute(
            text(
                "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified, submitted_by) "
                "values (:c, :b, :a, :i, false, :u)"
            ),
            {"c": code, "b": str(data["ifsc"])[:4], "a": data["account_no"], "i": data["ifsc"], "u": str(user_id)},
        )
    audit.record(
        db, user(user_id), "supplier.create", "supplier", code,
        after={"legal_name": data["legal_name"], "gstin": gstin, "pan": data["pan"], "status": "draft"},
    )  # fmt: skip
    db.commit()
    return code


def update_supplier(db: Session, code: str, data: dict[str, Any], user_id: int) -> list[str]:
    """Change names, terms and contact at any time; PAN, GST and MSME status only while the supplier is a draft."""
    row = db.execute(text("select * from supplier where code = :c for update"), {"c": code}).mappings().first()
    if row is None:
        raise SupplierError(f"supplier {code} does not exist")
    data = _clean(data)
    merged = {**{k: row[k] for k in IDENTITY_FIELDS}, **{k: v for k, v in data.items() if k in IDENTITY_FIELDS}}
    changed = [k for k in IDENTITY_FIELDS if k in data and str(data[k] or "") != str(row[k] or "")]
    if row["status"] != "draft":
        frozen = [k for k in changed if k in FROZEN_WHEN_IN_USE]
        if frozen:
            raise SupplierError(
                f"{', '.join(frozen)} cannot be changed while the supplier is {row['status']}: "
                "put it back under review first (that needs another person's approval)"
            )
    contact_keys = [k for k in ("email", "phone", "contact_name") if k in data]
    problems = {**rules.check_identity(merged, _terms(db)), **rules.check_contact(data)}
    _refuse(problems)
    dup = _duplicate_of(db, {k: merged.get(k) for k in ("gstin", "pan", "legal_name")}, own=code)
    if dup and any(k in changed for k in ("gstin", "pan", "legal_name")):
        raise SupplierError(f"possible duplicate: {dup}")
    before = {k: str(row[k]) if row[k] is not None else None for k in changed}
    if changed:
        sets = ", ".join(f"{k} = :{k}" for k in changed)
        params = {k: (data[k] or None) for k in changed}
        if "gstin" in changed:
            sets += ", state_code = :st"
            params["st"] = rules.state_for(data["gstin"] or None, row["state_code"])
        if set(changed) & {"legal_name", "legal_form", "pan", "gst_reg_type", "gstin"}:
            sets += (
                ", identity_checked_at = null, identity_checked_by = null, identity_method = null"
                ", identity_document_ids = null, identity_note = null"
            )
        db.execute(text(f"update supplier set {sets} where code = :c"), {**params, "c": code})  # noqa: S608 - fixed column names
    if contact_keys:
        primary = db.execute(
            text(
                "select id from supplier_contact where supplier_code = :c order by is_primary desc nulls last, id limit 1"
            ),
            {"c": code},
        ).scalar()
        values = {"name": data.get("contact_name"), "email": data.get("email"), "phone": data.get("phone")}
        if primary is None:
            db.execute(
                text(
                    "insert into supplier_contact (supplier_code, name, role, email, phone, is_primary) "
                    "values (:c, :n, 'sales', :e, :p, true)"
                ),
                {"c": code, "n": values["name"] or "Sales Desk", "e": values["email"], "p": values["phone"]},
            )
        else:
            for key, column in (("contact_name", "name"), ("email", "email"), ("phone", "phone")):
                if key in data:
                    db.execute(
                        text(f"update supplier_contact set {column} = :v where id = :i"),  # noqa: S608 - fixed column names
                        {"v": data[key] or None, "i": primary},
                    )
        changed += contact_keys
    if changed:
        audit.record(
            db, user(user_id), "supplier.update", "supplier", code, before=before,
            after={k: data.get(k) for k in changed},
        )  # fmt: skip
    db.commit()
    return changed


def change_bank(db: Session, code: str, data: dict[str, Any], actor: Actor, reason: str) -> dict[str, Any]:
    """The staff bank entry (kept for the supplier screens). A draft supplier's account is simply set, unverified. For a
    supplier in use it becomes a pending candidate that Finance verifies and makes live (D61); the verified account in
    force stays the one paid into until then."""
    data = _clean(data)
    _refuse(rules.check_bank(data))
    status = db.execute(text("select status from supplier where code = :c for update"), {"c": code}).scalar()
    if status is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    if status == "draft":
        _lock_account(db, str(data["account_no"]))
        dup = _duplicate_of(db, {"account_no": data["account_no"]}, own=code)
        if dup:
            raise SupplierError(f"possible duplicate: {dup}")
        old = _install(db, code, str(data["account_no"]), str(data["ifsc"]), actor, "set while the supplier is a draft")
        _proof_again(db, code)
        _audit_bank(db, actor, "supplier.bank_change", code, old, str(data["account_no"]), str(data["ifsc"]), reason)
        db.commit()
        return {"changed": True, "proposal": None, "candidate": None}
    if not reason.strip():
        raise SupplierError("a reason is needed to change the bank account of a supplier in use")
    made = submit_bank(
        db, outbox.tenant_of(db), code, actor, str(data["account_no"]), str(data["ifsc"]), reason, channel="staff"
    )
    return {"changed": False, "proposal": None, "candidate": made["candidate_id"], "status": made["status"]}


def _install(
    db: Session, code: str, account_no: str, ifsc: str, actor: Actor, why: str, submitted_by: str | None = None
) -> list[str]:
    """The new account replaces the old one, unverified; the supplier's payments still waiting in a run leave it (a bank
    file already made for that run is voided). Returns the old accounts, masked. The caller writes the audit row."""
    old = db.execute(
        text("select account_no, ifsc from supplier_bank_account where supplier_code = :c order by id"), {"c": code}
    ).all()
    # a payment waiting in a run holds its account (payment.bank_account_id): it leaves the run first
    runs.take_out_supplier(db, code, actor, f"the bank account of {code} changed: {why}")
    db.execute(
        text(
            "delete from supplier_bank_account a where a.supplier_code = :c "
            "and not exists (select 1 from payment p where p.bank_account_id = a.id)"
        ),
        {"c": code},
    )
    values = {"c": code, "b": ifsc[:4], "a": account_no, "i": ifsc, "u": submitted_by or actor.id}
    if (
        db.execute(
            text(
                "update supplier_bank_account set bank_code = :b, account_no = :a, ifsc = :i, verified = false, "
                "submitted_by = :u, verified_on = null, verification_method = null, evidence_document_id = null, "
                "verified_by = null, verified_at = null, changed_on = null where supplier_code = :c"  # a paid payment keeps pointing at its row
            ),
            values,
        ).rowcount  # type: ignore[attr-defined]
        == 0
    ):
        db.execute(
            text(
                "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified, submitted_by) "
                "values (:c, :b, :a, :i, false, :u)"
            ),
            values,
        )
    return [f"{mask(a)} {i}" for a, i in old]


def _proof_again(db: Session, code: str) -> None:
    """The bank proof on file belonged to the old account: it must be checked again against the new one."""
    db.execute(
        text(
            "update supplier_document set verified = false where supplier_code = :c and doc_type = 'cancelled_cheque'"
        ),
        {"c": code},
    )


def _audit_bank(
    db: Session, actor: Actor, action: str, code: str, old: list[str], account_no: str, ifsc: str, reason: str,
    **more: Any,
) -> None:  # fmt: skip
    audit.record(
        db, actor, action, "supplier", code, before={"accounts": old},
        after={"account": f"{mask(account_no)} {ifsc}", **more}, reason=reason,
    )  # fmt: skip


# ---- verifying a bank account -----------------------------------------------------------------

DEFAULT_METHODS = "cancelled_cheque,bank_letter"
CHANNELS = ("staff", "portal")


@dataclass(frozen=True)
class Evidence:
    """The proof an account was checked against: a scan of the cancelled cheque, the bank's letter, a penny-drop result."""

    tenant: str
    data: bytes
    filename: str
    content_type: str


def mask(account_no: object, suffix_digits: int = 4) -> str:
    """Only the last four digits of an account number are shown in a list or kept in the audit log."""
    number = str(account_no)
    visible = min(suffix_digits, len(number) - 1)
    return "****" + (number[-visible:] if visible > 0 else "")


def validate_portal_bank(db: Session, code: str, fields: dict[str, Any]) -> tuple[str, str]:
    clean = _clean(fields)
    _refuse(rules.check_bank(clean))
    if _duplicate_of(db, {"account_no": clean["account_no"]}, own=code):
        raise SupplierError("The account is already registered")
    return str(clean["account_no"]), str(clean["ifsc"])


def portal_finance_assignee(db: Session) -> int:
    from p2p.agents.capabilities import active_people  # noqa: PLC0415

    active = active_people(company_state.slug_of_session(db))
    for identity in sorted(active):
        if is_finance(db, identity):
            return identity
    raise SupplierError("The company has no Finance verifier")


def verification_methods(db: Session) -> list[str]:
    """The ways an account may be verified: the setting `bank_verification_methods`, a comma-separated list."""
    words = settings.value(db, "bank_verification_methods", DEFAULT_METHODS).split(",")
    return [w.strip() for w in words if w.strip()]


def is_finance(db: Session, user_id: int) -> bool:
    """The person responsible for payments (D61): the Finance role, holding `supplier.verify_bank`. A stray grant of
    the permission to another role does not make its holders Finance."""
    return bool(
        db.execute(
            text(
                "select 1 from user_role ur join role_permission rp on rp.role = ur.role "
                "where ur.user_id = :u and ur.role = 'Finance' and rp.action = 'supplier.verify_bank' limit 1"
            ),
            {"u": user_id},
        ).first()
    )


def _need_finance(db: Session, user_id: int) -> None:
    if not is_finance(db, user_id):
        raise SupplierError("only Finance verifies a supplier's bank account and makes it live", 403)


def _save(db: Session, evidence: Evidence, user_id: int | None, linked_type: str, linked_id: str) -> int:
    if not evidence.data:
        raise SupplierError("the proof the account was checked against is needed")
    return files.save_file(
        db, evidence.tenant, evidence.data, filename=evidence.filename, content_type=evidence.content_type,
        doc_type="bank_verification", uploaded_by=user_id, linked_type=linked_type, linked_id=linked_id, commit=False,
    ).id  # fmt: skip


def verify_bank(
    db: Session, code: str, account_id: int, method: str, evidence: Evidence, user_id: int
) -> dict[str, Any]:
    """Finance checks an unverified account (a draft supplier's, or one entered before D61) against its proof. Until
    then the supplier is never put in a payment run."""
    _need_finance(db, user_id)
    _need_bank_method(db, method)
    result = _verify_bank(db, code, account_id, method, evidence, user_id)
    db.commit()
    return result


def _need_bank_method(db: Session, method: str) -> None:
    methods = verification_methods(db)
    if method not in methods:
        raise SupplierError(f"the method must be one of {', '.join(methods)}")


def _verify_bank(
    db: Session,
    code: str,
    account_id: int,
    method: str,
    evidence: Evidence,
    user_id: int,
    *,
    revision: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    row = db.execute(
        text(
            "select account_no, submitted_by, coalesce(verified, false), xmin::text from supplier_bank_account "
            "where id = :i and supplier_code = :c for update"
        ),
        {"i": account_id, "c": code},
    ).first()
    if row is None:
        raise SupplierError(f"bank account {account_id} of {code} does not exist", 404)
    if row[2]:
        raise SupplierError("this bank account is already verified", 409)
    if revision is not None and revision != row[3]:
        raise SupplierError("Bank details changed. Review the current account and try again.", 409)
    if _entered_bank(row[1], user_id):
        raise SupplierError(
            "segregation of duties: the person who entered or asked for a bank account cannot verify it", 403
        )
    saved = _save(db, evidence, user_id, "supplier_bank_account", str(account_id))
    db.execute(
        text(
            "update supplier_bank_account set verified = true, verified_on = :d, verified_at = now(), verified_by = :u, "
            "verification_method = :m, evidence_document_id = :f where id = :i"
        ),
        {"d": business_today(), "u": str(user_id), "m": method, "f": saved, "i": account_id},
    )
    audit.record(
        db, user(user_id), "supplier.bank_verify", "supplier", code, before={"verified": False},
        after={"account": mask(row[0]), "method": method, "evidence": saved}, reason=note or None,
    )  # fmt: skip
    return {"verified": True, "method": method, "evidence": saved}


def _entered_bank(submitted_by: str | None, user_id: int) -> bool:
    return bool(submitted_by and submitted_by.removeprefix("user:") == str(user_id))


_BANK_PENDING = (
    "supplier_bank_account b join supplier s on s.code = b.supplier_code "
    "where b.verified is not true and nullif(trim(b.account_no), '') is not null"
)


def bank_verification_count(db: Session) -> int:
    return int(db.execute(text(f"select count(*) from {_BANK_PENDING}")).scalar_one())  # noqa: S608


class PendingBank(TypedDict):
    id: int
    code: str
    name: str
    account: str
    ifsc: str | None
    revision: str
    can_verify: bool


def pending_bank_verifications(db: Session, user_id: int) -> list[PendingBank]:
    _need_finance(db, user_id)
    return [
        {"id": account_id, "code": code, "name": name, "account": mask(account), "ifsc": ifsc,
         "revision": revision, "can_verify": not _entered_bank(submitted_by, user_id)}
        for account_id, code, name, account, ifsc, revision, submitted_by in db.execute(
            text(
                "select b.id, s.code, coalesce(s.trade_name, s.legal_name, s.code), b.account_no, "  # noqa: S608
                f"b.ifsc, b.xmin::text, b.submitted_by from {_BANK_PENDING} order by s.code, b.id"
            )
        )
    ]  # fmt: skip


MAX_BANK_BATCH = 20


@dataclass(frozen=True)
class BankVerification:
    code: str
    account_id: int
    revision: str
    evidence: Evidence


class BankVerificationResult(TypedDict):
    code: str
    id: int
    verified: bool
    reason: str | None


def verify_banks(
    db: Session, accounts: list[BankVerification], method: str, user_id: int, *, note: str = ""
) -> list[BankVerificationResult]:
    """Verify each selected account against its own proof and report any refusals."""
    _need_finance(db, user_id)
    _need_bank_method(db, method)
    if not 1 <= len(accounts) <= MAX_BANK_BATCH or len({a.account_id for a in accounts}) != len(accounts):
        raise SupplierError(f"select between 1 and {MAX_BANK_BATCH} different bank accounts")
    results: list[BankVerificationResult] = []
    # Stable lock order for simultaneous batches.
    for account in sorted(accounts, key=lambda entry: entry.account_id):
        reason = None
        try:
            with db.begin_nested():
                _verify_bank(
                    db,
                    account.code,
                    account.account_id,
                    method,
                    account.evidence,
                    user_id,
                    revision=account.revision,
                    note=note,
                )
        except SupplierError as exc:
            reason = str(exc)
        results.append({"code": account.code, "id": account.account_id, "verified": reason is None, "reason": reason})
    db.commit()
    return results


# ---- bank candidates: entered by the buyer or the supplier, made live by Finance (D61) -------------------------------

# a bank change used to be a proposal another person approved (D-22): old ones are read, never run
proposals.retire("supplier.set_bank", "a new bank account is a candidate that Finance verifies and makes live (D61)")


def _supplier_locked(db: Session, code: str) -> str:
    status = db.execute(text("select status from supplier where code = :c for update"), {"c": code}).scalar()
    if status is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    return str(status)


def _lock_account(db: Session, account_no: str) -> None:
    key = hashlib.sha256(account_no.encode()).hexdigest()
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"supplier-bank:{key}"})


def submit_bank(
    db: Session,
    tenant: str,
    code: str,
    actor: Actor,
    account_no: str,
    ifsc: str,
    reason: str,
    *,
    channel: str,
    evidence: Evidence | None = None,
    private_proof_id: int | None = None,
) -> dict[str, Any]:
    """A new bank account for a supplier, pending until Finance verifies it. A pending one it replaces is superseded
    (kept, with its status). The buyer enters it on the supplier's page; a supplier from the portal (step 9) must attach
    the proof and be the supplier it names. Commits; returns the candidate."""
    if channel not in CHANNELS:
        raise SupplierError(f"the channel must be one of {', '.join(CHANNELS)}")
    if not (reason or "").strip():
        raise SupplierError("a reason is needed")
    data = _clean({"account_no": account_no, "ifsc": ifsc})
    _refuse(rules.check_bank(data))
    _supplier_locked(db, code)
    if channel == "staff":
        if actor.kind != "user" or not permissions.can_anywhere(db, int(actor.id), "supplier.propose"):
            raise SupplierError("only a buyer enters a supplier's bank details", 403)
    elif actor.kind != "supplier" or actor.id != code or (evidence is None and private_proof_id is None):
        raise SupplierError("a supplier enters its own bank details, with the proof attached", 403)
    dup = _duplicate_of(db, {"account_no": data["account_no"]}, own=code)
    if dup:
        raise SupplierError(
            "The account is already registered" if channel == "portal" else f"possible duplicate: {dup}"
        )
    superseded = [
        int(r[0])
        for r in db.execute(
            text(
                "update supplier_bank_candidate set status = 'superseded', decided_at = now() "
                "where supplier_code = :c and status = 'pending' returning id"
            ),
            {"c": code},
        )
    ]
    uploader = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
    if (
        private_proof_id is not None
        and not db.execute(
            text("select 1 from document where id = :id and doc_type = 'portal_private_proof'"),
            {"id": private_proof_id},
        ).scalar()
    ):
        raise SupplierError("The bank proof file is missing")
    evidence_id = _save(db, evidence, uploader, "supplier", code) if evidence is not None else private_proof_id
    reason = reason.strip().replace(str(data["account_no"]), "****")
    cid = int(
        db.execute(
            text(
                "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, "
                "evidence_document_id, reason, status) values (:c, :a, :i, :u, :ch, :e, :r, 'pending') returning id"
            ),
            {
                "c": code, "a": data["account_no"], "i": data["ifsc"], "u": actor.id, "ch": channel, "e": evidence_id,
                "r": reason.strip(),
            },
        ).scalar_one()
    )  # fmt: skip
    audit_actor = Actor("service", actor.identity.removeprefix("service:")) if channel == "portal" else actor
    audit.record(
        db, audit_actor, "supplier.bank_candidate", "supplier", code,
        after={"candidate": cid, "account": f"{mask(data['account_no'])} {data['ifsc']}", "channel": channel,
               "evidence": evidence_id, "superseded": superseded},
        reason=reason.strip(),
    )  # fmt: skip
    if superseded:
        from p2p.suppliers import portal_details  # noqa: PLC0415

        portal_details.sync_bank_reviews(db, superseded, audit_actor, "superseded")
    db.commit()
    return {"candidate_id": cid, "status": "pending", "account_mask": mask(data["account_no"])}


def verify_candidate(
    db: Session,
    tenant: str,
    code: str,
    candidate_id: int,
    user_id: int,
    method: str,
    *,
    evidence: Evidence | None = None,
) -> dict[str, Any]:
    """Finance checks the candidate against a cancelled cheque or the bank's letter (uploaded now or attached when it
    was entered) and makes it the live account, alone, in one step (D61). The supplier and the candidate are locked, so
    of two racing verifications or a verification racing a newer candidate exactly one wins; the other gets a 409.
    Payments of the supplier waiting in a run leave it before any later file can use the old details. Commits."""
    _supplier_locked(db, code)
    row = db.execute(
        text(
            "select account_no, ifsc, submitted_by, status, evidence_document_id, reason from supplier_bank_candidate "
            "where id = :i and supplier_code = :c for update"
        ),
        {"i": candidate_id, "c": code},
    ).first()
    if row is None:
        raise SupplierError(f"bank candidate {candidate_id} of {code} does not exist", 404)
    _need_finance(db, user_id)
    if row[3] != "pending":
        raise SupplierError(f"bank candidate {candidate_id} is {row[3]}; only a pending one is made live", 409)
    methods = verification_methods(db)
    if method not in methods:
        raise SupplierError(f"the method must be one of {', '.join(methods)}")
    asked = db.execute(
        text("select 1 from bank_details_link where candidate_id = :i and asked_by in (:u, :pu) limit 1"),
        {"i": candidate_id, "u": str(user_id), "pu": f"user:{user_id}"},
    ).first()  # who sent the supplier the bank-details link asked for this account (owner, 12 Dec)
    if row[2] == str(user_id) or asked:
        raise SupplierError(
            "segregation of duties: the person who entered or asked for a bank account cannot verify it", 403
        )
    if evidence is not None:
        evidence_id = _save(db, evidence, user_id, "supplier_bank_candidate", str(candidate_id))
    elif row[4] is not None:
        evidence_id = int(row[4])
    else:
        raise SupplierError("a cancelled cheque or the bank's letter is needed to verify the account")
    _lock_account(db, str(row[0]))
    dup = _duplicate_of(db, {"account_no": row[0]}, own=code)
    if dup:
        raise SupplierError(f"possible duplicate: {dup}", 409)
    actor = user(user_id)
    old = _install(db, code, str(row[0]), str(row[1]), actor, "Finance made a new account live", str(row[2]))
    account_id = int(
        db.execute(
            text(
                "update supplier_bank_account set verified = true, verified_on = :d, verified_at = now(), "
                "verified_by = :u, verification_method = :m, evidence_document_id = :f, changed_on = :ch "
                "where supplier_code = :c and account_no = :a returning id"
            ),
            {
                "d": business_today(), "u": str(user_id), "m": method, "f": evidence_id, "c": code, "a": row[0],
                "ch": business_today() if old else None,  # a supplier's first account is no change (L3-67)
            },
        ).scalars().first()
        or 0
    )  # fmt: skip
    db.execute(
        text(
            "update supplier_bank_candidate set status = 'live', decided_at = now(), decided_by = :u, "
            "evidence_document_id = :f, account_id = :acc where id = :i"
        ),
        {"u": str(user_id), "f": evidence_id, "acc": account_id, "i": candidate_id},
    )
    _audit_bank(
        db, actor, "supplier.bank_live", code, old, str(row[0]), str(row[1]), str(row[5]),
        candidate=candidate_id, method=method, evidence=evidence_id,
    )  # fmt: skip
    from p2p.suppliers import portal_details  # noqa: PLC0415

    portal_details.sync_bank_reviews(db, [candidate_id], actor, "verified")
    db.commit()
    return {"candidate_id": candidate_id, "status": "live", "account_id": account_id, "evidence_id": evidence_id}


def reject_candidate(db: Session, code: str, candidate_id: int, user_id: int, reason: str) -> None:
    _need_finance(db, user_id)
    _supplier_locked(db, code)
    row = db.execute(
        text(
            "select status, submitted_by from supplier_bank_candidate where supplier_code = :c and id = :i for update"
        ),
        {"c": code, "i": candidate_id},
    ).first()
    if row is None:
        raise SupplierError("The bank candidate was not found", 404)
    if row.status != "pending":
        raise SupplierError("Only a pending bank candidate can be rejected", 409)
    if row.submitted_by == str(user_id):
        raise SupplierError("The submitter cannot review this bank candidate", 403)
    if not reason.strip():
        raise SupplierError("A rejection reason is required")
    db.execute(
        text(
            "update supplier_bank_candidate set status = 'rejected', decided_at = now(), decided_by = :u where id = :i"
        ),
        {"u": str(user_id), "i": candidate_id},
    )
    audit.record(
        db, user(user_id), "supplier.bank_rejected", "supplier", code, after={"candidate": candidate_id}, reason=reason
    )
    from p2p.suppliers import portal_details  # noqa: PLC0415

    portal_details.sync_bank_reviews(db, [candidate_id], user(user_id), "rejected")


def candidates(db: Session, code: str) -> list[dict[str, Any]]:
    """The supplier's bank candidates, newest first, account numbers masked."""
    if db.execute(text("select 1 from supplier where code = :c"), {"c": code}).first() is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    return [
        {
            "candidate_id": int(r[0]), "status": str(r[1]), "account_mask": mask(r[2]),
            "submitted_at": r[3].isoformat() if r[3] else None, "evidence_id": r[4],
        }
        for r in db.execute(
            text(
                "select id, status, account_no, submitted_at, evidence_document_id from supplier_bank_candidate "
                "where supplier_code = :c order by id desc"
            ),
            {"c": code},
        )
    ]  # fmt: skip


def http_status(exc: SupplierError) -> int:
    """The HTTP answer for a refusal: its own status when it has one, else from its words (the older refusals)."""
    if exc.status is not None:
        return exc.status
    message = str(exc)
    if "does not exist" in message:
        return 404
    if message.startswith("segregation"):
        return 403
    return 409 if message.startswith(("possible duplicate", "this bank account is already")) else 422


# ---- the supplier's registered contacts (D53) ------------------------------------------------------------------------


def order_contact(db: Session, supplier_code: str) -> tuple[str, str | None] | None:
    """The contact orders, revisions, chasers and reminders go to: the primary contact, else the first with an email.
    Address and name; None when the supplier has no address on file."""
    row = db.execute(
        text(
            "select email, name from supplier_contact where supplier_code = :c and email is not null "
            "order by is_primary desc nulls last, id limit 1"
        ),
        {"c": supplier_code},
    ).first()
    return (str(row[0]), row[1]) if row else None


def is_contact(db: Session, supplier_code: str, address: str | None) -> bool:
    """The address is a current registered contact of the supplier."""
    return bool(address) and bool(
        db.execute(
            text("select 1 from supplier_contact where supplier_code = :c and lower(email) = lower(:a)"),
            {"c": supplier_code, "a": str(address).strip()},
        ).first()
    )


def registered_sender(
    db: Session, address: str, supplier_codes: list[str], statuses: tuple[str, ...] | None = None
) -> list[tuple[str, int]]:
    """The suppliers among `supplier_codes` (of the given statuses) that have `address` as a registered contact, with
    the contact's id; the address a mail was sent to identifies nobody by itself (D53). Empty when none."""
    if not address or not supplier_codes:
        return []
    rows = db.execute(
        text(
            "select c.supplier_code, min(c.id) from supplier_contact c join supplier s on s.code = c.supplier_code "
            "where lower(c.email) = :a and c.supplier_code = any(:codes) "
            "and (cast(:st as text[]) is null or s.status = any(cast(:st as text[]))) "
            "group by c.supplier_code order by c.supplier_code"
        ),
        {"a": address.strip().lower(), "codes": list(supplier_codes), "st": list(statuses) if statuses else None},
    ).all()
    return [(str(r[0]), int(r[1])) for r in rows]
