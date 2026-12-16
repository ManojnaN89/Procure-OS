"""Purchase-order decisions, timed release and the outbound claim boundary."""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot, autopilot_capacity, autopilot_feedback
from p2p.agents.autopilot_policy import business_date, lock_switch, policy_in_force, require_tenant
from p2p.approvals import budget, budget_periods, rules
from p2p.approvals.workflow import name_of, org_code_of
from p2p.erp import freshness
from p2p.formulas.calendar import IST
from p2p.formulas.orders import approval_value
from p2p.masters import suppliers
from p2p.orders import (
    approved_versions,
    contracts,
    dispatch,
    quotes,
    short_award,
    small_decisions,
    touchless,
    versions,
    workflow,
)
from p2p.platform import audit, notifications, outbox, permissions, routing, tasks, worker
from p2p.platform.rows import rows
from p2p.platform.sod import Actor
from p2p.sourcing import documents, price_history

JOB = "autopilot_po_release"
UNDO_RIGHTS = ("po.create", "sourcing.route_approve")


class ReleaseError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Release:
    po_no: str
    version: int
    state: str
    drafted_at: datetime
    available_at: datetime
    policy_revision: int
    can_undo: bool
    reason_code: str | None
    task_id: int | None
    external_at: datetime | None


def lock_cases(db: Session, case_keys: list[str]) -> None:
    lock_switch(db)
    for key in sorted(set(case_keys)):
        db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"buying:{key}"})


def request_cases(db: Session, request_nos: list[str]) -> list[str]:
    if not request_nos:
        return []
    upstream = rows(
        db,
        """
        select distinct subject_ref, case_key from autopilot_log
        where subject_type = 'request' and subject_ref = any(:requests)
        and action in ('request.create', 'request.approve')
    """,
        requests=request_nos,
    )
    linked = {row["subject_ref"] for row in upstream}
    return sorted({row["case_key"] for row in upstream} | {f"request:{no}" for no in request_nos if no not in linked})


def rfq_cases(db: Session, no: str) -> list[str]:
    return request_cases(
        db,
        [
            r["request_no"]
            for r in rows(
                db, "select distinct request_no from rfq_line where rfq_no = :n and request_no is not null", n=no
            )
        ],
    )


def po_cases(db: Session, no: str) -> list[str]:
    return request_cases(
        db,
        [
            r["request_no"]
            for r in rows(
                db, "select distinct request_no from po_line_source where po_no = :n and request_no is not null", n=no
            )
        ],
    )


def find(db: Session, no: str, version: int) -> dict[str, Any] | None:
    found = rows(db, "select * from autopilot_po_release where po_no = :n and version = :v", n=no, v=version)
    return found[0] if found else None


def _external(db: Session, case_keys: list[str]) -> datetime | None:
    requests = [key.removeprefix("request:") for key in case_keys if key.startswith("request:")]
    return db.execute(
        text("""
        with related_requests as (
            select unnest(cast(:requests as text[])) as no
            union
            select subject_ref from autopilot_log where case_key = any(:keys)
            and subject_type = 'request' and action in ('request.create', 'request.approve')
        )
        select min(egress) from (
            select coalesce(i.claimed_at, m.sent_at, p.posted_at) as egress
            from autopilot_buying_intent i
            left join email_message m on i.channel = 'mail' and m.message_id = i.intent_ref
            left join erp_posting p on i.channel = 'erp' and p.id::text = i.intent_ref
            where i.case_keys && cast(:keys as text[])
            union all
            select m.sent_at from rfq_line l
            join email_message m on m.linked_type = 'rfq' and m.linked_id = l.rfq_no
            where l.request_no in (select no from related_requests) and m.direction = 'out' and m.status = 'sent'
            union all
            select p.posted_at from po_line_source s
            join erp_posting p on p.entity = 'po' and p.document_no = s.po_no
            where s.request_no in (select no from related_requests) and p.status = 'posted'
        ) transmissions
    """),
        {"keys": case_keys, "requests": requests},
    ).scalar()


def present(db: Session, row: dict[str, Any], now: datetime) -> Release:
    observed = (row["external_at"], _external(db, row["case_keys"]))
    external = min((at for at in observed if at is not None), default=None)
    cutoff = "external_release" if external else "undo_expired" if now >= row["available_at"] else None
    reason = row["reason_code"] or cutoff
    return Release(
        row["po_no"],
        row["version"],
        row["state"],
        row["drafted_at"],
        row["available_at"],
        row["policy_revision"],
        external is None
        and now < row["available_at"]
        and row["state"] in {"held", "awaiting_approval", "stopped", "releasing"},
        reason,
        row["task_id"],
        external,
    )


def _head(db: Session, po_no: str, version: int) -> dict[str, Any]:
    po = workflow._locked(db, po_no)
    if po["version"] != version or po["status"] == "cancelled":
        raise ReleaseError("This purchase order version is no longer current")
    return po


def _basis(db: Session, po: dict[str, Any], now: datetime) -> dict[str, Any]:
    from p2p.sourcing.autopilot_buying import comparison_basis

    return comparison_basis(db, po, business_date(now))


