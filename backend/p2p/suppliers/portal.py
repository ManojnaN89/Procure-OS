"""Supplier-scoped portal views and audited write receipts."""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pydantic import PositiveInt
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.capabilities import active_people
from p2p.erp import ownership
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import confirmation, dispatch
from p2p.platform import audit, company_state, emails, permissions, setting_changes
from p2p.platform.sod import Actor, user
from p2p.platform.supplier_portal_auth import (
    Policy,
    PolicyVersion,
    PortalContext,
    PortalError,
    canonical_email,
    keyed_hash,
    policy_for,
)
from p2p.sourcing import autopilot_buying


def missing() -> PortalError:
    return PortalError(404, "not_found", "Resource not found")


def stale() -> PortalError:
    return PortalError(409, "stale_revision", "The current revision has changed")


def invalid(detail: str) -> PortalError:
    return PortalError(422, "invalid_input", detail)


def json_data(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True, separators=(",", ":"))


def lock(db: Session, value: str) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:value, 0))"), {"value": value})


def replay(
    db: Session,
    actor: Actor,
    route: str,
    key: str,
    body: Any,
    write: Callable[[], dict[str, Any]],
    *,
    file: bytes | None = None,
    policy_revision: int | None = None,
) -> dict[str, Any]:
    if not key.strip():
        raise invalid("An Idempotency-Key is required")
    file_digest = hashlib.sha256(file).hexdigest() if file is not None else None
    digest = keyed_hash(json_data([body, file_digest]))
    principal = actor.identity
    lock(db, json_data([principal, route, key]))
    params = {"p": principal, "r": route, "k": keyed_hash(key)}
    existing = db.execute(
        text(
            "select payload_hash, result from supplier_portal_write "
            "where principal = :p and route = :r and idempotency_key = :k"
        ),
        params,
    ).first()
    if existing:
        if existing.payload_hash != digest:
            raise PortalError(409, "key_reused", "The request key was already used with different data")
        return dict(existing.result)
    result = write()
    db.execute(
        text(
            "insert into supplier_portal_write (principal, route, idempotency_key, payload_hash, result) "
            "values (:p, :r, :k, :h, cast(:result as jsonb))"
        ),
        {**params, "h": digest, "result": json_data(result)},
    )
    audit.record(
        db,
        actor,
        "supplier_portal.write",
        "supplier_portal_write",
        route,
        rule_version=str(policy_revision) if policy_revision is not None else None,
    )
    db.commit()
    return result


def scoped_buyer(db: Session, user_id: int) -> None:
    permissions.need(db, user_id, "supplier.propose")
    if user_id not in active_people(company_state.slug_of_session(db)):
        raise permissions.refused("supplier.propose")
    if (
        db.execute(
            text(
                "select 1 from user_role ur join role_permission rp on rp.role = ur.role "
                "where ur.user_id = :u and ur.role = 'Buyer' and rp.action = 'supplier.propose' "
                "and ur.scope_location is null and ur.scope_department is null"
            ),
            {"u": user_id},
        ).first()
        is None
    ):
        raise permissions.refused("supplier.propose")


def set_membership(
    db: Session,
    supplier: str,
    user_id: int,
    email: str,
    enabled: bool,
    expected_revision: int | None,
    reason: str,
    key: str,
    now: datetime,
) -> dict[str, Any]:
    scoped_buyer(db, user_id)
    actor = user(user_id)
    email = canonical_email(email)

    def write() -> dict[str, Any]:
        lock(db, json_data(["portal membership", supplier, email]))
        prior = db.execute(
            text(
                "select id, revision, enabled, contact_id from supplier_portal_user "
                "where supplier_code = :s and canonical_email = :e for update"
            ),
            {"s": supplier, "e": email},
        ).first()
        contact_id = db.execute(
            text(
                "select id from supplier_contact where supplier_code = :s and lower(trim(email)) = :e "
                "order by id limit 1"
            ),
            {"s": supplier, "e": email},
        ).scalar()
        if contact_id is None:
            if enabled or prior is None:
                raise missing()
            contact_id = prior.contact_id
        if (prior.revision if prior else None) != expected_revision:
            raise stale()
        if not reason.strip():
            raise invalid("A reason is required")
        revision = prior.revision + 1 if prior else 1
        params = {
            "s": supplier,
            "c": contact_id,
            "e": email,
            "on": enabled,
            "r": revision,
            "u": user_id,
            "n": now,
        }
        membership_id = db.execute(
            text(
                "insert into supplier_portal_user "
                "(supplier_code, contact_id, canonical_email, enabled, revision, created_by, created_at) "
                "values (:s, :c, :e, :on, :r, :u, :n) on conflict (supplier_code, canonical_email) do update "
                "set enabled = excluded.enabled, revision = excluded.revision, contact_id = excluded.contact_id "
                "returning id"
            ),
            params,
        ).scalar_one()
        db.execute(
            text("update supplier_portal_session set revoked_at = :n where user_id = :u and revoked_at is null"),
            {"n": now, "u": membership_id},
        )
        result = {"id": membership_id, "email": email, "enabled": enabled, "revision": revision}
        audit.record(
            db,
            actor,
            "supplier_portal.membership",
            "supplier_portal_user",
            membership_id,
            before={"enabled": prior.enabled, "revision": prior.revision} if prior else None,
            after={"supplier": supplier, "enabled": enabled, "revision": revision},
            reason=reason.strip(),
        )
        return result

    return replay(db, actor, f"membership/{supplier}", key, [email, enabled, expected_revision, reason.strip()], write)


