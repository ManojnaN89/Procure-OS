"""Supplier-scoped portal views and audited write receipts."""

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from pydantic import PositiveInt
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.capabilities import active_people
from p2p.erp import ownership
from p2p.formulas import matching
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import confirmation, dispatch, versions
from p2p.platform import audit, company_state, emails, input_policy, permissions, setting_changes, storage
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
from p2p.sourcing import autopilot_buying, line_scope, rfq_document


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


PORTAL_ON_ACTIVATION = "supplier_portal_on_activation"


def open_on_activation(db: Session, supplier: str, actor: Actor, now: datetime) -> int | None:
    """When the company says so (setting `supplier_portal_on_activation`), a newly active supplier's primary contact may
    sign in to the portal. Nothing changes for a supplier that already has a membership (a buyer may have turned it
    off) or no primary contact with an email. Returns the membership id it made. The caller commits."""
    from p2p.platform import settings  # noqa: PLC0415 - one setting read

    if settings.value(db, PORTAL_ON_ACTIVATION, "false") != "true" or actor.kind != "user":
        return None
    if db.execute(text("select 1 from supplier_portal_user where supplier_code = :s"), {"s": supplier}).first():
        return None
    contact = db.execute(
        text(
            "select id, email from supplier_contact where supplier_code = :s and is_primary "
            "and nullif(trim(email), '') is not null order by id limit 1"
        ),
        {"s": supplier},
    ).first()
    if contact is None:
        return None
    email = canonical_email(str(contact.email))
    membership_id = int(
        db.execute(
            text(
                "insert into supplier_portal_user "
                "(supplier_code, contact_id, canonical_email, enabled, revision, created_by, created_at) "
                "values (:s, :c, :e, true, 1, :u, :n) on conflict (supplier_code, canonical_email) do nothing "
                "returning id"
            ),
            {"s": supplier, "c": contact.id, "e": email, "u": int(actor.id), "n": now},
        ).scalar_one()
    )
    audit.record(
        db, actor, "supplier_portal.membership", "supplier_portal_user", membership_id,
        after={"supplier": supplier, "enabled": True, "revision": 1},
        reason="the supplier was activated; the company opens the portal to its primary contact",
    )  # fmt: skip
    return membership_id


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
    "r.delivery_location, r.request_no, r.delivery_terms, r.payment_terms_proposed, r.buyer, "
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
    lines = line_scope.for_supplier(
        ctx.db, row["no"], ctx.supplier,
        [dict(r) for r in ctx.db.execute(
            text("select line_no, item_code, description, qty, uom, need_by from rfq_line where rfq_no = :no order by line_no"),
            {"no": row["no"]},
        ).mappings()],
    )  # fmt: skip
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
    row = rfq_row(ctx, no)
    detail = _rfq(ctx, row, now)
    name, address, _ = rfq_document.delivery_place(ctx.db, row)
    buyer, buyer_email, _ = rfq_document._buyer(ctx.db, row["buyer"])
    policy = input_policy.load(ctx.db)
    items = {
        r["code"]: r
        for r in ctx.db.execute(
            text("select code, base_uom, attributes from item where code = any(:codes)"),
            {"codes": [line["item_code"] for line in detail["lines"] if line["item_code"]]},
        ).mappings()
    }
    for line in detail["lines"]:
        item = items.get(line["item_code"])
        attrs = item["attributes"] if item and line["uom"] == item["base_uom"] else None
        line["whole_quantity"] = policy.whole(line["uom"], attrs)
        line["max_quantity"] = str(min(policy.max_qty, Decimal(line["qty"])))
    return {
        **detail,
        "delivery_place": {"name": name, "address": address},
        "buyer_contact": {"name": buyer, "email": buyer_email} if buyer or buyer_email else None,
        "terms": {
            "payment": row["payment_terms_proposed"] or rfq_document.payment_terms(ctx.db, ctx.supplier),
            "delivery": row["delivery_terms"] or "Delivered to the address above",
            "quote_by": row["due_date"],
        },
    }


def rfqs(ctx: PortalContext, after: int, limit: int | None, now: datetime) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    rows = ctx.db.execute(
        text(_RFQ + "and r.portal_id > :after order by r.portal_id limit :size"),
        {"s": ctx.supplier, "after": after, "size": size + 1},
    ).mappings()
    return page([_rfq(ctx, row, now) for row in rows], size)


def rfqs_to_quote(ctx: PortalContext, now: datetime) -> list[dict[str, Any]]:
    rows = ctx.db.execute(
        text(
            _RFQ + "and r.status = 'sent' and not exists (select 1 from quote q "  # noqa: S608
            "where q.rfq_no = r.no and q.supplier_code = i.supplier_code) order by r.portal_id"
        ),
        {"s": ctx.supplier},
    ).mappings()
    return [
        {"id": row["id"], "no": row["no"], "due_at": autopilot_buying.cutoff_of(dict(row)).isoformat()}
        for row in rows
        if _rfq_open(row, now)
    ]