def agreed_by(db: Session, line: dict[str, Any]) -> int | None:
    """The proposal by which an approver agreed the award of a line that had too few qualifying quotes."""
    if line["qualifying_count"] >= line["minimum"]:
        return None
    return short_award.approval_of(db, line["rfq_no"])


def _judged(db: Session, po: dict[str, Any], today: date) -> Decimal:
    """The value the split rule judges: the order's own value plus what earlier orders to the same supplier for the same
    items took in the window (orders/small_decisions.py). Both the approval band and the Autopilot limit use it."""
    return small_decisions.split_judged(db, po, approval_value(po), today)[0]


def _band(db: Session, po: dict[str, Any], today: date) -> rules.ApprovalRule:
    """The PO approval band on the value the split rule judges, as `workflow.submit` takes it."""
    return rules.find_rule(db, "po", _judged(db, po, today), today)


def split_crosses(db: Session, po: dict[str, Any], today: date) -> bool:
    """True when the added-up value of a split purchase falls in another band than the order's own value: Autopilot
    does not release it, and it goes to the people that band names. Audited (`po.split_check`) when it does."""
    own = approval_value(po)
    judged, earlier, split_rule = small_decisions.split_judged(db, po, own, today)
    if judged == own:
        return False
    mine, added = rules.find_rule(db, "po", own, today), rules.find_rule(db, "po", judged, today)
    crosses = (mine.code, mine.version) != (added.code, added.version)
    if crosses:
        audit.record(
            db, autopilot.ACTOR, "po.split_check", "po", po["no"],
            after={"own": str(own), "judged": str(judged), "orders": earlier, "band": added.code, "released": False},
            reason="added up with earlier orders to the same supplier for the same items, the order is in a higher "
            "band: it goes to approval, not out by Autopilot",
            rule_version=split_rule,
        )  # fmt: skip
    return crosses


def prepare_release(db: Session, tenant: str, po_no: str, version: int, *, now: datetime) -> Release:
    require_tenant(db, tenant)
    cases = po_cases(db, po_no)
    lock_cases(db, cases)
    po = _head(db, po_no, version)
    if existing := find(db, po_no, version):
        return present(db, existing, now)
    policy = policy_in_force(db, business_date(now))
    if policy.po_mode != "local":
        raise ReleaseError("The purchase order stage is not owned locally")
    basis = _basis(db, po, now)
    # the Autopilot limit is judged on the added-up value, so a purchase split into small orders cannot slip under it
    own = approval_value(po)
    judged, earlier, _ = small_decisions.split_judged(db, po, own, business_date(now))
    directed = db.execute(
        text("""
        select exists (select 1 from audit_event where entity = 'po' and entity_id = :n
            and action = 'po.create' and actor_type = 'user')
    """),
        {"n": po_no},
    ).scalar_one()
    automatic = (
        policy.enabled
        and not policy.trial_mode
        and po["status"] == "draft"
        and po["taxable"] <= policy.autopilot_limit
        and not directed
        and not basis["override_reason"]
        and not any(agreed_by(db, line) for line in basis["comparison"])  # a person agreed it: a person approves it
        and not split_crosses(db, po, business_date(now))
        and judged <= policy.autopilot_limit
    )
    state = "held" if automatic else "awaiting_approval"
    available = now + timedelta(minutes=policy.undo_minutes)
    row = (
        db.execute(
            text("""
        insert into autopilot_po_release (po_no, version, case_keys, basis, policy_revision, drafted_at, available_at, state)
        values (:n, :v, :keys, cast(:basis as jsonb), :rev, :now, :available, :state) returning *
    """),
            {
                "n": po_no,
                "v": version,
                "keys": cases,
                "basis": json.dumps(basis, default=str),
                "rev": policy.revision,
                "now": now,
                "available": available,
                "state": state,
            },
        )
        .mappings()
        .one()
    )
    audit.record(
        db,
        autopilot.ACTOR,
        "autopilot.po_prepare",
        "po",
        po_no,
        after={
            "version": version,
            "state": state,
            "available_at": available,
            "basis": basis,
            "limit": {"value": judged, "own": own, "orders": earlier, "limit": policy.autopilot_limit},
        },
        rule_version=f"autopilot:v{policy.revision}",
    )
    release = dict(row)
    if state == "held":
        decision = _gate(db, tenant, po, release, now, "po.draft")
        if not decision.allowed:
            release = stop_or_hold(db, release, decision)
    if release["state"] == "held":
        autopilot_feedback.po_queued(db, tenant, po_no, po["supplier_code"], now, available)
        schedule(tenant, po_no, version, available)
    return present(db, release, now)


def schedule(tenant: str, no: str, version: int, at: datetime) -> None:
    worker.enqueue(tenant, JOB, {"po_no": no, "version": version}, run_at=at, key=f"{no}:{version}:{at.isoformat()}")


