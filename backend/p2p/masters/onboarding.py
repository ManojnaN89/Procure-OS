"""Supplier onboarding from the people's side: the Buyer invites, Finance asks for more or rejects, and every case is
listed with where it stands (owner, 12 Dec; the supplier's side is registration.py, the checks onboarding_checks.py).

Stages of a case: invited (waiting for the supplier), more (asked for more), checks (Finance), manager (checked, waiting
for the Manager's approval, which is supplier_status.activate), active, rejected. Every write is audited.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import supplier_master as rules
from p2p.masters import onboarding_checks as checks
from p2p.masters import onboarding_links as links
from p2p.masters import org, places, prospects, suppliers
from p2p.masters.suppliers import SupplierError
from p2p.platform import audit, notifications, outbox, permissions
from p2p.platform.sod import user

PROPOSE = "supplier.propose"
STAGES = ("invited", "more", "checks", "manager", "active", "rejected")
STAGE_WORDS = {
    "invited": "Invited", "more": "Asked for more", "checks": "Checks to do", "manager": "With the Manager",
    "active": "Active", "rejected": "Rejected",
}  # fmt: skip
ASK_ITEMS = (
    "Cancelled cheque in the company's name",
    "Udyam certificate, clearer scan",
    "GST certificate",
    "Something else",
)


def invite(db: Session, tenant: str, user_id: int, name: str, email: str, category: str) -> dict[str, Any]:
    """The Buyer invites a supplier: the case is made and the supplier is emailed its one-time link. Commits."""
    if not permissions.can_anywhere(db, user_id, PROPOSE):
        raise SupplierError("only a buyer invites a supplier", 403)
    name, email = name.strip(), email.strip().lower()
    if not name:
        raise SupplierError("Enter the supplier's name", 422)
    if not email:
        raise SupplierError("Enter the supplier's email", 422)
    if bad := rules.check_contact({"email": email}):
        raise SupplierError(bad["email"], 422)
    if db.execute(text("select 1 from item_category where code = :c"), {"c": category}).first() is None:
        raise SupplierError(f"there is no category {category}", 422)
    me = prospects.person(db, user_id)
    inv_id = int(
        db.execute(
            text(
                "insert into supplier_invitation (name, email, category_code, invited_by) values (:n, :e, :c, :b) returning id"
            ),
            {"n": name, "e": email, "c": category, "b": me},
        ).scalar_one()
    )
    token = links.issue(db, tenant, inv_id, "invite", email)
    message = links.send(db, tenant, {"id": inv_id, "name": name, "email": email}, token)
    audit.record(
        db, user(user_id), "supplier.invite", "supplier_invitation", inv_id,
        after={"name": name, "email": email, "category": category},
    )  # fmt: skip
    db.commit()
    outbox.send_now(tenant, [message], engine=db.get_bind().engine)
    return {"id": inv_id, "email": email, "stage": "invited"}


def _case(db: Session, invitation_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = db.execute(
        text("select * from supplier_invitation where id = :i" + (" for update" if lock else "")),  # noqa: S608
        {"i": invitation_id},
    ).mappings().first()  # fmt: skip
    if row is None:
        raise SupplierError("there is no such invitation", 404)
    return dict(row)


def ask_more(
    db: Session, tenant: str, invitation_id: int, user_id: int, items: list[str], message: str
) -> dict[str, Any]:
    """Finance asks the supplier for more: a fresh link goes by email and the older ones stop working. Commits."""
    case = _case(db, invitation_id, lock=True)
    code = case["supplier_code"]
    if case["status"] not in ("received", "more_requested") or code is None:
        raise SupplierError("the supplier has not sent its details yet", 409)
    checks.reviewer(db, code, user_id)
    checks._open_for_checks(db, code, ("received", "more_requested"))  # noqa: SLF001 - still with Finance
    message = message.strip()
    if not message:
        raise SupplierError("Write what you need", 422)
    token = links.issue(db, tenant, invitation_id, "more", case["email"])
    me = prospects.person(db, user_id)
    db.execute(
        text(
            "update supplier_invitation set status = 'more_requested', more_message = :m, more_asked_by = :b, "
            "more_asked_at = now() where id = :i"
        ),
        {"m": message, "b": me, "i": invitation_id},
    )
    mail = links.send(db, tenant, case, token, more=message)
    audit.record(
        db, user(user_id), "supplier.registration_more", "supplier", code,
        after={"invitation": invitation_id, "items": items, "to": case["email"]}, reason=message,
    )  # fmt: skip
    db.commit()
    outbox.send_now(tenant, [mail], engine=db.get_bind().engine)
    return {"id": invitation_id, "stage": "more", "sent_to": case["email"]}


def reject(db: Session, invitation_id: int, user_id: int, reason: str) -> dict[str, Any]:
    """Finance rejects the registration for a reason. The supplier leaves every queue and is no longer a duplicate of
    anyone (suppliers.not_rejected): the Buyer may invite the same PAN again. Commits."""
    case = _case(db, invitation_id, lock=True)
    code = case["supplier_code"]
    if case["status"] not in ("received", "more_requested") or code is None:
        raise SupplierError("there is nothing to reject yet", 409)
    checks.reviewer(db, code, user_id)
    checks._open_for_checks(db, code, ("received", "more_requested"))  # noqa: SLF001
    if not reason.strip():
        raise SupplierError("A reason is needed", 422)
    db.execute(
        text(
            "update supplier_invitation set status = 'rejected', rejected_by = :b, rejected_at = now(), reject_reason = :r "
            "where id = :i"
        ),
        {"b": prospects.person(db, user_id), "r": reason.strip(), "i": invitation_id},
    )
    audit.record(
        db,
        user(user_id),
        "supplier.registration_rejected",
        "supplier",
        code,
        after={"invitation": invitation_id},
        reason=reason.strip(),
    )
    db.commit()
    return {"id": invitation_id, "stage": "rejected"}


def edit(db: Session, code: str, user_id: int, data: dict[str, Any]) -> list[str]:
    """Finance corrects the supplier's company, contact details (never the bank account: the supplier sends those) and
    the checks run again. Commits; returns the fields changed."""
    checks.reviewer(db, code, user_id)
    checks._open_for_checks(db, code)  # noqa: SLF001
    before = checks.facts(db, code)
    allowed = {k: v for k, v in data.items() if k in (*suppliers.IDENTITY_FIELDS, "email", "phone", "contact_name")}
    try:
        changed = suppliers.update_supplier(db, code, allowed, user_id)
    except SupplierError:
        db.rollback()
        raise
    actor = user(user_id)
    checks.forget_changed(db, code, before, actor)
    checks.run_auto(db, code, actor)
    db.commit()
    return changed


# ---- lists and the record --------------------------------------------------------------------------------------------


def _stage(row: dict[str, Any]) -> str:
    if row["status"] == "rejected":
        return "rejected"
    if row["status"] == "invited":
        return "invited"
    if row["status"] == "more_requested":
        return "more"
    if row["supplier_status"] == "active":
        return "active"
    return "manager" if row["identity_checked_at"] else "checks"


def cases(db: Session) -> list[dict[str, Any]]:
    """Every invitation with its stage, newest first (rejected ones included: the page filters)."""
    rows = db.execute(
        text(
            "select i.id, i.name, i.email, i.category_code, i.invited_by, i.invited_at, i.status, i.supplier_code, "
            "i.submitted_at, s.status as supplier_status, s.identity_checked_at, "
            "coalesce(s.trade_name, s.legal_name, i.name) as supplier_name, "
            "(select name from item_category c where c.code = i.category_code) as category, "
            "(select count(*) from supplier_review_check c where c.supplier_code = i.supplier_code "
            " and c.kind = 'auto' and c.result = 'flag') as flags, "
            "(select count(*) from supplier_review_check c where c.supplier_code = i.supplier_code "
            " and c.kind = 'finance') as finance_done "
            "from supplier_invitation i left join supplier s on s.code = i.supplier_code order by i.id desc"
        )
    ).mappings()
    out = []
    for r in rows:
        row = dict(r)
        stage = _stage(row)
        total = len(checks.applicable(checks.facts(db, row["supplier_code"]))) if row["supplier_code"] else 0
        out.append(
            {
                "id": row["id"], "code": row["supplier_code"], "name": row["supplier_name"], "email": row["email"],
                "category": row["category"] or row["category_code"], "stage": stage, "stage_word": STAGE_WORDS[stage],
                "invited_at": row["invited_at"].isoformat(), "details_at": row["submitted_at"].isoformat() if row["submitted_at"] else None,
                "flags": int(row["flags"]), "checks_done": int(row["finance_done"]), "checks_total": total,
            }
        )  # fmt: skip
    return out


def _role(db: Session, who: str, actor_type: str) -> tuple[str, bool]:
    """(the role a person acted as, whether the system did it)."""
    if actor_type != "user":
        return (
            ("Autopilot", True)
            if actor_type in ("service", "rule") and not who.startswith("supplier-registration")
            else ("Supplier", False)
        )
    person = org.person_by_email(db, notifications.email_of(int(who))) if who.isdigit() else None
    return (person.designation if person and person.designation else "Staff"), False


def _history(db: Session, case: dict[str, Any]) -> list[dict[str, Any]]:
    code = case["supplier_code"]
    labels = {**dict(checks.AUTO_CHECKS), **dict(checks.FINANCE_CHECKS)}
    rows = db.execute(
        text(
            "select at, actor_type, actor_id, action, after, reason from audit_event where "
            "((entity = 'supplier_invitation' and entity_id = :i) or (entity = 'supplier' and entity_id = :c)) "
            "and action = any(:a) order by id"
        ),
        {
            "i": str(case["id"]), "c": code or "",
            "a": ["supplier.invite", "supplier.registration_received", "supplier.auto_checks", "supplier.review_check",
                  "supplier.checks_passed", "supplier.registration_more", "supplier.registration_rejected", "supplier.status_change"],
        },
    ).mappings()  # fmt: skip
    out = []
    for r in rows:
        after = r["after"] or {}
        what = {
            "supplier.invite": f"Invited {after.get('email', '')}",
            "supplier.registration_received": "Sent more details"
            if after.get("resubmitted")
            else "Sent details and documents",
            "supplier.auto_checks": f"{len(checks.AUTO_CHECKS)} automatic checks: {after.get('passed', 0)} passed"
            + (f", {len(after.get('flags', []))} flagged ({', '.join(after['flags'])})" if after.get("flags") else ""),
            "supplier.review_check": f"{labels.get(after.get('check', ''), 'Check')} done"
            + (", screenshot attached" if after.get("evidence") else ""),
            "supplier.checks_passed": "Checks passed",
            "supplier.registration_more": "Asked the supplier for more",
            "supplier.registration_rejected": f"Rejected: {r['reason']}",
            "supplier.status_change": "Activated" if after.get("status") == "active" else f"Made {after.get('status')}",
        }[r["action"]]
        who, automated = _role(db, str(r["actor_id"]), str(r["actor_type"]))
        if who == "Supplier":
            who = case["supplier_name"] or case["name"]
        out.append({"at": r["at"].isoformat(), "who": who, "what": what, "automated": automated})
    return out


def detail(db: Session, invitation_id: int, user_id: int) -> dict[str, Any]:
    case = _case(db, invitation_id)
    code = case["supplier_code"]
    sup = (
        db.execute(text("select status, identity_checked_at, identity_checked_by from supplier where code = :c"), {"c": code}).mappings().first()
        if code else None
    )  # fmt: skip
    row = {
        **case,
        "supplier_status": sup["status"] if sup else None,
        "identity_checked_at": sup["identity_checked_at"] if sup else None,
    }
    stage = _stage(row)
    base: dict[str, Any] = {
        "id": invitation_id, "code": code, "stage": stage, "stage_word": STAGE_WORDS[stage], "name": case["name"],
        "email": case["email"], "invited_at": case["invited_at"].isoformat(),
        "details_at": case["submitted_at"].isoformat() if case["submitted_at"] else None,
        "category": db.execute(text("select name from item_category where code = :c"), {"c": case["category_code"]}).scalar(),
        "invited_by_role": _inviter_role(db, case["invited_by"]),
    }  # fmt: skip
    if code is None:
        return {
            **base,
            "supplier_name": case["name"],
            "auto": [],
            "finance": [],
            "can": _no_one(),
            "documents": [],
            "details": {},
            "history": _history(db, {**case, "supplier_name": case["name"]}),
        }
    f = checks.facts(db, code)
    can_check, can_pass = _can(db, code, user_id, stage)
    finance = checks.finance_checks(db, code)
    auto = [
        {"code": c, "label": checks_label, "result": r, "found": found, "goes_to": g}
        for (c, checks_label) in checks.AUTO_CHECKS
        for r, found, g in db.execute(
            text(
                "select result, found, goes_to from supplier_review_check where supplier_code = :s and kind = 'auto' and code = :c"
            ),
            {"s": code, "c": c},
        )
    ]
    ran = db.execute(
        text("select max(done_at) from supplier_review_check where supplier_code = :s and kind = 'auto'"), {"s": code}
    ).scalar()
    case = {**case, "supplier_name": f["legal_name"]}
    place = db.execute(
        text(
            "select a.city, (select role from supplier_contact c where c.supplier_code = :c and c.is_primary) as role "
            "from supplier s left join supplier_address a on a.supplier_code = s.code and a.type = 'registered' "
            "where s.code = :c"
        ),
        {"c": code},
    ).mappings().one()  # fmt: skip
    return {
        **base,
        "supplier_name": f["legal_name"],
        "gstin": f["gstin"],
        "more_message": case["more_message"],
        "auto": auto,
        "auto_ran_at": ran.isoformat() if ran else None,
        "finance": finance,
        "flags": sum(1 for a in auto if a["result"] == "flag"),
        "can": {
            "check": can_check,
            "pass": can_pass and all(c["done"] for c in finance),
            "ask_more": can_check,
            "reject": can_check,
            "edit": can_check,
        },
        "details": {
            "legal_name": f["legal_name"],
            "trade_name": f["trade_name"],
            "legal_form": f["legal_form"],
            "pan": f["pan"],
            "gst_reg_type": f["gst_reg_type"],
            "gstin": f["gstin"],
            "udyam_no": f["udyam_no"],
            "msme_category": f["msme_category"],
            "address": f["address"],
            "city": place["city"],
            "state_code": f["state_code"],
            "state_name": places.states().get(str(f["state_code"] or ""), f["state_code"]),
            "pincode": f["pincode"],
            "contact_name": f["contact_name"],
            "contact_designation": "" if place["role"] == "sales" else place["role"],
            "email": f["email"],
            "phone": f["phone"],
            "account_holder": f["holder_name"],
            "account": suppliers.mask(f["account_no"]) if f["account_no"] else "",
            "ifsc": f["ifsc"],
            "holder_flag": any(a["code"] == "bank_holder" and a["result"] == "flag" for a in auto),
        },  # fmt: skip
        "documents": _documents(db, code),
        "history": _history(db, case),
    }


def _inviter_role(db: Session, person: str) -> str:
    return str(db.execute(text("select designation from org_user where code = :p"), {"p": person}).scalar() or "Buyer")


def _no_one() -> dict[str, bool]:
    return {"check": False, "pass": False, "ask_more": False, "reject": False, "edit": False}


def _can(db: Session, code: str, user_id: int, stage: str) -> tuple[bool, bool]:
    if stage != "checks":
        return False, False
    try:
        checks.reviewer(db, code, user_id)
    except SupplierError:
        return False, False
    return True, suppliers.is_finance(db, user_id)


def _documents(db: Session, code: str) -> list[dict[str, Any]]:
    from p2p.formulas.suppliers import LABELS  # noqa: PLC0415

    return [
        {
            "label": LABELS.get(r["doc_type"], r["doc_type"]).capitalize(), "doc_type": r["doc_type"], "filename": r["filename"],
            "size": int(r["size"]), "at": r["at"].isoformat(), "verified": bool(r["verified"]), "document_id": r["id"],
        }
        for r in db.execute(
            text(
                "select distinct on (s.id) s.doc_type, s.verified, d.id, d.filename, d.size, d.created_at as at "
                "from supplier_document s join document d on d.linked_type = 'supplier_document' "
                "and d.linked_id = cast(s.id as text) where s.supplier_code = :c order by s.id, d.id desc"
            ),
            {"c": code},
        ).mappings()
    ]  # fmt: skip