_ORDER = (
    "select p.portal_id as id, p.no, p.status, p.version as current_version, p.ship_to_location, "
    "v.version, v.snapshot, v.acknowledged_at, v.document_id, v.id as issued_id, a.kind as answer_kind, "
    "exists (select 1 from po_version old where old.po_no = p.no and old.version < v.version "
    "and old.sent_at is not null and coalesce(old.snapshot ->> 'supplier_code', p.supplier_code) = p.supplier_code) as revised "
    "from po p join lateral (select id, version, snapshot, acknowledged_at, document_id from po_version "
    "where po_no = p.no and sent_at is not null and version = coalesce(:issued_version, version) "
    "and coalesce(snapshot ->> 'supplier_code', p.supplier_code) = p.supplier_code "
    "order by version desc limit 1) v on true "
    "left join lateral (select kind from po_change where po_no = p.no and po_version = v.version "
    "and (status in ('proposed', 'waiting_approval') or (kind = 'decline' and status = 'accepted')) "
    "order by id desc limit 1) a on true "
    "where p.supplier_code = :s "
)


def order_answer_status(row: Any) -> str:
    answer = row["answer_kind"]
    return (
        "declined"
        if answer == "decline"
        else "change_pending"
        if answer
        else ("accepted" if row["acknowledged_at"] else "unanswered")
    )


def _order(row: Any) -> dict[str, Any]:
    # The supplier sees whether goods arrived, not the buyer's internal approval and acknowledgement states.
    status = row["status"] if row["status"] in ("closed", "cancelled", "received", "part_received") else "sent"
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
        "answer_status": order_answer_status(row),
        "lines": lines,
        "pdf_url": (
            f"/api/supplier-portal/orders/{quote(row['no'], safe='')}/versions/{row['version']}/pdf"
            if row["document_id"] is not None
            else None
        ),
    }