def _baseline(db: Session, po: dict[str, Any], line: dict[str, Any], today: date) -> tuple[Any, str]:
    """What the price check compares a line with: the last price paid for the item here by another order (ours or the
    old system's history), else the request estimate. A contract line's estimate is the contract price itself, so it
    cannot be the baseline of a contract that has jumped."""
    paid = (
        price_history.last_paid_at(
            db, line["item_code"], po["ship_to_location"], line["uom"], today, excluding=po["no"]
        )
        if line["item_code"]
        else None
    )
    if paid is not None and paid.price > 0:
        return paid.price, "last_paid"
    return line["est_price"], "estimate"


def _facts(db: Session, po: dict[str, Any], row: dict[str, Any], now: datetime) -> dict[str, Any]:
    from p2p.sourcing.service import contract_options

    today = business_date(now)
    no = po["no"]
    lines = rows(
        db,
        """
        select l.*, d.route, d.route_rule, q.valid_until
        from po_line l
        left join sourcing_decision d on d.request_no = l.request_no and d.line_no = l.request_line_no
        left join quote q on l.source = 'award' and q.no = l.source_ref
        where l.po_no = :n and l.status <> 'cancelled' order by l.line_no
    """,
        n=no,
    )
    baselines = {r["line_no"]: _baseline(db, po, r, today) for r in lines}
    supplier = po["supplier_code"]
    active = db.execute(text("select status from supplier where code = :s for share"), {"s": supplier}).scalar()
    band = _band(db, po, today)
    routes = [
        "price_list"
        if r["source_ref"] == "price_list"
        else r["route"] or ("quotation" if r["source"] == "award" else r["source"])
        for r in lines
    ]
    usage = {
        r["source_ref"]: contracts.usage(db, r["source_ref"])
        for r in lines
        if r["source"] == "contract" and r["source_ref"] not in (None, "price_list")
    }
    checks = budget.check_order(db, no, today)
    current_basis = _basis(db, po, now) if row["basis"].get("comparison") else row["basis"]
    valid = all(r["valid_until"] is None or r["valid_until"] >= today for r in lines)
    for line in current_basis.get("comparison", []):
        chosen = [offer for offer in line["offers"] if offer["supplier"] == supplier]
        valid = valid and bool(chosen) and all(offer["eligible"] for offer in chosen)
    for line in lines:
        if line["source_ref"] in usage and line["item_code"]:
            options = contract_options(db, line["item_code"], line["uom"], today, po["ship_to_location"])
            valid = valid and any(
                option.record_id == line["price_record_id"] and option.min_qty <= line["qty"] for option in options
            )
    required_feeds = freshness.required_entities(db, touchless.FRESH_FROM)
    locked = budget_periods.is_locked(db, today.strftime("%Y-%m"))
    recommendation_id = row["basis"].get("recommendation", {}).get("id")
    return {
        "po_taxable": po["taxable"],
        "limit_value": _judged(db, po, today),  # what the Autopilot limit is checked against (a split added up)
        "buying_route": routes,
        "erp_entities": required_feeds,
        "freshness": autopilot.freshness_facts(db, required_feeds, now=now),
        "location": po["ship_to_location"],
        "budget": [
            {
                "ref": b.gl_code,
                "taxable": b.check.requested,
                "available": b.check.available if b.check.available is not None else b.check.requested,
                "locked": locked,
            }
            for b in checks
        ]
        # stock from the plan has no budget to run out of: the same row the request's own approval gives it
        or (
            [
                {
                    "ref": "not budgeted",
                    "level": "none",
                    "available": po["taxable"],
                    "taxable": po["taxable"],
                    "locked": False,
                }
            ]
            if budget.order_unbudgeted(db, no)
            else []
        ),
        "supplier": [
            {
                "code": supplier,
                "active": active == "active",
                "eligible": valid and suppliers.order_contact(db, supplier) is not None,
                "documents_valid": documents.check_supplier(db, supplier, today).ok,
            }
        ],
        "contract": [
            {"ref": code, "remaining_value": u.max_value, "remaining_qty": None, "draw_qty": 0, "draw_value": u.used}
            for code, u in usage.items()
        ],
        "price": [
            {
                "line_no": r["line_no"],
                "baseline_unit_price": baselines[r["line_no"]][0],
                "baseline_source": baselines[r["line_no"]][1],
                "proposed_unit_price": r["unit_price"],
            }
            for r in lines
        ],
        "quotes": [
            {
                "line_no": line["line_no"],
                "qualifying_count": line["qualifying_count"],
                "required_count": line["minimum"],
                "rule_version": line["rule_version"],
                "agreed_by": agreed_by(db, line),
            }
            for line in current_basis.get("comparison", [])
        ],
        "rules": [{"resolved": True, "version": band.version, "ref": band.code}],
        "recommendation_id": recommendation_id if isinstance(recommendation_id, int) else None,
    }


def _change(db: Session, row: dict[str, Any], state: str, **fields: Any) -> dict[str, Any]:
    updated = (
        db.execute(
            text("""
        update autopilot_po_release set state = :state, task_id = coalesce(:task_id, task_id),
            reason_code = :reason_code, capacity_ref = coalesce(:capacity_ref, capacity_ref)
        where po_no = :n and version = :v returning *
    """),
            {
                "n": row["po_no"],
                "v": row["version"],
                "state": state,
                "task_id": fields.get("task_id"),
                "reason_code": fields.get("reason_code"),
                "capacity_ref": fields.get("capacity_ref"),
            },
        )
        .mappings()
        .one()
    )
    audit.record(
        db,
        autopilot.ACTOR,
        "autopilot.po_release",
        "po",
        row["po_no"],
        before={"state": row["state"]},
        after={"state": state, "version": row["version"], **fields},
    )
    return dict(updated)


