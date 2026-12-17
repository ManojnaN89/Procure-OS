"""Bank details from a cancelled cheque, a bank's letter or a typed form: a draft a person confirms.

The document is read on our server by code (`platform/line_ocr.py`, `formulas/bank_details.py`) and never sent to an AI
model. The result is a draft: account number, IFSC, holder, bank and branch, with the form checks and the holder's name
set against the supplier's legal name (match, partial or mismatch). The buyer confirms it into the supplier bank change
(`suppliers.submit_bank`); Finance can check a pending change against the document that came with it. Reading writes
only an audit row, with the account number masked.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import bank_details as rules
from p2p.formulas import supplier_master
from p2p.masters.suppliers import SupplierError, mask
from p2p.platform import audit, line_ocr, storage
from p2p.platform.sod import user

TYPED_FIELDS = ("account_no", "ifsc", "holder_name", "bank_name", "branch")


def _names(db: Session, code: str) -> list[str]:
    row = db.execute(text("select legal_name, trade_name from supplier where code = :c"), {"c": code}).first()
    if row is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    return [str(n) for n in row if n]


def _read(data: bytes, filename: str) -> list[str]:
    try:
        return line_ocr.read_lines(data, filename)
    except line_ocr.UnreadableDocument as exc:
        raise SupplierError(str(exc), 422) from None


def _draft(db: Session, code: str, lines: list[str], typed: dict[str, str]) -> dict[str, Any]:
    """What the lines say, with what a person typed taking the place of what was found, then checked."""
    found = rules.read_lines(lines)
    pick = {f: (typed.get(f) or "").strip() or getattr(found, f) for f in TYPED_FIELDS}
    if typed.get("ifsc"):
        pick["ifsc"] = typed["ifsc"].strip().upper()
    problems = supplier_master.check_bank({"account_no": pick["account_no"], "ifsc": pick["ifsc"]})
    name = rules.name_verdict(pick["holder_name"], _names(db, code))
    banks = [(str(n), str(p or "")) for n, p in db.execute(text("select name, ifsc_prefix from bank"))]
    wrong_bank = rules.ifsc_bank_note(pick["bank_name"], pick["ifsc"], banks)
    return {
        **pick,
        "micr": found.micr,
        "account_candidates": [mask(a) for a in found.account_candidates],
        "problems": problems,
        "notes": [*found.notes, *([wrong_bank] if wrong_bank else [])],
        "name_check": name,
        "from_document": bool(lines),
        "ready": not problems and name["verdict"] in ("match", "partial"),
    }


def read_proof(
    db: Session, code: str, data: bytes | None, filename: str | None, typed: dict[str, str], user_id: int
) -> dict[str, Any]:
    """The draft for a supplier from an uploaded proof and/or typed fields. A typed field wins over a found one."""
    if not data and not any(typed.get(f) for f in TYPED_FIELDS):
        raise SupplierError("upload the cancelled cheque or the bank's letter, or type the details")
    lines = _read(data, filename or "proof.png") if data else []
    draft = _draft(db, code, lines, typed)
    audit.record(
        db, user(user_id), "supplier.bank_document_read", "supplier", code,
        after={
            "file": filename if data else None,
            "account": mask(draft["account_no"]) if draft["account_no"] else None,
            "ifsc": draft["ifsc"], "name_check": draft["name_check"]["verdict"], "problems": sorted(draft["problems"]),
        },
    )  # fmt: skip
    db.commit()
    return draft


def check_candidate(db: Session, tenant: str, code: str, candidate_id: int, user_id: int) -> dict[str, Any]:
    """For Finance: can the account number and the IFSC of a pending change be read on the document that came with it,
    and does the holder's name fit the supplier's. The verdict is shown to the person; making it live stays theirs."""
    row = db.execute(
        text(
            "select c.account_no, c.ifsc, d.filename, d.storage_key, d.linked_type from supplier_bank_candidate c "
            "left join document d on d.id = c.evidence_document_id where c.id = :i and c.supplier_code = :c"
        ),
        {"i": candidate_id, "c": code},
    ).first()
    if row is None:
        raise SupplierError(f"bank candidate {candidate_id} of {code} does not exist", 404)
    if row[3] is None:
        raise SupplierError("this change has no document to check against", 409)
    lines = _read(storage.get_storage().get(tenant, row[3]), str(row[2]))
    found = rules.found_on_document(lines, str(row[0]), str(row[1]))
    draft = rules.read_lines(lines)
    name = rules.name_verdict(draft.holder_name, _names(db, code))
    result = {
        "candidate_id": candidate_id, "account_on_document": found["account"], "ifsc_on_document": found["ifsc"],
        "holder_name": draft.holder_name, "name_check": name, "document_account": mask(draft.account_no)
        if draft.account_no else None, "document_ifsc": draft.ifsc,
    }  # fmt: skip
    audit.record(
        db, user(user_id), "supplier.bank_document_check", "supplier_bank_candidate", candidate_id,
        after={k: result[k] for k in ("account_on_document", "ifsc_on_document")} | {"name_check": name["verdict"]},
    )  # fmt: skip
    db.commit()
    return result