def order(ctx: PortalContext, no: str, *, issued_version: int | None = None) -> dict[str, Any]:
    row = (
        ctx.db.execute(
            text(_ORDER + "and p.no = :n"),
            {"s": ctx.supplier, "n": no, "issued_version": issued_version},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise missing()
    return _order(row)


def order_pdf(ctx: PortalContext, no: str, version: int) -> bytes:
    issued = ctx.db.execute(
        text(
            "select 1 from po p join po_version v on v.po_no = p.no "
            "where p.no = :n and p.supplier_code = :s and v.version = :v "
            "and v.sent_at is not null and v.document_id is not null "
            "and coalesce(v.snapshot ->> 'supplier_code', p.supplier_code) = p.supplier_code"
        ),
        {"n": no, "v": version, "s": ctx.supplier},
    ).scalar()
    if issued is None:
        raise missing()
    try:
        pdf = versions.stored_pdf(ctx.db, ctx.tenant, no, version)
    except storage.StorageError:
        raise missing() from None
    if pdf is None:
        raise missing()
    return pdf


def orders(ctx: PortalContext, after: int, limit: int | None) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    rows = ctx.db.execute(
        text(_ORDER + "and p.portal_id > :after order by p.portal_id limit :size"),
        {"s": ctx.supplier, "after": after, "size": size + 1, "issued_version": None},
    ).mappings()
    return page([_order(row) for row in rows], size)


def open_issued_orders(ctx: PortalContext) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in ctx.db.execute(
            text(_ORDER + "and p.status not in ('cancelled', 'closed', 'received') order by p.portal_id"),
            {"s": ctx.supplier, "issued_version": None},
        ).mappings()
    ]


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
    acceptance: dict[str, Any] | None = None,
    promised_dates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The signed-in supplier's answer. Accepting may promise a delivery date per line: one inside the tolerance is
    recorded, a later one goes to the buyer like a change (the same rules as the order email's link)."""
    db = ctx.db
    order(ctx, po_no)
    promised = sorted(promised_dates or [], key=lambda line: line["line_no"])
    dates = [{"line_no": line["line_no"], "date": line["date"].isoformat()} for line in promised]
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
        if answer != "accept" and promised:
            raise invalid("Promised dates go with an acceptance")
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
                    answer={
                        "kind": answer,
                        "changes": mapped,
                        "reason": reason,
                        "promised_dates": dates,
                        "acceptance": acceptance,
                    },  # fmt: skip
                    now=now,
                    portal=ctx,
                )
                if answer == "accept" and result["status"] == "accepted":  # a later promised date is a change task
                    confirmation._tell_buyer(domain, ctx.tenant, po_no, f"{po_no} was accepted by the supplier", "")
                domain.commit()
        except dispatch.DispatchError as exc:
            raise PortalError(exc.status, "order_refused", str(exc)) from None
        except confirmation.ConfirmationError as exc:
            raise PortalError(exc.status, "order_refused", str(exc)) from None
        status = {
            "to_buyer": "change_pending",
            "to_purchase_manager": "change_pending",
            "commitment_recorded": "change_applied",
        }.get(result["status"], result["status"])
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
        [po_version, answer, changes, reason]
        + ([acceptance] if acceptance is not None else [])
        + ([dates] if dates else []),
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


def _money(amount: Decimal | None) -> str | None:
    return format(round_money(amount), ".2f") if amount is not None else None


def _local_transfers(ctx: PortalContext, invoice_no: str) -> list[dict[str, Any]]:
    rows = ctx.db.execute(
        text("""
            select p.amount, p.tds_amount, coalesce(p.value_date, p.paid_on) as paid_date, p.utr,
                case when totals.invoice_count = 1 then p.amount
                     when totals.invoices_only and p.msme_interest = 0 and totals.cash = p.amount
                         then greatest(a.amount - a.discount, 0)
                end as net_paid
            from invoice i
            join payment_allocation a on a.invoice_no = i.no
            join payment p on p.no = a.payment_no and p.supplier_code = i.supplier_code
            cross join lateral (
                select count(*) filter (where j.type = 'invoice') as invoice_count,
                       bool_and(j.type = 'invoice') as invoices_only,
                       sum(greatest(b.amount - b.discount, 0)) as cash
                from payment_allocation b join invoice j on j.no = b.invoice_no
                where b.payment_no = p.no and j.supplier_code = i.supplier_code
            ) totals
            where i.no = :invoice and i.supplier_code = :supplier and p.status = 'settled'
            order by coalesce(p.value_date, p.paid_on) nulls last, p.no
        """),
        {"supplier": ctx.supplier, "invoice": invoice_no},
    ).mappings()
    # The bank confirms the whole transfer. Credits and interest can prevent exact attribution to one
    # invoice in a combined transfer, so only report an invoice share when the recorded amounts agree.
    return [
        {
            "transfer_amount": _money(row["amount"]),
            "transfer_tds": _money(row["tds_amount"]),
            "net_paid": _money(row["net_paid"]),
            "paid_date": row["paid_date"].isoformat() if row["paid_date"] else None,
            "bank_reference": row["utr"],
            "currency": "INR",
        }
        for row in rows
    ]


def _erp_transfers(ctx: PortalContext, invoice_no: str) -> list[dict[str, Any]]:
    rows = ctx.db.execute(
        text("""
            select payload ->> 'amount' as amount, payload ->> 'paid_on' as paid_date,
                   payload ->> 'payment_ref' as reference, payload ->> 'currency' as currency
            from erp_document_observation
            where entity = 'payment_status'
              and payload ->> 'supplier_code' = :supplier
              and payload ->> 'invoice_no' = :invoice
              and active and lower(payload ->> 'status') in ('paid', 'part_paid')
            order by paid_date nulls last, reference
        """),
        {"supplier": ctx.supplier, "invoice": invoice_no},
    ).mappings()
    return [
        {
            "transfer_amount": None,
            "transfer_tds": None,
            "net_paid": _money(Decimal(row["amount"])) if row["amount"] is not None else None,
            "paid_date": row["paid_date"],
            "bank_reference": row["reference"],
            "currency": row["currency"] or "INR",
        }
        for row in rows
    ]


_MATCH_HOLDS = {
    matching.PRICE: ("The invoice price is higher than the order price.", "Check the price against the order."),
    matching.QTY: (
        "The invoice quantity is higher than the quantity confirmed as received.",
        "Check the quantity and share your delivery proof with the buyer.",
    ),
    matching.SERVICE: ("The billed service is awaiting confirmation.", "Share your completion proof with the buyer."),
    matching.ARITH: ("The invoice amounts do not add up.", "Check the line amounts, tax and total with Accounts."),
    matching.IRN: ("The invoice is missing its Invoice Reference Number.", "Send Accounts the e-invoice with its IRN."),
    matching.GSTIN: (
        "The GST number does not match the order or supplier record.",
        "Check the GST numbers with Accounts.",
    ),
    matching.GSTIN_MISSING: ("The invoice is missing a GST number.", "Check the GST numbers with Accounts."),
    matching.TAX: ("The invoice includes GST that needs review.", "Check the GST charged with Accounts."),
    matching.TAX_HEAD: (
        "The invoice uses a different type of GST than expected.",
        "Check the GST split with Accounts.",
    ),
    matching.GST: ("The invoice GST differs from the order.", "Check the GST rate and amount with Accounts."),
}
_OTHER_HOLDS = {
    "duplicate": ("This invoice may already be on file.", "Ask Accounts to check the invoice number before resending."),
    "tax": ("Accounts needs to check the invoice tax details.", "Check the GST details with Accounts."),
    "match": (
        "Accounts needs to check the invoice against the order or delivery.",
        "Have the order and delivery proof ready when contacting Accounts.",
    ),
}


def _payment_holds(row: Any) -> list[dict[str, str]]:
    messages = [_MATCH_HOLDS[code] for code in row["hold_codes"] if code in _MATCH_HOLDS]
    if not messages:
        messages = [
            _OTHER_HOLDS.get(
                row["payment_block"],
                ("Accounts is reviewing the invoice.", "Ask Accounts for an update and give them your invoice number."),
            )
        ]
    return [{"reason": reason, "next_step": step} for reason, step in messages]


def payment_items(
    ctx: PortalContext, after: int = 0, count: int | None = None, *, include_held: bool = False
) -> Iterator[dict[str, Any]]:
    erp = ownership.owner_of(ctx.db, "payment_status", "status") == "erp"
    # With ERP ownership, count the page only after omitting invoices with no visible status.
    rows = ctx.db.execute(
        text(
            "select i.portal_id, i.no, i.supplier_invoice_no, i.status, "
            "i.invoice_date, i.total, i.tds_amount, i.due_date, i.paid_on, "
            "i.payment_block, case when i.status = 'blocked' then array("
            "select distinct r.code from match_result m "
            "cross join lateral unnest(array_append(m.reasons, m.reason_codes)) as r(code) "
            "where m.invoice_no = i.no and m.result = 'blocked' and m.resolved_at is null order by r.code"
            ") end as hold_codes, "
            "exists (select 1 from payment_allocation a join payment p on p.no = a.payment_no "
            "where a.invoice_no = i.no and p.supplier_code = i.supplier_code and p.status = 'settled' "
            "and a.amount > 0) as has_settlement, "
            "exists (select 1 from payment_allocation a join payment p on p.no = a.payment_no "
            "where a.invoice_no = i.no and p.supplier_code = i.supplier_code and p.status in ('failed', 'reversed') "
            "and coalesce((select sum(b.amount) from payment_allocation b join payment q on q.no = b.payment_no "
            "where b.invoice_no = i.no and q.supplier_code = i.supplier_code and q.status = 'settled' "
            "and q.settled_at > p.failed_at), 0) < a.amount) as issue "
            "from invoice i where i.supplier_code = :s and i.portal_id > :after "
            "and i.type = 'invoice' and (i.status in ('approved', 'part_paid', 'paid') "
            "or (:held and i.status = 'blocked')) "
            "order by i.portal_id limit :size"
        ),
        {"s": ctx.supplier, "after": after, "size": None if erp else count, "held": include_held},
    ).mappings()
    found = 0
    for row in rows:
        number, status = row["supplier_invoice_no"], row["status"]
        held = status == "blocked"
        visible: str | None
        if held:
            visible = "on_hold"
        elif erp:
            visible = _erp_payment_status(ctx.db, ctx.supplier, number)
        elif status == "paid":
            visible = "paid"
        elif row["issue"]:
            visible = "payment_issue"
        else:
            visible = "part_paid" if status == "part_paid" or row["has_settlement"] else "awaiting_payment"
        if visible is None:
            continue
        transfers = []
        if not held:
            transfers = _erp_transfers(ctx, number) if erp else _local_transfers(ctx, row["no"])
        net = None
        if transfers and all(p["net_paid"] is not None and p["currency"] == "INR" for p in transfers):
            net = sum((Decimal(p["net_paid"]) for p in transfers), Decimal(0))
        elif not transfers and visible == "awaiting_payment":
            net = Decimal(0)
        paid_dates = [p["paid_date"] for p in transfers if p["paid_date"]]
        paid_on = row["paid_on"] if not erp and visible in ("paid", "part_paid") else None
        yield {
            "id": row["portal_id"],
            "invoice_no": number,
            "status": visible,
            "invoice_date": row["invoice_date"],
            "gross_amount": _money(row["total"]),
            "tds_deducted": _money(row["tds_amount"]),
            "currency": "INR",
            "net_paid": _money(net),
            "due_date": row["due_date"],
            "paid_date": max(paid_dates, default=paid_on.isoformat() if paid_on else None),
            "payments": transfers,
            **({"holds": _payment_holds(row)} if held else {}),
        }
        found += 1
        if count is not None and found >= count:
            break


def payments(ctx: PortalContext, after: int, limit: int | None) -> dict[str, Any]:
    size = page_limit(ctx, limit)
    return page(list(payment_items(ctx, after, size + 1, include_held=True)), size)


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