def stop_or_hold(db: Session, row: dict[str, Any], decision: autopilot.Decision) -> dict[str, Any]:
    return _change(
        db,
        row,
        "held" if decision.reason_code == "daily_cap" else "stopped",
        reason_code=decision.reason_code,
        task_id=decision.task_id,
    )


def _gate(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    row: dict[str, Any],
    now: datetime,
    action: str,
    *,
    attempt_key: str | None = None,
) -> autopilot.Decision:
    facts = _facts(db, po, row, now)
    if action == "po.draft":
        for optional in ("contract", "quotes"):
            if not facts[optional]:
                del facts[optional]
    return autopilot.may_do(
        db,
        tenant,
        action,
        row["case_keys"][0] if row["case_keys"] else f"po:{po['no']}",
        subject={"type": "po", "ref": po["no"], "version": po["version"], "location": po["ship_to_location"]},
        facts=facts,
        now=now,
        attempt_key=attempt_key or f"{action}:{po['no']}:{po['version']}:{now.isoformat()}",
    )


def release_due(db: Session, tenant: str, po_no: str, version: int, *, now: datetime) -> Release:
    return _release_due(db, tenant, po_no, version, now)


def _release_due(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    now: datetime,
    *,
    attempt_key: str | None = None,
) -> Release:
    require_tenant(db, tenant)
    lock_cases(db, po_cases(db, po_no))
    row = find(db, po_no, version)
    if row is None:
        raise ReleaseError("No release exists for this version", 404)
    # Terminal versions can be observed on replay.
    states = {"held", "releasing"} | ({"stopped"} if attempt_key else set())
    if row["state"] not in states or now < row["available_at"]:
        return present(db, row, now)
    po = workflow._locked(db, po_no)
    if po["version"] != version or po["status"] == "cancelled":
        return present(db, _change(db, row, "stopped", reason_code="stale_version"), now)
    if row["state"] == "releasing" and po["status"] == "approved":
        dispatch.send_po(db, po_no, autopilot.ACTOR, tenant=tenant, now=now)
        return present(db, find(db, po_no, version) or row, now)
    if po["status"] != "draft":
        return present(db, row, now)
    if split_crosses(db, po, business_date(now)):  # a split purchase in a higher band: the people that band names
        row = _change(db, row, "awaiting_approval", reason_code="split_check")
        db.commit()
        workflow.submit(db, tenant, po_no, autopilot.ACTOR, today=business_date(now))
        return present(db, row, now)
    decision = _gate(db, tenant, po, row, now, "po.issue", attempt_key=attempt_key)
    if not decision.allowed:
        row = stop_or_hold(db, row, decision)
        if decision.reason_code == "over_limit_po":
            row = _change(db, row, "awaiting_approval", reason_code=decision.reason_code)
            db.commit()
            workflow.submit(db, tenant, po_no, autopilot.ACTOR, today=business_date(now))
        else:
            db.commit()
        return present(db, row, now)
    capacity = autopilot_capacity.reserve_po_capacity(db, tenant, po_no, version, po["taxable"], now=now)
    if not capacity.allowed:
        row = stop_or_hold(db, row, capacity)
        db.commit()
        return present(db, row, now)
    band = _band(db, po, business_date(now))
    db.execute(
        text("""
        update po set status = 'approved', approved_at = :at, approval_tier = :tier, rule_code = :code,
            rule_version = :rev, decision_reason = :reason where no = :n
    """),
        {
            "n": po_no,
            "at": now,
            "tier": touchless.tier_of(band),
            "code": band.code,
            "rev": band.version,
            "reason": f"Approved by Autopilot policy v{decision.policy_revision}",
        },
    )
    approved_versions.record(
        db,
        po_no,
        approved_by="service:autopilot",
        rule_code=band.code,
        rule_version=band.version,
        band=approved_versions.band_max(db, band, business_date(now)),
    )
    if (
        row["task_id"] is not None and row["reason_code"] == "daily_cap"
    ):  # the day's limit let it through: nobody is needed
        tasks.complete_task(
            db, int(row["task_id"]), None, now=now, commit=False, actor=autopilot.ACTOR,
            reason="The daily limit allowed the order and Autopilot issued it.",
        )  # fmt: skip
    row = _change(db, row, "releasing", capacity_ref=capacity.log_id)
    dispatch.send_po(db, po_no, autopilot.ACTOR, tenant=tenant, now=now, decision=decision)
    return present(db, find(db, po_no, version) or row, now)


