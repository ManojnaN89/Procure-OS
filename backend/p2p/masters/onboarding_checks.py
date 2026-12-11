"""The checks on a new supplier that came through the registration form (owner, 12 Dec).

Automatic checks run by code after each submission and are stored as results (`supplier_review_check`, kind `auto`): a
failed one is a *flag* that goes to the Manager with the approval; it never blocks Finance. Finance does four checks by
hand (`finance`: GST portal lookup, PAN status, Udyam verify, each with a screenshot, and the bank call-back to a number
that is not the one on the form) and then says "Checks passed", which records the identity check, verifies the documents
and the bank account. The person who invited the supplier never does any of this, and whoever did it never activates
(masters/supplier_status.py).
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import supplier_registration as reg
from p2p.formulas.calendar import business_today
from p2p.masters import places, proof_files, prospects, suppliers
from p2p.masters.suppliers import SupplierError
from p2p.platform import audit, files, permissions, storage
from p2p.platform.sod import Actor, user
from p2p.sourcing import documents

AUTO_CHECKS = (
    ("pan_format", "PAN format"),
    ("pan_gstin", "PAN matches GSTIN"),
    ("gst_state", "GST state"),
    ("duplicates", "Duplicate GSTIN, PAN or bank account"),
    ("sanctions", "Sanctions list"),
    ("related_party", "Related party"),
    ("bank_holder", "Bank holder against legal name"),
)
FINANCE_CHECKS = (
    ("gst_portal", "GST portal lookup"),
    ("pan_status", "PAN status"),
    ("udyam", "Udyam verify"),
    ("bank_callback", "Bank call-back"),
)
NEEDS_FILE = ("gst_portal", "pan_status", "udyam")
MANAGER = "Manager"
VERIFY = documents.VERIFY_PERMISSION


def facts(db: Session, code: str) -> dict[str, Any]:
    """What the checks read: the supplier, its registered address, primary contact and (first) bank account."""
    row = db.execute(
        text(
            "select s.code, s.legal_name, s.trade_name, s.legal_form, s.pan, s.gst_reg_type, s.gstin, s.udyam_no, "
            "s.msme_category, s.status, a.address, a.state_code, a.pincode, c.name as contact_name, c.email, c.phone, "
            "b.id as account_id, b.account_no, b.ifsc, b.holder_name, coalesce(b.verified, false) as bank_verified "
            "from supplier s left join supplier_address a on a.supplier_code = s.code and a.type = 'registered' "
            "left join supplier_contact c on c.supplier_code = s.code and c.is_primary "
            "left join supplier_bank_account b on b.supplier_code = s.code where s.code = :c order by b.id limit 1"
        ),
        {"c": code},
    ).mappings().first()  # fmt: skip
    if row is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    return dict(row)


def _sup(db: Session, own: str, column: str, value: str) -> list[str]:
    live = suppliers.not_rejected("supplier.code")
    sql = f"select code from supplier where {column} = :v and code <> :o and {live} order by code"  # noqa: S608 - fixed column names
    return [str(r[0]) for r in db.execute(text(sql), {"v": value, "o": own})]


def _duplicates(db: Session, f: dict[str, Any]) -> list[str]:
    found = []
    if f["gstin"]:
        found += [f"{c} has the same GSTIN" for c in _sup(db, f["code"], "gstin", f["gstin"])]
    if f["pan"]:
        found += [f"{c} has the same PAN" for c in _sup(db, f["code"], "pan", f["pan"])]
    if f["account_no"]:
        found += [
            f"{r[0]} has the same bank account"
            for r in db.execute(
                text(
                    "select distinct supplier_code from supplier_bank_account where account_no = :v "  # noqa: S608
                    "and supplier_code <> :o and "
                    + suppliers.not_rejected("supplier_bank_account.supplier_code")
                    + " order by 1"
                ),
                {"v": f["account_no"], "o": f["code"]},
            )
        ]
    return found


def _results(db: Session, f: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(check code, result, what was found) for each automatic check. The paid instant checks that come later (GST and PAN
    status lookups, bank penny-drop) are one more entry here and in AUTO_CHECKS each; none is called now."""
    pan, gstin = str(f["pan"] or ""), str(f["gstin"] or "")
    names = places.states()
    out: list[tuple[str, str, str]] = []
    # PAN format and who holds it
    from p2p.formulas.gstin import is_valid_pan  # noqa: PLC0415

    if not is_valid_pan(pan):
        out.append(("pan_format", "flag", f"{pan or 'No PAN'} is not a valid PAN"))
    elif why := reg.pan_holder_problem(pan, str(f["legal_form"] or "")):
        out.append(("pan_format", "flag", why))
    else:
        out.append(
            (
                "pan_format",
                "passed",
                f"{pan} · {reg.PAN_HOLDER.get(pan[3], 'holder type ' + pan[3])} (fourth letter {pan[3]})",
            )
        )
    # PAN against GSTIN, and the GST registration itself
    if not gstin:
        out.append(("pan_gstin", "flag", "No GSTIN: the supplier is not registered for GST"))
    elif gstin[2:12] != pan:
        out.append(("pan_gstin", "flag", f"PAN inside the GSTIN is {gstin[2:12]}, not {pan}"))
    elif f["gst_reg_type"] == "composition":
        out.append(("pan_gstin", "flag", "Registered under the composition scheme"))
    else:
        out.append(("pan_gstin", "passed", f"PAN inside the GSTIN is {pan}, the same"))
    # GST state against the address
    pin_state = places.state_of_pincode(str(f["pincode"] or ""))
    if not gstin:
        out.append(("gst_state", "passed", "No GSTIN, nothing to compare"))
    elif why := reg.gst_state_problem(gstin, str(f["state_code"] or ""), names):
        out.append(("gst_state", "flag", why))
    elif pin_state and pin_state != gstin[:2]:
        out.append(
            (
                "gst_state",
                "flag",
                f"Pincode {f['pincode']} is in {names.get(pin_state, pin_state)}; the GSTIN is for {names.get(gstin[:2])}",
            )
        )
    else:
        out.append(
            (
                "gst_state",
                "passed",
                f"GSTIN {gstin[:2]} and pincode {f['pincode']} are both {names.get(gstin[:2], gstin[:2])}",
            )
        )
    # duplicates
    dups = _duplicates(db, f)
    out.append(
        ("duplicates", "flag", "; ".join(dups))
        if dups
        else ("duplicates", "passed", "No other supplier has any of the three")
    )
    # sanctions
    hit = prospects.sanction_match(db, [f["legal_name"], f["trade_name"], f["contact_name"]])
    listed = int(db.execute(text("select count(*) from sanction_entry")).scalar_one())
    if hit:
        out.append(("sanctions", "flag", hit.capitalize()))
    elif not listed:
        out.append(("sanctions", "passed", "No match. The company's sanctions list has no entries yet"))
    else:
        out.append(("sanctions", "passed", "No match for the company name or the contact"))
    # related party
    flags = prospects.flags_for(
        db,
        {"email": f["email"], "phone": f["phone"], "address": f["address"], "pincode": f["pincode"]},
        own=str(f["code"]),
    )
    out.append(("related_party", "flag", "; ".join(x.detail for x in flags)) if flags
               else ("related_party", "passed", "No match with staff, contacts, addresses or mail domains"))  # fmt: skip
    # the bank account's holder
    holder = str(f["holder_name"] or "")
    if not holder:
        out.append(("bank_holder", "flag", "No account holder name was given"))
    elif reg.holder_matches(holder, str(f["legal_name"] or ""), str(f["trade_name"] or "")):
        out.append(("bank_holder", "passed", f"Holder {holder} is the supplier"))
    else:
        out.append(("bank_holder", "flag", f"Holder {holder}, not {f['legal_name']}"))
    return out