def page_limit(ctx: PortalContext, limit: int | None) -> int:
    limit = ctx.policy.page_default if limit is None else limit
    if not 0 < limit <= ctx.policy.page_max:
        raise invalid("Page size is outside the company policy")
    return limit


def page(items: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    return {"items": items[:limit], "next_after_id": items[limit - 1]["id"] if len(items) > limit else None}


def cutoff_at(due: date) -> datetime:
    return autopilot_buying.cutoff_of({"due_date": due}).astimezone(UTC)


_RFQ = (
    "select r.portal_id as id, r.no, r.status, r.due_date, r.autopilot_cutoff, r.autopilot_closed_at, i.declined, "
    "1 + (select count(*) from audit_event a where a.entity = 'rfq' and a.entity_id = r.no "
    "and a.action = 'rfq.extend') as revision "
    "from rfq r join rfq_supplier i on i.rfq_no = r.no where i.supplier_code = :s and i.invited_at is not null "
    "and r.sent_at is not null "
)


def rfq_row(ctx: PortalContext, no: str, *, for_write: bool = False) -> Any:
    # Lock first so an extension that committed while we waited is visible in the revision query.
    if (
        for_write
        and ctx.db.execute(
            text(_RFQ + "and r.no = :no for update of r, i"),
            {"s": ctx.supplier, "no": no},
        ).first()
        is None
    ):
        raise missing()
    row = ctx.db.execute(text(_RFQ + "and r.no = :no"), {"s": ctx.supplier, "no": no}).mappings().first()
    if row is None:
        raise missing()
    return row


def _rfq_open(row: Any, now: datetime) -> bool:
    return (
        row["status"] == "sent"
        and not row["declined"]
        and row.get("autopilot_closed_at") is None
        and now < autopilot_buying.cutoff_of(row)
    )


def require_open(row: Any, revision: int, now: datetime) -> None:
    if row["revision"] != revision:
        raise stale()
    if not _rfq_open(row, now):
        raise PortalError(409, "rfq_closed", "The invitation is closed")


def _rfq(ctx: PortalContext, row: Any, now: datetime) -> dict[str, Any]:
    cutoff = autopilot_buying.cutoff_of(row).astimezone(UTC)
    lines = ctx.db.execute(
        text("select line_no, item_code, description, qty, uom from rfq_line where rfq_no = :no order by line_no"),
        {"no": row["no"]},
    ).mappings()
    is_open = _rfq_open(row, now)
    return {
        "id": row["id"],
        "no": row["no"],
        "revision": row["revision"],
        "status": "open" if is_open else "closed",
        "quote_cutoff_at": cutoff.isoformat(),
        "lines": [{**r, "qty": format(r["qty"], "f")} for r in lines],
    }


def rfq(ctx: PortalContext, no: str, now: datetime) -> dict[str, Any]:
    return _rfq(ctx, rfq_row(ctx, no), now)


def rfqs(ctx: PortalContext, after: int, limit: int | None, now: datetime) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    rows = ctx.db.execute(
        text(_RFQ + "and r.portal_id > :after order by r.portal_id limit :size"),
        {"s": ctx.supplier, "after": after, "size": size + 1},
    ).mappings()
    return page([_rfq(ctx, row, now) for row in rows], size)


_ORDER = (
    "select p.portal_id as id, p.no, p.status, v.version, v.snapshot, v.acknowledged_at "
    "from po p join lateral (select version, snapshot, acknowledged_at from po_version "
    "where po_no = p.no and sent_at is not null order by version desc limit 1) v on true "
    "where p.supplier_code = :s "
)


def _order(ctx: PortalContext, row: Any) -> dict[str, Any]:
    answer = ctx.db.execute(
        text(
            "select kind from po_change where po_no = :n and po_version = :v "
            "and (status in ('proposed', 'waiting_approval') or (kind = 'decline' and status = 'accepted')) "
            "order by id desc limit 1"
        ),
        {"n": row["no"], "v": row["version"]},
    ).scalar()
    answer_status = (
        "declined"
        if answer == "decline"
        else "change_pending"
        if answer
        else ("accepted" if row["acknowledged_at"] else "unanswered")
    )
    status = row["status"] if row["status"] in ("closed", "cancelled") else "sent"
    lines = [
        {
            "line_no": line["line_no"],
            "item_code": line.get("item_code"),
            "qty": format(Decimal(line["qty"]), "f"),
            "uom": line.get("uom"),
            "unit_price": format(round_money(Decimal(line["unit_price"])), "f"),
            "currency": "INR",
            "delivery_on": line.get("promised_date") or line.get("need_by"),
        }
        for line in row["snapshot"].get("lines", [])
        if line.get("status") != "cancelled"
    ]
    return {
        "id": row["id"],
        "no": row["no"],
        "version": row["version"],
        "status": status,
        "answer_status": answer_status,
        "lines": lines,
    }


def order(ctx: PortalContext, no: str) -> dict[str, Any]:
    row = ctx.db.execute(text(_ORDER + "and p.no = :n"), {"s": ctx.supplier, "n": no}).mappings().first()
    if row is None:
        raise missing()
    return _order(ctx, row)


def orders(ctx: PortalContext, after: int, limit: int | None) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    rows = ctx.db.execute(
        text(_ORDER + "and p.portal_id > :after order by p.portal_id limit :size"),
        {"s": ctx.supplier, "after": after, "size": size + 1},
    ).mappings()
    return page([_order(ctx, row) for row in rows], size)


def answer_order(
    ctx: PortalContext,
    po_no: str,
    *,
    po_version: int,
    answer: str,
    changes: list[dict[str, Any]],
    reason: str | None,
    key: str,
    now: datetime,
) -> dict[str, Any]:
    db = ctx.db
    order(ctx, po_no)
    reason = (reason or "").strip() or None
    changes = sorted(changes, key=lambda change: (change["line_no"], change["field"]))

    def write() -> dict[str, Any]:
        mapped = [
            {
                "line_no": change["line_no"],
                "kind": {"delivery_on": "date", "qty": "qty", "unit_price": "price"}[change["field"]],
                "value": change["value"],
            }
            for change in changes
        ]
        if answer != "change" and mapped:
            raise invalid("Line changes require a change answer")
        if answer in ("decline", "change") and not (reason or "").strip():
            raise invalid("A reason is required")
        if len({(c["line_no"], c["kind"]) for c in mapped}) != len(mapped):
            raise invalid("A line field can be changed only once")
        try:
            with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
                result = confirmation.supplier_answer(
                    domain,
                    ctx.tenant,
                    po_no,
                    po_version,
                    principal={
                        "supplier_code": ctx.supplier,
                        "channel": "portal",
                        "auth_ref": str(ctx.user_id),
                    },
                    source="portal",
                    source_ref=keyed_hash(key),
                    answer={"kind": answer, "changes": mapped, "reason": reason, "promised_dates": []},
                    now=now,
                    portal=ctx,
                )
                if answer == "accept":
                    confirmation._tell_buyer(domain, ctx.tenant, po_no, f"{po_no} was accepted by the supplier", "")
                domain.commit()
        except dispatch.DispatchError as exc:
            raise PortalError(exc.status, "order_refused", str(exc)) from None
        except confirmation.ConfirmationError as exc:
            raise PortalError(exc.status, "order_refused", str(exc)) from None
        status = {"to_buyer": "change_pending", "commitment_recorded": "change_applied"}.get(
            result["status"], result["status"]
        )
        if answer == "change" and result["version"] != po_version:
            status = "change_applied"
        audit.record(
            db,
            ctx.actor,
            "supplier_portal.order_answer",
            "po",
            po_no,
            after={
                "version": po_version,
                "status": status,
                "task_id": result["task_id"],
                "source": "portal",
                "source_ref": keyed_hash(key),
            },
        )
        return {"po_no": po_no, "po_version": result["version"], "status": status, "case_id": result["task_id"]}

    return replay(
        db,
        ctx.actor,
        f"answer/{po_no}",
        key,
        [po_version, answer, changes, reason],
        write,
        policy_revision=ctx.policy_version.revision,
    )


def _erp_payment_status(db: Session, supplier: str, invoice_no: str) -> str | None:
    # Step 5 also retains reversed observations, which remain visible as payment issues.
    status = db.execute(
        text("""
            select lower(payload ->> 'status')
            from erp_document_observation
            where entity = 'payment_status'
              and payload ->> 'supplier_code' = :supplier
              and payload ->> 'invoice_no' = :invoice
            order by payload ->> 'as_of' desc nulls last, source_at desc nulls last,
                     accepted_at desc, external_system, external_key
            limit 1
        """),
        {"supplier": supplier, "invoice": invoice_no},
    ).scalar()
    if not isinstance(status, str):
        return None
    return {
        "paid": "paid",
        "part_paid": "part_paid",
        "unpaid": "awaiting_payment",
        "awaiting_payment": "awaiting_payment",
        "nonpayment_clearing": "awaiting_payment",
        "failed": "payment_issue",
        "reversed": "payment_issue",
        "payment_issue": "payment_issue",
    }.get(status)


def payments(ctx: PortalContext, after: int, limit: int | None) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    erp = ownership.owner_of(ctx.db, "payment_status", "status") == "erp"
    # With ERP ownership, count the page only after omitting invoices with no visible status.
    rows = ctx.db.execute(
        text(
            "select i.portal_id, i.supplier_invoice_no, i.status, "
            "exists (select 1 from payment_allocation a join payment p on p.no = a.payment_no "
            "where a.invoice_no = i.no and p.supplier_code = i.supplier_code and p.status = 'settled' "
            "and a.amount > 0) as has_settlement, "
            "exists (select 1 from payment_allocation a join payment p on p.no = a.payment_no "
            "where a.invoice_no = i.no and p.supplier_code = i.supplier_code and p.status in ('failed', 'reversed') "
            "and coalesce((select sum(b.amount) from payment_allocation b join payment q on q.no = b.payment_no "
            "where b.invoice_no = i.no and q.supplier_code = i.supplier_code and q.status = 'settled' "
            "and q.settled_at > p.failed_at), 0) < a.amount) as issue "
            "from invoice i where i.supplier_code = :s and i.portal_id > :after "
            "and i.type = 'invoice' and i.status in ('approved', 'part_paid', 'paid') "
            "order by i.portal_id limit :size"
        ),
        {"s": ctx.supplier, "after": after, "size": None if erp else size + 1},
    )
    results = []
    for identity, number, status, has_settlement, issue in rows:
        if erp:
            visible = _erp_payment_status(ctx.db, ctx.supplier, number)
        elif status == "paid":
            visible = "paid"
        elif issue:
            visible = "payment_issue"
        else:
            visible = "part_paid" if status == "part_paid" or has_settlement else "awaiting_payment"
        if visible is not None:
            results.append({"id": identity, "invoice_no": number, "status": visible})
            if len(results) > size:
                break
    return page(results, size)


class PolicyEdit(Policy):
    expected_revision: PositiveInt
    effective_from: date
    reason: str


def publish_policy(db: Session, tenant: str, user_id: int, body: PolicyEdit, key: str, now: datetime) -> dict[str, Any]:
    permissions.need(db, user_id, "admin.settings")
    if user_id not in active_people(tenant):
        raise permissions.refused("admin.settings")
    actor = user(user_id)
    day = now.astimezone(IST).date()
    policy = Policy.model_validate(body.model_dump())

    def write() -> dict[str, Any]:
        lock(db, "supplier portal policy")
        if not body.reason.strip() or body.effective_from < day:
            raise invalid("A reason and a current or future effective date are required")
        old = policy_for(db, body.effective_from)
        if old.revision != body.expected_revision:
            raise stale()
        revision = db.execute(text("select max(revision) + 1 from supplier_portal_policy_version")).scalar_one()
        db.execute(
            text(
                "insert into supplier_portal_policy_version "
                "(revision, effective_from, policy, created_by, created_at, reason, finance_review_sla_hours) "
                "select :r, :d, cast(:p as jsonb), :u, :n, :reason, finance_review_sla_hours "
                "from supplier_portal_policy_version where revision = :old"
            ),
            {
                "r": revision,
                "d": body.effective_from,
                "p": policy.model_dump_json(),
                "u": user_id,
                "n": now,
                "reason": body.reason.strip(),
                "old": old.revision,
            },
        )
        new = PolicyVersion(policy=policy, revision=revision, effective_from=body.effective_from).model_dump(
            mode="json"
        )
        setting_changes.record_applied(
            db,
            actor,
            tenant=tenant,
            area="policy",
            key="supplier_portal",
            old=old.model_dump(mode="json"),
            new=new,
            reason=body.reason.strip(),
        )
        return new

    result = replay(db, actor, "supplier-portal-policy", key, body.model_dump(mode="json"), write)
    emails.send_queued(db)
    return result