def associate(
    db: Session,
    channel: str,
    ref: str,
    keys: list[str],
    *,
    po_no: str | None = None,
    version: int | None = None,
    log_id: int | None = None,
) -> None:
    if not keys and po_no is None:
        return
    lock_cases(db, keys)
    db.execute(
        text("""
        insert into autopilot_buying_intent (channel, intent_ref, case_keys, po_no, version, log_id)
        values (:c, :r, :keys, :n, :v, :log)
        on conflict (channel, intent_ref) do update set po_no = excluded.po_no, version = excluded.version
        where autopilot_buying_intent.po_no is null and autopilot_buying_intent.claimed_at is null
          and excluded.po_no is not null
    """),
        {"c": channel, "r": ref, "keys": keys, "n": po_no, "v": version, "log": log_id},
    )
    audit.record(db, autopilot.ACTOR, "autopilot.outbound_intent", channel, ref, after={"case_keys": keys, "po": po_no})


def intent(db: Session, channel: str, ref: str) -> dict[str, Any] | None:
    found = rows(db, "select * from autopilot_buying_intent where channel = :c and intent_ref = :r", c=channel, r=ref)
    return found[0] if found else None


def claim(db: Session, tenant: str, entry: dict[str, Any], now: datetime) -> bool:
    """Claim an intent in the caller's transaction before transport can see it."""
    if entry["claimed_at"] is not None:
        return False
    no, version = entry["po_no"], entry["version"]
    if no is not None:
        po = workflow._locked(db, no)
        row = find(db, no, version)
        if po["version"] != version or po["status"] not in {"approved", "sent", "acknowledged"}:
            return False
        if row is None or row["state"] not in {"releasing", "awaiting_approval", "sent"}:
            return False
        policy = policy_in_force(db, business_date(now))
        if policy.po_mode != "local":
            return False
        if row["capacity_ref"] is not None and row["external_at"] is not None:
            if autonomy.switch_is_on(db) or not policy.enabled or policy.trial_mode:
                return False
        if row["capacity_ref"] is not None and row["external_at"] is None:
            decision = _gate(db, tenant, po, row, now, "po.send")
            if not decision.allowed:
                autopilot_capacity.finish_po_capacity(db, no, version, disposition="release", now=now)
                _change(db, row, "stopped", reason_code=decision.reason_code, task_id=decision.task_id)
                return False
            capacity = autopilot_capacity.reserve_po_capacity(db, tenant, no, version, po["taxable"], now=now)
            if not capacity.allowed:
                return False
            autopilot_capacity.finish_po_capacity(db, no, version, disposition="commit", now=now)
        db.execute(
            text("""
            update autopilot_po_release set external_at = coalesce(external_at, :at),
                external_channel = coalesce(external_channel, :channel)
            where po_no = :n and version = :v
        """),
            {"at": now, "channel": entry["channel"], "n": no, "v": version},
        )
    elif entry["log_id"] is not None:
        rfq = db.execute(
            text("""
            select linked_id from email_message where message_id = :ref
        """),
            {"ref": entry["intent_ref"]},
        ).scalar_one()
        policy = policy_in_force(db, business_date(now))
        if (
            not autopilot.live_intent(
                db, tenant, entry["log_id"], subject={"type": "rfq", "ref": rfq, "version": 1}, now=now
            )
            or policy.po_mode != "local"
        ):
            return False
    db.execute(
        text("""
        update autopilot_buying_intent set claimed_at = :at where channel = :c and intent_ref = :ref
    """),
        {"at": now, "c": entry["channel"], "ref": entry["intent_ref"]},
    )
    audit.record(
        db, autopilot.ACTOR, "autopilot.outbound_claim", entry["channel"], entry["intent_ref"], after={"at": now}
    )
    return True


def retry_mail(db: Session, message_id: str) -> None:
    """Release an SMTP claim after a confirmed failure to hand off the message."""
    db.execute(
        text("update autopilot_buying_intent set claimed_at = null where channel = 'mail' and intent_ref = :m"),
        {"m": message_id},
    )
    audit.record(db, autopilot.ACTOR, "autopilot.outbound_retry", "mail", message_id)


def mark_sent(db: Session, entry: dict[str, Any], now: datetime, to: str) -> None:
    if entry["po_no"] is None:
        return
    no, version = entry["po_no"], entry["version"]
    db.execute(
        text("""
        update po set status = 'sent', sent_at = :at, sent_to = :to
        where no = :n and version = :v and status = 'approved'
    """),
        {"n": no, "v": version, "at": now, "to": to},
    )
    versions.mark_sent(db, no, version, to)
    row = find(db, no, version)
    if row:
        _change(db, row, "sent")
        audit.record(db, autopilot.ACTOR, "po.send", "po", no, after={"version": version, "to": to})


def mark_phase_sent(db: Session, tenant: str, entry: dict[str, Any], now: datetime) -> None:
    if entry["log_id"] is None:
        return
    decisions = rows(db, "select * from autopilot_log where id = :id", id=entry["log_id"])
    if not decisions:
        return
    decision = decisions[0]
    subject = autopilot._subject(decision)
    pending = autopilot._pending(db, decision["action"], subject)
    if not pending or pending["phase"] not in {"queued", "committed"}:
        return
    message_ids = pending["evidence"].get("message_ids", [])
    remaining = db.execute(
        text("""
        select 1 from email_message where message_id = any(:ids) and status <> 'sent' limit 1
    """),
        {"ids": message_ids},
    ).first()
    if not remaining:
        autopilot.record_phase(
            db,
            tenant,
            autopilot._decision(decision),
            subject=subject,
            phase="sent",
            now=now,
        )