def run_auto(db: Session, code: str, actor: Actor) -> list[dict[str, Any]]:
    """Run every automatic check and store the results (replacing the last run). The caller commits."""
    f = facts(db, code)
    results = _results(db, f)
    labels = dict(AUTO_CHECKS)
    for key, result, found in results:
        db.execute(
            text(
                "insert into supplier_review_check (supplier_code, kind, code, result, found, goes_to, done_by) "
                "values (:s, 'auto', :c, :r, :f, :g, :b) on conflict (supplier_code, kind, code) do update set "
                "result = :r, found = :f, goes_to = :g, done_by = :b, done_at = now()"
            ),
            {
                "s": code,
                "c": key,
                "r": result,
                "f": found,
                "g": MANAGER if result == "flag" else None,
                "b": actor.identity,
            },
        )
    flagged = [labels[k] for k, r, _ in results if r == "flag"]
    audit.record(
        db, actor, "supplier.auto_checks", "supplier", code,
        after={"passed": len(results) - len(flagged), "flags": flagged},
    )  # fmt: skip
    return [
        {"code": k, "label": labels[k], "result": r, "found": s, "goes_to": MANAGER if r == "flag" else None}
        for k, r, s in results
    ]


def flags(db: Session, code: str) -> list[str]:
    """What the automatic checks flagged, for the Manager's approval page: only a real risk is listed."""
    labels = dict(AUTO_CHECKS)
    rows = db.execute(
        text(
            "select code, found from supplier_review_check "
            "where supplier_code = :s and kind = 'auto' and result = 'flag' order by id"
        ),
        {"s": code},
    )
    return [f"{labels.get(c, c)}: {found}" for c, found in rows]


