"""The supplier's side of onboarding: what the form on the emailed link shows, and what happens when it is sent.

Sending the form makes the supplier record (a draft; the same record is updated when the supplier sends again after
"ask for more"), its address, contact, bank account (unverified) and documents, runs the automatic checks, marks the link
used and tells Finance it has work. Nothing here is reachable except through the signed link of one invitation, and
nothing it returns belongs to another supplier. Every write is audited under the link as the actor.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import supplier_master as rules
from p2p.formulas import supplier_registration as reg
from p2p.formulas.calendar import business_today
from p2p.masters import onboarding_checks as checks
from p2p.masters import onboarding_links as links
from p2p.masters import places, proof_files, suppliers
from p2p.platform import audit, files
from p2p.platform.sod import Actor

FIELDS = (
    "legal_name", "trade_name", "legal_form", "pan", "gst_reg_type", "gstin", "udyam_no", "msme_category",
    "address_line1", "address_line2", "city", "state_code", "pincode", "contact_name", "contact_designation", "email",
    "phone", "account_holder", "account_no", "account_no_confirm", "ifsc", "declaration",
)  # fmt: skip
MAX_FIELD = 200


class RegistrationProblems(Exception):
    """The form has problems: one message per field."""

    def __init__(self, problems: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in problems.items()))
        self.problems = problems


def _clean(values: dict[str, Any]) -> dict[str, str]:
    out = {k: str(values.get(k) or "").strip()[:MAX_FIELD] for k in FIELDS}
    for key in ("pan", "gstin", "udyam_no", "ifsc"):
        out[key] = out[key].upper()
    out["email"] = out["email"].lower()
    out["account_no"] = out["account_no"].replace(" ", "")
    out["account_no_confirm"] = out["account_no_confirm"].replace(" ", "")
    out["gst_reg_type"] = out["gst_reg_type"] or "unregistered"
    out["msme_category"] = out["msme_category"] or "none"
    return out


def _uploaded(db: Session, code: str | None) -> dict[str, dict[str, Any]]:
    """The newest file of each kind the supplier already sent."""
    if code is None:
        return {}
    by_type = {t: k for k, t in reg.UPLOAD_DOC_TYPE.items()}
    out: dict[str, dict[str, Any]] = {}
    for doc_type, name, size in db.execute(
        text(
            "select s.doc_type, d.filename, d.size from supplier_document s join document d "
            "on d.linked_type = 'supplier_document' and d.linked_id = cast(s.id as text) "
            "where s.supplier_code = :c order by d.id"
        ),
        {"c": code},
    ):
        if doc_type in by_type:
            out[by_type[doc_type]] = {"filename": name, "size": int(size)}
    return out


def form_state(db: Session, row: dict[str, Any]) -> dict[str, Any]:
    """What the page shows for a link that may still be used: the company, who invited and until when, the values
    already given (a supplier asked for more sees its earlier answers) and the lists the form chooses from."""
    code = row["supplier_code"]
    values: dict[str, Any] = {"legal_name": row["name"], "email": row["email"], "declaration": ""}
    mask = ""
    if code:
        f = checks.facts(db, code)
        address = str(f["address"] or "")
        line1, _, line2 = address.partition("\n")
        city = db.execute(
            text("select city from supplier_address where supplier_code = :c and type = 'registered'"), {"c": code}
        ).scalar()
        designation = db.execute(
            text("select role from supplier_contact where supplier_code = :c and is_primary"), {"c": code}
        ).scalar()
        values = {
            **{k: f[k] or "" for k in ("legal_name", "trade_name", "legal_form", "pan", "gst_reg_type", "gstin", "udyam_no", "msme_category", "pincode", "contact_name", "email", "phone", "ifsc")},
            "address_line1": line1, "address_line2": line2, "city": city or "", "state_code": f["state_code"] or "",
            "contact_designation": "" if designation == "sales" else designation or "",
            "account_holder": f["holder_name"] or "",
        }  # fmt: skip
        mask = suppliers.mask(f["account_no"]) if f["account_no"] else ""
    designation = db.execute(
        text("select designation from org_user where code = :p"), {"p": row["invited_by"]}
    ).scalar()
    category = db.execute(text("select name from item_category where code = :c"), {"c": row["category_code"]}).scalar()
    return {
        "company": row["company"], "invited_by": designation or "Buyer", "invited_on": row["invited_at"].isoformat(),
        "valid_until": row["expires_at"].isoformat(), "category": category or row["category_code"],
        "values": values, "account_mask": mask, "documents": _uploaded(db, code), "more": row["more_message"] or "",
        "states": [{"code": c, "name": n} for c, n in places.states().items()],
        "legal_forms": [{"code": c, "name": n} for c, n in reg.LEGAL_FORM_WORDS.items()],
        "uploads": [{"kind": k, "label": w, "doc_type": reg.UPLOAD_DOC_TYPE[k]} for k, w in reg.UPLOAD_WORDS.items()],
    }  # fmt: skip


def validate(db: Session, row: dict[str, Any], values: dict[str, Any], kinds: set[str]) -> dict[str, str]:
    """The messages the form shows under its fields, for the values typed so far (`kinds`: the files chosen)."""
    clean = _clean(values)
    have = kinds | set(_uploaded(db, row["supplier_code"]))
    keep = bool(row["supplier_code"] and checks.facts(db, row["supplier_code"])["account_no"])
    return reg.form_problems(clean, places.states(), places.state_of_pincode(clean["pincode"]), have, keep_account=keep)


def _snapshot(db: Session, code: str | None) -> dict[str, Any]:
    return checks.facts(db, code) if code else {}


def _write_supplier(db: Session, inv: dict[str, Any], v: dict[str, str], actor: Actor) -> str:
    gstin = v["gstin"] or None
    state = rules.state_for(gstin, v["state_code"])
    params = {
        "ln": v["legal_name"], "tn": v["trade_name"] or v["legal_name"], "lf": v["legal_form"], "pan": v["pan"],
        "gt": v["gst_reg_type"], "gstin": gstin, "st": state, "msme": v["msme_category"], "ud": v["udyam_no"] or None,
    }  # fmt: skip
    code = inv["supplier_code"]
    if code:
        db.execute(
            text(
                "update supplier set legal_name = :ln, trade_name = :tn, legal_form = :lf, pan = :pan, gst_reg_type = :gt, "
                "gstin = :gstin, state_code = :st, msme_category = :msme, udyam_no = :ud where code = :c"
            ),
            {**params, "c": code},
        )
        return str(code)
    db.execute(text("select pg_advisory_xact_lock(hashtext('supplier-code'))"))
    code = rules.next_code([str(r[0]) for r in db.execute(text("select code from supplier"))])
    db.execute(
        text(
            "insert into supplier (code, legal_name, trade_name, legal_form, pan, gst_reg_type, gstin, state_code, "
            "msme_category, udyam_no, status, registered_by, invited_by) values "
            "(:c, :ln, :tn, :lf, :pan, :gt, :gstin, :st, :msme, :ud, 'draft', :by, :by)"
        ),
        {**params, "c": code, "by": inv["invited_by"]},
    )
    db.execute(
        text("insert into supplier_category (supplier_code, category_code, approved_from) values (:c, :k, :d)"),
        {"c": code, "k": inv["category_code"], "d": business_today()},
    )
    return str(code)


def _write_details(db: Session, code: str, inv: dict[str, Any], v: dict[str, str], actor: Actor) -> None:
    gstin = v["gstin"] or None
    address = v["address_line1"] + ("\n" + v["address_line2"] if v["address_line2"] else "")
    if db.execute(
        text("select 1 from supplier_address where supplier_code = :c and type = 'registered'"), {"c": code}
    ).first():
        db.execute(
            text(
                "update supplier_address set gstin = :g, address = :a, city = :ci, state_code = :st, pincode = :p "
                "where supplier_code = :c and type = 'registered'"
            ),
            {"c": code, "g": gstin, "a": address, "ci": v["city"], "st": v["state_code"], "p": v["pincode"]},
        )
    else:
        db.execute(
            text(
                "insert into supplier_address (supplier_code, type, gstin, address, city, state_code, pincode) "
                "values (:c, 'registered', :g, :a, :ci, :st, :p)"
            ),
            {"c": code, "g": gstin, "a": address, "ci": v["city"], "st": v["state_code"], "p": v["pincode"]},
        )
    contact = {
        "c": code,
        "n": v["contact_name"],
        "r": v["contact_designation"] or "sales",
        "e": v["email"],
        "p": v["phone"],
    }
    if db.execute(text("select 1 from supplier_contact where supplier_code = :c and is_primary"), {"c": code}).first():
        db.execute(
            text(
                "update supplier_contact set name = :n, role = :r, email = :e, phone = :p "
                "where supplier_code = :c and is_primary"
            ),
            contact,
        )
    else:
        db.execute(
            text(
                "insert into supplier_contact (supplier_code, name, role, email, phone, is_primary) "
                "values (:c, :n, :r, :e, :p, true)"
            ),
            contact,
        )
    _write_bank(db, code, inv, v, actor)


def _write_bank(db: Session, code: str, inv: dict[str, Any], v: dict[str, str], actor: Actor) -> None:
    by = f"registration:{inv['id']}"
    current = db.execute(
        text("select account_no, ifsc from supplier_bank_account where supplier_code = :c order by id limit 1"),
        {"c": code},
    ).first()
    holder = db.execute(
        text("select holder_name from supplier_bank_account where supplier_code = :c order by id limit 1"), {"c": code}
    ).scalar()
    changed = bool(v["account_no"]) and (current is None or (current[0], current[1]) != (v["account_no"], v["ifsc"]))
    old: list[str] = []
    if changed and current is None:
        db.execute(
            text(
                "insert into supplier_bank_account (supplier_code, bank_code, account_no, ifsc, verified, submitted_by) "
                "values (:c, :b, :a, :i, false, :u)"
            ),
            {"c": code, "b": v["ifsc"][:4], "a": v["account_no"], "i": v["ifsc"], "u": by},
        )
    elif changed:
        old = suppliers._install(db, code, v["account_no"], v["ifsc"], actor, "the supplier sent new details", by)  # noqa: SLF001
        suppliers._proof_again(db, code)  # noqa: SLF001
    if v["account_holder"]:
        db.execute(
            text("update supplier_bank_account set holder_name = :h where supplier_code = :c"),
            {"h": v["account_holder"], "c": code},
        )
    if changed or (v["account_holder"] and v["account_holder"] != holder):
        # the account is audited masked, like every bank change (suppliers._audit_bank)
        account, ifsc = (v["account_no"], v["ifsc"]) if changed else (current[0], current[1]) if current else ("", "")
        suppliers._audit_bank(  # noqa: SLF001
            db, actor, "supplier.bank_submitted", code, old, account, ifsc, "sent on the registration form",
            holder=v["account_holder"] or holder,
        )  # fmt: skip


def _write_files(
    db: Session,
    tenant: str,
    code: str,
    v: dict[str, str],
    uploads: dict[str, tuple[str, bytes]],
    actor: Actor,
    inv_id: int,
) -> list[str]:
    numbers = {"pan_card": v["pan"], "gst_certificate": v["gstin"], "udyam_certificate": v["udyam_no"]}
    kept = []
    for kind, (name, data) in uploads.items():
        doc_type = reg.UPLOAD_DOC_TYPE[kind]
        number = numbers.get(kind) or None
        sd = db.execute(
            text(
                "select id from supplier_document where supplier_code = :c and doc_type = :t order by id desc limit 1"
            ),
            {"c": code, "t": doc_type},
        ).scalar()
        if sd is None:
            sd = db.execute(
                text(
                    "insert into supplier_document (supplier_code, doc_type, number, verified, added_by) "
                    "values (:c, :t, :n, false, :u) returning id"
                ),
                {"c": code, "t": doc_type, "n": number, "u": f"registration:{inv_id}"},
            ).scalar_one()
        else:
            db.execute(
                text(
                    "update supplier_document set number = :n, verified = false, verified_by = null, verified_at = null where id = :i"
                ),
                {"n": number, "i": sd},
            )
        saved = files.save_file(
            db, tenant, data, filename=name, content_type=proof_files.content_type(name), doc_type="supplier_document",
            uploaded_by=None, linked_type="supplier_document", linked_id=str(sd), commit=False,
        )  # fmt: skip
        audit.record(
            db, actor, "supplier.document_file", "supplier", code, after={"doc": sd, "file": saved.id, "type": doc_type}
        )
        kept.append(kind)
    return kept


def submit(
    db: Session, link: links.Link, values: dict[str, Any], uploads: dict[str, tuple[str, bytes]]
) -> dict[str, Any]:
    """The supplier sends the form. Raises RegistrationProblems (nothing is written, the link is not used) or links
    errors; on success the link is used. Commits."""
    inv = links.check(db, link, lock=True)
    clean = _clean(values)
    problems = validate(db, inv, clean, set(uploads))
    for kind, (name, data) in uploads.items():
        if why := proof_files.problem(name, data):
            problems[kind] = why
    if problems:
        db.rollback()
        raise RegistrationProblems(problems)
    inv["id"] = inv["invitation_id"]
    actor = Actor("service", f"supplier-registration:{link.id}")
    before = _snapshot(db, inv["supplier_code"])
    code = _write_supplier(db, inv, clean, actor)
    _write_details(db, code, inv, clean, actor)
    _write_files(db, link.tenant, code, clean, uploads, actor, int(inv["id"]))
    db.execute(
        text(
            "update supplier_invitation set status = 'received', supplier_code = :c, submitted_at = now(), more_message = null "
            "where id = :i"
        ),
        {"c": code, "i": inv["id"]},
    )
    audit.record(
        db, actor, "supplier.registration_received", "supplier", code,
        after={"invitation": inv["id"], "legal_name": clean["legal_name"], "pan": clean["pan"], "gstin": clean["gstin"] or None,
               "resubmitted": bool(inv["supplier_code"])},
    )  # fmt: skip
    if before:
        checks.forget_changed(db, code, before, actor)
    checks.run_auto(db, code, actor)
    links.mark_used(db, link, actor, code)
    db.commit()
    return {"reference": code, "company": inv["company"], "legal_name": clean["legal_name"]}