def undo_refusal(db: Session, po_no: str, actor: Actor, location: str | None) -> str | None:
    """Read the same Undo authority for the dashboard and the locked write."""
    if actor.kind != "user" or not any(
        permissions.can(db, int(actor.id), right, location=location) for right in UNDO_RIGHTS
    ):
        return "A buyer or approver with the appropriate scope is required"
    requester = org_code_of(db, int(actor.id))
    if (
        requester
        and db.execute(
            text("""
        select 1 from po_line_source s join request r on s.request_no = r.no
        where s.po_no = :n and r.requester = :r
    """),
            {"n": po_no, "r": requester},
        ).first()
    ):
        return "The requester cannot undo their purchase"
    return None


def _hand_back_lines(db: Session, po_no: str, reason: str) -> list[tuple[str, int]]:
    """An order a person undid leaves its request lines with nothing in motion: they go back to the buyer, who sources
    them again (the same button as after a supplier's decline). A line on a quotation request keeps its award."""
    from p2p.orders.changes import hand_back

    lines = [
        (str(n), int(ln))
        for n, ln in db.execute(
            text(
                "select l.request_no, l.request_line_no from po_line l join sourcing_decision d "
                "on d.request_no = l.request_no and d.line_no = l.request_line_no "
                "where l.po_no = :n and l.request_no is not null and d.rfq_no is null order by 1, 2"
            ),
            {"n": po_no},
        )
    ]
    hand_back(db, lines, f"{po_no} was undone ({reason}): a buyer sources it again")
    return lines


def undo_release(
    db: Session, tenant: str, po_no: str, version: int, actor: Actor, reason: str, *, now: datetime
) -> dict[str, Any]:
    from p2p.orders.changes import _drop_open_decisions

    require_tenant(db, tenant)
    if not reason.strip():
        raise ReleaseError("Give a reason for undoing the purchase", 422)
    lock_cases(db, po_cases(db, po_no))
    po = workflow._locked(db, po_no)
    if refusal := undo_refusal(db, po_no, actor, po["ship_to_location"]):
        raise ReleaseError(refusal, 403)
    row = find(db, po_no, version)
    if row is None or po["version"] != version:
        raise ReleaseError("This purchase order version is no longer current")
    by = f"{actor.kind}:{actor.id}"
    if row["state"] == "undone" and row["undo_actor"] == by and row["undo_reason"] == reason.strip():
        return {"status": "undone", "po_no": po_no, "version": version, "task_id": row["task_id"]}
    if po["status"] == "cancelled" or not present(db, row, now).can_undo:
        raise ReleaseError("This purchase is outside its undo window or has already left the company")
    for entry in rows(
        db,
        "select * from autopilot_buying_intent where case_keys && cast(:keys as text[])",
        keys=row["case_keys"],
    ):
        if entry["channel"] == "mail":
            outbox.cancel(db, entry["intent_ref"], reason)
        elif entry["channel"] == "erp":
            db.execute(
                text("""
                update erp_posting set status = 'failed', last_error = :reason, next_attempt_at = null
                where id = :id and status = 'pending'
            """),
                {"id": int(entry["intent_ref"]), "reason": reason.strip()},
            )
    if row["capacity_ref"] is not None:
        autopilot_capacity.finish_po_capacity(db, po_no, version, disposition="release", now=now)
    workflow.cancel_order(db, po_no, reason.strip())
    handed_back = _hand_back_lines(db, po_no, reason.strip())
    with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
        _drop_open_decisions(writer, po, int(actor.id), reason.strip())
        if row["task_id"]:
            tasks.cancel_task(writer, int(row["task_id"]), int(actor.id), reason=reason.strip())
        writer.commit()
    assignee = notifications.login_of(db, tenant, po["buyer"]) or int(actor.id)
    undone_by = name_of(db, org_code_of(db, int(actor.id)))
    if handed_back:
        # one task for the buyer: the lines are theirs again, and it carries who undid the order and why
        kind, title = "source_again", f"Source again: {po_no} was undone by {undone_by} ({reason.strip()})"
        payload: dict[str, Any] = {
            "po_no": po_no, "version": version, "reason": reason.strip(), "undone_by": undone_by,
            "lines": [[n, ln] for n, ln in handed_back], "rfq_nos": [], "link": f"#/requisitions/{handed_back[0][0]}",
        }  # fmt: skip
        case_key = f"source-again:{po_no}"
    else:  # nothing to source again (the lines are on a quotation request): the buyer reviews the undo
        kind, title = "autopilot_undo", f"Review undone purchase {po_no}"
        payload = {"po_no": po_no, "version": version, "reason": reason.strip(), "undone_by": undone_by}
        case_key = f"autopilot-undo:{po_no}:{version}"
    with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
        task = tasks.create_task(
            task_db, tenant, kind=kind, title=title[:200], assignee=assignee, sla_hours=workflow._sla_hours(db),
            actor=actor, email=False, payload=payload, now=now, case_key=case_key, step="buying",
        )  # fmt: skip
    db.execute(
        text("""
        update autopilot_po_release set state = 'undone', undo_actor = :by, undo_reason = :reason,
            undo_at = :at, task_id = :task where po_no = :n and version = :v
    """),
        {"by": by, "reason": reason.strip(), "at": now, "task": task, "n": po_no, "v": version},
    )
    audit.record(
        db, actor, "autopilot.po_undo", "po", po_no, after={"version": version, "task_id": task}, reason=reason
    )
    db.commit()
    return {"status": "undone", "po_no": po_no, "version": version, "task_id": task}


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    # Any wake-up drains the due set in the same request/supplier order as replay.
    with Session(routing.engine_for(ctx.tenant)) as db:
        expected = find(db, str(ctx.payload["po_no"]), int(ctx.payload["version"]))
        if expected is None and ctx.created_at and ctx.now - ctx.created_at < outbox.GRACE:
            raise RuntimeError("The timed PO release has not committed yet")
        due = rows(
            db,
            """
            select r.po_no, r.version from autopilot_po_release r join po p on p.no = r.po_no
            where r.state = 'held' and r.available_at <= :now
            order by p.request_no, p.supplier_code, r.po_no, r.version
        """,
            now=ctx.now,
        )
        for candidate in due:
            release = release_due(db, ctx.tenant, candidate["po_no"], candidate["version"], now=ctx.now)
            db.commit()
            if release.state == "held" and release.reason_code == "daily_cap":
                tomorrow = datetime.combine(business_date(ctx.now) + timedelta(days=1), datetime.min.time(), IST)
                schedule(ctx.tenant, release.po_no, release.version, tomorrow)