# ---- Finance's own checks ----------------------------------------------------------------------------------------


def applicable(f: dict[str, Any]) -> list[tuple[str, str]]:
    """Finance's checks for this supplier: Udyam only when it gave an Udyam number."""
    return [(c, w) for c, w in FINANCE_CHECKS if c != "udyam" or f["udyam_no"]]


def reviewer(db: Session, code: str, user_id: int) -> None:
    """Only someone who may check suppliers, never the person who invited it or created it."""
    if not permissions.can_anywhere(db, user_id, VERIFY):
        raise SupplierError("only Finance checks a new supplier", 403)
    try:
        prospects.refuse_interested(db, code, user_id, "check it")
    except prospects.ProspectError as exc:
        raise SupplierError(str(exc), exc.status) from None
    if suppliers.additions_by(db, user_id, code):
        raise SupplierError(f"the person who created or imported {code} cannot check it", 403)


def _open_for_checks(db: Session, code: str, states: tuple[str, ...] = ("received",)) -> dict[str, Any]:
    state = db.execute(
        text(
            "select s.status, s.identity_checked_at, i.status as invitation from supplier s "
            "left join supplier_invitation i on i.supplier_code = s.code where s.code = :c for update of s"
        ),
        {"c": code},
    ).mappings().first()  # fmt: skip
    if state is None:
        raise SupplierError(f"supplier {code} does not exist", 404)
    if state["invitation"] not in states or state["status"] != "draft" or state["identity_checked_at"]:
        raise SupplierError("this supplier is not waiting for Finance's checks", 409)
    return dict(state)


def record_check(
    db: Session, tenant: str, code: str, check: str, user_id: int, note: str,
    *, evidence: tuple[str, bytes] | None = None, called_number: str = "",
) -> None:  # fmt: skip
    """Finance records one of its own checks: a screenshot and what it showed, or the call-back it made."""
    reviewer(db, code, user_id)
    _open_for_checks(db, code)
    f = facts(db, code)
    allowed = dict(applicable(f))
    if check not in allowed:
        raise SupplierError(f"there is no check {check} for this supplier", 404)
    note = note.strip()
    if not note:
        raise SupplierError("Write what you found")
    doc_id: int | None = None
    found = note
    if check in NEEDS_FILE:
        if evidence is None:
            raise SupplierError("Attach the screenshot")
        if why := proof_files.problem(*evidence):
            raise SupplierError(why, 422)
        saved = files.save_file(
            db, tenant, evidence[1], filename=evidence[0], content_type=proof_files.content_type(evidence[0]),
            doc_type="supplier_document", uploaded_by=user_id, linked_type="supplier", linked_id=code, commit=False,
        )  # fmt: skip
        doc_id, found = saved.id, f"{note} · {saved.filename}"
    else:
        digits = "".join(ch for ch in called_number if ch.isdigit())
        if len(digits) < 8:
            raise SupplierError("Enter the number you called")
        if digits[-10:] == "".join(ch for ch in str(f["phone"] or "") if ch.isdigit())[-10:]:
            raise SupplierError("Call a number that is not the one on the form, such as the one on the GST portal")
        found = f"Called {called_number.strip()}; {note}"
    me = prospects.person(db, user_id)
    db.execute(
        text(
            "insert into supplier_review_check (supplier_code, kind, code, result, found, evidence_document_id, done_by) "
            "values (:s, 'finance', :c, 'done', :f, :d, :b) on conflict (supplier_code, kind, code) do update set "
            "result = 'done', found = :f, evidence_document_id = :d, done_by = :b, done_at = now()"
        ),
        {"s": code, "c": check, "f": found, "d": doc_id, "b": me},
    )
    audit.record(
        db, user(user_id), "supplier.review_check", "supplier", code,
        after={"check": check, "evidence": doc_id}, reason=note,
    )  # fmt: skip
    db.commit()