def _retry_issue(db: Session, tenant: str, subject: dict[str, Any], case: str, attempt: str, now: datetime) -> None:
    _release_due(db, tenant, str(subject["ref"]), int(subject["version"]), now, attempt_key=attempt)


def _retry_draft(db: Session, tenant: str, subject: dict[str, Any], case: str, attempt: str, now: datetime) -> None:
    no, version = str(subject["ref"]), int(subject["version"])
    lock_cases(db, po_cases(db, no))
    po = _head(db, no, version)
    row = find(db, no, version)
    if row and row["state"] == "stopped" and po["status"] == "draft":
        decision = _gate(db, tenant, po, row, now, "po.draft", attempt_key=attempt)
        if decision.allowed and any(agreed_by(db, line) for line in row["basis"].get("comparison", [])):
            # the approver agreed the award (too few quotes): the order goes to its normal approval
            _change(db, row, "awaiting_approval", reason_code="award_agreed")
            db.commit()
            workflow.submit(db, tenant, no, autopilot.ACTOR, today=business_date(now))
        elif decision.allowed:
            _change(db, row, "held")
            schedule(tenant, no, version, max(now, row["available_at"]))
        else:
            stop_or_hold(db, row, decision)


autopilot.register_retry("po.draft", _retry_draft)
autopilot.register_retry("po.issue", _retry_issue)


def decision_view(db: Session, no: str, now: datetime) -> dict[str, Any]:
    po = rows(db, "select * from po where no = :n", n=no)[0]
    row = find(db, no, po["version"])
    basis = row["basis"] if row else _basis(db, po, now)
    band = _band(db, po, business_date(now))
    shown = present(db, row, now) if row else None
    recommendation = basis["recommendation"]
    if isinstance(recommendation["id"], int):
        note = db.execute(
            text("select ai_note from recommendation where id = :id"), {"id": recommendation["id"]}
        ).scalar()
        if note:
            basis = {**basis, "recommendation": {**recommendation, "explanation": note}}
    release = asdict(shown) if shown else None
    if release is not None and shown is not None:
        release["cutoff_reason"] = (
            "external_release" if shown.external_at else "undo_expired" if now >= shown.available_at else None
        )
    return {
        "po_no": no,
        "version": po["version"],
        "taxable": str(po["taxable"]),
        "tier": po["rule_code"] or band.code,
        **basis,
        "release": release,
    }