def finance_checks(db: Session, code: str) -> list[dict[str, Any]]:
    """Finance's checks for this supplier, each with its state and evidence."""
    f = facts(db, code)
    done = {
        r["code"]: r
        for r in db.execute(
            text(
                "select c.code, c.found, c.done_at, c.done_by, c.evidence_document_id, d.filename from supplier_review_check c "
                "left join document d on d.id = c.evidence_document_id where c.supplier_code = :s and c.kind = 'finance'"
            ),
            {"s": code},
        ).mappings()
    }
    return [
        {
            "code": c,
            "label": w,
            "done": c in done,
            "found": done[c]["found"] if c in done else "",
            "date": done[c]["done_at"].isoformat() if c in done else None,
            "document_id": done[c]["evidence_document_id"] if c in done else None,
            "file": done[c]["filename"] if c in done else None,
            "needs_file": c in NEEDS_FILE,
        }
        for c, w in applicable(f)
    ]


def forget_changed(db: Session, code: str, before: dict[str, Any], actor: Actor) -> list[str]:
    """After a new submission or an edit, the checks whose subject changed must be made again."""
    after = facts(db, code)
    redo: dict[str, tuple[str, ...]] = {
        "gst_portal": ("legal_name", "gstin"), "pan_status": ("legal_name", "pan"), "udyam": ("udyam_no",),
        "bank_callback": ("account_no", "ifsc", "holder_name"),
    }  # fmt: skip
    gone = [c for c, keys in redo.items() if any(str(before.get(k) or "") != str(after.get(k) or "") for k in keys)]
    if gone:
        db.execute(
            text("delete from supplier_review_check where supplier_code = :s and kind = 'finance' and code = any(:c)"),
            {"s": code, "c": gone},
        )
        audit.record(db, actor, "supplier.review_checks_reset", "supplier", code, after={"checks": gone})
    return gone


# ---- Checks passed -------------------------------------------------------------------------------------------------


def checks_passed(db: Session, tenant: str, code: str, user_id: int, *, today: date | None = None) -> dict[str, Any]:
    """Finance says the checks are done: the identity is recorded as checked, the documents and the bank account are
    verified, and the supplier waits for the Manager's approval. Each step is skipped if it was already done."""
    today = today or business_today()
    reviewer(db, code, user_id)
    _open_for_checks(db, code)
    f = facts(db, code)
    if not suppliers.is_finance(db, user_id):
        raise SupplierError("only Finance verifies the bank account", 403)
    states = {c["code"]: c for c in finance_checks(db, code)}
    if missing := [c["label"] for c in states.values() if not c["done"]]:
        raise SupplierError("Not done yet: " + ", ".join(missing), 409)
    if f["account_id"] and not f["bank_verified"]:
        evidence = _cheque(db, tenant, code)
        suppliers._verify_bank(  # noqa: SLF001 - the one bank verification, with the cheque the supplier sent
            db,
            code,
            int(f["account_id"]),
            "cancelled_cheque",
            evidence,
            user_id,
            note="Bank call-back done",
        )
    db.commit()
    result = documents.verify_many(
        db,
        user(user_id),
        [code],
        method="Finance review of the registration",
        note="Checked against the originals",
        today=today,
    )[0]
    if result["refused"]:
        raise SupplierError("; ".join(r["reason"] for r in result["refused"]), 403)
    proofs = [int(s["document_id"]) for s in states.values() if s["document_id"]]
    method = "pan_and_gstin_online" if proofs else "call_back_registered_number"
    try:
        prospects.check_identity(
            db,
            code,
            user_id,
            method=method,
            document_ids=proofs,
            note="Finance review: all checks done",
            onboarding=True,
            via_review=True,
        )
    except prospects.ProspectError as exc:
        raise SupplierError(str(exc), exc.status) from None
    audit.record(db, user(user_id), "supplier.checks_passed", "supplier", code, after={"flags": flags(db, code)})
    db.commit()
    return {"supplier_code": code, "flags": flags(db, code)}


def _cheque(db: Session, tenant: str, code: str) -> suppliers.Evidence:
    row = db.execute(
        text(
            "select d.filename, d.content_type, d.storage_key from document d join supplier_document s "
            "on d.linked_type = 'supplier_document' and d.linked_id = cast(s.id as text) "
            "where s.supplier_code = :c and s.doc_type = 'cancelled_cheque' order by d.id desc limit 1"
        ),
        {"c": code},
    ).first()
    if row is None:
        raise SupplierError("the cancelled cheque is missing")
    return suppliers.Evidence(tenant, storage.get_storage().get(tenant, row[2]), row[0], row[1])