def override_selection(
    db: Session,
    tenant: str,
    no: str,
    version: int,
    actor: Actor,
    reason: str,
    choices: list[dict[str, Any]],
    *,
    now: datetime,
) -> dict[str, Any]:
    """Replace internal awards, retire their approval rounds and regroup with the normal order writer."""
    from p2p.orders import service as ordering
    from p2p.orders.changes import _drop_open_decisions

    require_tenant(db, tenant)
    lock_cases(db, po_cases(db, no))
    po = _head(db, no, version)
    if actor.kind != "user" or not permissions.can(db, int(actor.id), "po.create", location=po["ship_to_location"]):
        raise ReleaseError("A scoped buyer is required", 403)
    release = find(db, no, version)
    if (
        release is None
        or release["state"] not in {"held", "awaiting_approval", "stopped"}
        or po["status"]
        not in {
            "draft",
            "submitted",
        }
    ):
        raise ReleaseError("The supplier decision is no longer open")
    chosen: dict[str, dict[int, list[tuple[str, Decimal]]]] = {}
    for part in choices:
        chosen.setdefault(part["rfq_no"], {}).setdefault(part["line_no"], []).append(
            (part["supplier_code"], part["qty"])
        )
    if not reason.strip():
        current = {
            (p["rfq_no"], p["line_no"], p["supplier_code"], p["qty"])
            for p in release["basis"]["selected"]
            if "rfq_no" in p
            and (p["rfq_no"], p["line_no"]) in {(rfq, line) for rfq, lines in chosen.items() for line in lines}
        }
        proposed = {
            (rfq, line, s, str(qty))
            for rfq, lines in chosen.items()
            for line, parts in lines.items()
            for s, qty in parts
        }
        if {(rfq, line, supplier, Decimal(qty)) for rfq, line, supplier, qty in current} == {
            (rfq, line, supplier, Decimal(qty)) for rfq, line, supplier, qty in proposed
        }:
            return {
                "status": "unchanged",
                "version": version,
                "po_nos": [no],
                "recommendation_id": release["basis"]["recommendation"]["id"],
            }
        raise ReleaseError("Give a reason for choosing a different supplier", 422)
    today = business_date(now)
    requests = rows(
        db,
        """
        select distinct request_no from po_line_source
        where po_no = :n and request_no is not null and status <> 'cancelled' order by request_no
    """,
        n=no,
    )
    for rfq, lines in sorted(chosen.items()):
        comp = quotes.comparison(db, rfq, today)
        for line_no, parts in lines.items():
            line = next((line for line in comp.lines if line.rfq_line_no == line_no), None)
            if line is None or not any(
                p.get("rfq_no") == rfq and p.get("line_no") == line_no for p in release["basis"]["comparison"]
            ):
                raise ReleaseError("A choice is outside the purchase order comparison", 422)
            if len(parts) == 1 and parts[0][1] != line.qty:
                raise ReleaseError("A single supplier must cover the full line quantity", 422)
            if any(
                not any(
                    o.supplier_code == code and o.compliant and o.counts and o.supplier_status == "active"
                    for o in line.offers
                )
                for code, _ in parts
            ):
                raise ReleaseError("The chosen offer is not eligible", 422)
            other = db.execute(
                text("""
                select 1 from po_line_source s join rfq_line l on l.request_no = s.request_no
                    and l.request_line_no = s.request_line_no
                where l.rfq_no = :rfq and l.line_no = :line and s.po_no <> :po and s.status <> 'cancelled'
            """),
                {"po": no, "rfq": rfq, "line": line_no},
            ).first()
            if other:
                raise ReleaseError("This line is already committed to another purchase order")
    workflow.cancel_order(db, no, reason.strip())
    with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
        _drop_open_decisions(writer, po, int(actor.id), reason.strip())
        writer.commit()
    for rfq, lines in sorted(chosen.items()):
        db.execute(
            text("""
            update award set lapsed_at = :now, lapse_reason = :reason
            where rfq_no = :n and rfq_line_no = any(:lines) and lapsed_at is null
        """),
            {"n": rfq, "lines": list(lines), "reason": reason.strip(), "now": now},
        )
        db.execute(text("update rfq set status = 'sent' where no = :n and status = 'awarded'"), {"n": rfq})
        with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
            result = quotes.award(
                writer,
                rfq,
                {n: p[0][0] for n, p in lines.items() if len(p) == 1},
                actor,
                reason=reason.strip(),
                splits={n: p for n, p in lines.items() if len(p) > 1},
                as_of=today,
                tenant=None,
                regret_notes=False,
            )
            if result.proposal_id:
                db.rollback()  # the order, its decisions and the lapsed awards stay as they were
                raise ReleaseError(
                    "This choice needs the Manager's approval (a price above the walk-away, a quote that fails a "
                    "must-have, or too few quotes). Select the supplier on the RFQ page with a reason instead",
                    422,
                )
            writer.commit()
    _change(db, release, "stopped", reason_code="supplier_choice_changed")
    recommendation = release["basis"]["recommendation"]
    audit.record(
        db,
        actor,
        "autopilot.supplier_choice",
        "po",
        no,
        before=release["basis"],
        after={"choices": choices},
        reason=reason.strip(),
    )
    replacements: list[str] = []
    for source in requests:
        request = source["request_no"]
        with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
            ordered = ordering.order_request(writer, tenant, request, actor, as_of=today, consolidate=False, now=now)
            writer.commit()
        replacements.extend(ordered.pos)
    for new_no in replacements:
        row = find(db, new_no, 1)
        if row:
            basis = {**row["basis"], "recommendation": recommendation, "override_reason": reason.strip()}
            db.execute(
                text("""
                update autopilot_po_release set basis = cast(:basis as jsonb) where po_no = :n and version = 1
            """),
                {"basis": json.dumps(basis, default=str), "n": new_no},
            )
            audit.record(db, actor, "autopilot.supplier_basis", "po", new_no, after=basis, reason=reason.strip())
    db.commit()
    return {"status": "rebuilt", "version": version, "po_nos": replacements, "recommendation_id": recommendation["id"]}
