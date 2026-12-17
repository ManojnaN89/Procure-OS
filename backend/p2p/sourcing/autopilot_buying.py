"""Orchestrate local buying and validate quotes before using the shared writer."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot
from p2p.agents.autopilot_policy import business_date, policy_in_force, require_tenant
from p2p.formulas.calendar import IST
from p2p.formulas.orders import current_gst_rate
from p2p.masters import supplier_status
from p2p.orders import autopilot_release, award_plan, quotes
from p2p.platform import audit, events, permissions, proposals, routing, worker
from p2p.platform.rows import rows
from p2p.platform.sod import Actor
from p2p.sourcing import notes, service

CLOSE_JOB = "autopilot_rfq_close"
AWARD_EVENT = "autopilot.rfq.selected"
TIMERS = ("default_rfq_response_days", "rfq_reminder_after_days", "rfq_max_reminders")


class RfqPolicyEdit(BaseModel):
    default_rfq_response_days: int = Field(ge=0, strict=True)
    rfq_reminder_after_days: int = Field(ge=0, strict=True)
    rfq_max_reminders: int = Field(ge=0, strict=True)
    expected_revision: int = Field(gt=0, strict=True)
    effective_from: date
    reason: str


def rfq_policy(db: Session, on: date, revision: int | None = None) -> dict[str, Any]:
    selected = rows(
        db,
        """
        select revision, effective_from, default_rfq_response_days, rfq_reminder_after_days, rfq_max_reminders
        from autopilot_rfq_policy_version where
            (cast(:rev as integer) is null and effective_from <= :on) or revision = :rev
        order by effective_from desc, revision desc limit 1
    """,
        on=on,
        rev=revision,
    )
    return selected[0]


def publish_rfq_policy(db: Session, tenant: str, actor: Actor, edit: RfqPolicyEdit, *, now: datetime) -> dict[str, Any]:
    from p2p.approvals.workflow import notify_person

    require_tenant(db, tenant)
    if not edit.reason.strip() or edit.effective_from < business_date(now):
        raise autopilot_release.ReleaseError("Give a reason and an effective date from today onwards", 422)
    db.execute(text("select pg_advisory_xact_lock(hashtextextended('autopilot-rfq-policy', 0))"))
    latest = db.execute(text("select max(revision) from autopilot_rfq_policy_version")).scalar_one()
    if latest != edit.expected_revision:
        raise autopilot_release.ReleaseError("The RFQ policy has changed")
    db.execute(
        text("""
        insert into autopilot_rfq_policy_version (
            revision, effective_from, created_at, created_by, reason,
            default_rfq_response_days, rfq_reminder_after_days, rfq_max_reminders
        ) values (:next, :effective_from, :now, :actor, :reason,
                  :default_rfq_response_days, :rfq_reminder_after_days, :rfq_max_reminders)
    """),
        {**edit.model_dump(), "next": latest + 1, "now": now, "actor": f"{actor.kind}:{actor.id}"},
    )
    result = rfq_policy(db, business_date(now), latest + 1)
    audit.record(
        db,
        actor,
        "autopilot.rfq_policy",
        "autopilot_rfq_policy",
        latest + 1,
        after=result,
        reason=edit.reason.strip(),
        rule_version=f"rfq-policy:v{latest + 1}",
    )
    directors = rows(
        db,
        """
        select u.code from org_user u join approver_role r on r.source = 'designation' and r.value = u.designation where r.role = 'director' and u.active
    """,
    )
    for director in directors:
        with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
            notify_person(
                writer,
                tenant,
                director["code"],
                "settings",
                "RFQ policy changed",
                f"RFQ policy revision {latest + 1} takes effect on {edit.effective_from}. {edit.reason.strip()}",
            )
    db.commit()
    return result


@dataclass
class BuyingProgress:
    request_no: str
    latest_action: str
    status: str
    case_keys: list[str]
    rfq_nos: list[str] = field(default_factory=list)
    po_nos: list[str] = field(default_factory=list)
    log_ids: list[int] = field(default_factory=list)
    stop: dict[str, Any] | None = None


def _record(progress: BuyingProgress, action: str, decision: autopilot.Decision) -> None:
    progress.latest_action = action
    progress.status = decision.outcome
    progress.log_ids.append(decision.log_id)
    if not decision.allowed:
        progress.stop = {
            "reason_code": decision.reason_code,
            "assignee_id": decision.assignee_id,
            "next_action": decision.next_action,
        }


def cutoff_of(rfq: Mapping[str, Any]) -> datetime:
    """The close job is eligible at midnight immediately following the due business date."""
    return rfq.get("autopilot_cutoff") or datetime.combine(rfq["due_date"] + timedelta(days=1), time.min, IST)


def schedule_close(tenant: str, rfq: Mapping[str, Any]) -> None:
    cutoff = cutoff_of(rfq)
    worker.enqueue(tenant, CLOSE_JOB, {"rfq_no": rfq["no"]}, run_at=cutoff, key=f"{rfq['no']}:{cutoff.isoformat()}")


def autopilot_sources(db: Session, on: date) -> bool:
    """Autopilot does the sourcing: it is on, not in trial, and the company's orders are made here."""
    policy = policy_in_force(db, on)
    return policy.enabled and not policy.trial_mode and policy.po_mode == "local"


def advance_buying(db: Session, tenant: str, request_no: str, *, now: datetime, attempt_key: str) -> BuyingProgress:
    from p2p.orders import service as ordering

    require_tenant(db, tenant)
    today = business_date(now)
    cases = autopilot_release.request_cases(db, [request_no])
    progress = BuyingProgress(request_no, "source.route", "waiting", cases)
    autopilot_release.lock_cases(db, cases)
    found = rows(db, "select * from request where no = :n", n=request_no)
    if not found or found[0]["status"] not in {"approved", "closed"}:
        return progress
    req = found[0]
    policy = policy_in_force(db, today)
    if policy.po_mode != "local":
        progress.status = "external" if policy.po_mode == "erp" else "disabled"
        if policy.po_mode == "erp":
            progress.po_nos = [
                row["no"] for row in rows(db, "select no from po where request_no = :n order by no", n=request_no)
            ]
        return progress
    if not policy.enabled or policy.trial_mode:
        if req["status"] == "approved":
            progress.rfq_nos = service.source_request(db, tenant, request_no, as_of=today).rfqs
        progress.status = "trial" if policy.trial_mode else "disabled"
        return progress
    if req["status"] == "approved":
        sourced = service.source_request(
            db,
            tenant,
            request_no,
            autopilot.ACTOR,
            as_of=today,
            dispatch=False,
            queue_orders=False,
            autopilot_attempt=(now, attempt_key, cases[0]),
        )
        if sourced.autopilot_decision is not None:
            _record(progress, "source.route", sourced.autopilot_decision)
            if not sourced.autopilot_decision.allowed:
                return progress
    rfqs = rows(
        db,
        """
        select * from rfq where no in (select rfq_no from rfq_line where request_no = :n)
        order by no
    """,
        n=request_no,
    )
    for rfq in rfqs:
        progress.rfq_nos.append(rfq["no"])
        if rfq["status"] == "draft":
            _record(progress, "rfq.send", _send(db, tenant, rfq, now, attempt_key))
        elif rfq["status"] == "sent":
            if now >= cutoff_of(rfq):
                if decision := close_rfq(db, tenant, rfq["no"], now=now):
                    _record(progress, "rfq.award", decision)
            else:
                schedule_close(tenant, rfq)
    if req["status"] == "approved":
        ordering.order_request(db, tenant, request_no, autopilot.ACTOR, as_of=today, consolidate=False, now=now)
    progress.po_nos = [
        r["po_no"]
        for r in rows(
            db,
            """
        select distinct po_no from po_line_source where request_no = :n and status <> 'cancelled' order by po_no
    """,
            n=request_no,
        )
    ]
    if progress.po_nos and progress.stop is None:
        releases = rows(
            db,
            """
            select r.state, r.reason_code, r.task_id from autopilot_po_release r
            join po p on p.no = r.po_no and p.version = r.version
            where p.no = any(:pos) order by p.no
        """,
            pos=progress.po_nos,
        )
        states = {row["state"] for row in releases}
        progress.latest_action = (
            "po.send" if states == {"sent"} else "po.issue" if "releasing" in states else "po.draft"
        )
        progress.status = releases[0]["state"] if len(states) == 1 else "prepared"
        progress.log_ids = [
            row["id"]
            for row in rows(
                db,
                """
            select id from autopilot_log where case_key = any(:cases)
            and action in ('source.route', 'rfq.send', 'rfq.award', 'po.draft', 'po.issue', 'po.send')
            order by id
        """,
                cases=cases,
            )
        ]
    return progress


def _send(db: Session, tenant: str, rfq: dict[str, Any], now: datetime, attempt_key: str) -> autopilot.Decision:
    no, today = rfq["no"], business_date(now)
    cases = autopilot_release.rfq_cases(db, no)
    autopilot_release.lock_cases(db, cases)
    invitees = rows(
        db,
        """
        select rs.supplier_code, s.status from rfq_supplier rs join supplier s on s.code = rs.supplier_code
        where rs.rfq_no = :n order by rs.supplier_code
    """,
        n=no,
    )
    suppliers = [r["supplier_code"] for r in invitees]
    refused = service._not_eligible(db, rfq, service.rfq_lines(db, no), suppliers, today)
    subject = {"type": "rfq", "ref": no, "version": 1, "location": rfq["delivery_location"]}
    decision = autopilot.may_do(
        db,
        tenant,
        "rfq.send",
        cases[0],
        subject=subject,
        facts={
            "supplier": [
                {
                    "code": row["supplier_code"],
                    "active": row["status"] == "active",
                    "eligible": row["supplier_code"] not in refused,
                    "documents_valid": row["supplier_code"] not in refused,
                    "new": row["status"] in supplier_status.NEW,
                    "why": refused.get(row["supplier_code"])
                    or (f"new supplier ({row['status']})" if row["status"] != "active" else None),
                }
                for row in invitees
            ],
            # how many suppliers the buying rule needs, as the RFQ was made (D37)
            "invitees_required": int(rfq["min_quotes"] or quotes._min_quotes(db, rfq["category_code"])),  # noqa: SLF001
            "invitees_rule": rfq["min_quotes_rule"],
        },
        now=now,
        attempt_key=attempt_key if attempt_key.startswith("retry:") else f"{attempt_key}:{no}",
    )
    if decision.allowed:
        service.send_rfq(db, no, autopilot.ACTOR, now=now, autopilot_decision=decision)
        current = rows(db, "select * from rfq where no = :n", n=no)[0]
        if current["status"] == "sent":
            schedule_close(tenant, current)
            if _waiting_proposal(db, rfq):  # an earlier stop offered it to the buyer: nothing is left to confirm
                proposals.withdraw(db, int(rfq["proposal_id"]), None, f"{no} was sent by Autopilot", stale=True)
    else:
        _offer_to_buyer(db, rfq, suppliers)
        db.commit()
    return decision


def _offer_to_buyer(db: Session, rfq: dict[str, Any], suppliers: list[str]) -> None:
    """Autopilot stopped: the buyer sends the RFQ by the manual way (the same proposal, so the same permission,
    audit and reason). One is made once; a proposal still waiting or an RFQ with nobody invited needs none."""
    if suppliers and not _waiting_proposal(db, rfq):
        service.confirm_send(db, rfq["no"], autopilot.ACTOR)


def _waiting_proposal(db: Session, rfq: dict[str, Any]) -> bool:
    return bool(
        rfq["proposal_id"]
        and db.execute(
            text("select status = 'pending' from proposal where id = :p"), {"p": rfq["proposal_id"]}
        ).scalar()
    )


def _recommended(line: quotes.LineComparison, walk: Mapping[int, Decimal] | None = None) -> list[tuple[str, Decimal]]:
    if allocation := line.supplier_allocation:
        parts = [(part["supplier_code"], part["qty"]) for part in allocation["parts"]]
        if allocation["status"] != "ready" or (walk and award_plan.above_walk_away(line, parts, walk)):
            return []  # above the walk-away: a buyer's reason and the Manager's approval, never the system's
        return parts
    if line.split_saves or line.capped:
        return []  # a line that sharing would save on, or that the supplier limit changed, waits for the buyer
    if line.recommended and walk and award_plan.above_walk_away(line, [(line.recommended, line.qty)], walk):
        return []  # above the walk-away: a buyer's reason and the Manager's approval, never the system's
    return [(line.recommended, line.qty)] if line.recommended else []


def close_rfq(db: Session, tenant: str, no: str, *, now: datetime) -> autopilot.Decision | None:
    cases = autopilot_release.rfq_cases(db, no)
    autopilot_release.lock_cases(db, cases)
    found = rows(db, "select * from rfq where no = :n for update", n=no)
    if not found or not cases:
        return None
    rfq = found[0]
    if rfq["status"] != "sent" or rfq["autopilot_closed_at"] is not None or rfq["autopilot_policy_revision"] is None:
        return None
    from p2p.sourcing import negotiations  # noqa: PLC0415

    if negotiations.started(db, no):
        return None  # the buyer now selects from the latest offers, including any revisions after the cutoff
    if now < cutoff_of(rfq):
        schedule_close(tenant, rfq)
        return None
    today = business_date(now)
    cutoff = cutoff_of(rfq)
    comp = quotes.planned_comparison(db, no, today, cutoff=cutoff)
    recommendation_id = notes.write_ranking(db, no, comp, today)
    selected = {line.rfq_line_no: _recommended(line, comp.walk_aways) for line in comp.lines if not line.awarded}
    stopped_shares = [
        part["supplier_code"]
        for line in comp.lines
        if (allocation := line.supplier_allocation) and allocation["status"] == "stop" and not line.awarded
        for part in allocation["parts"]
    ]
    chosen = [
        (line, offer)
        for line in comp.lines
        for offer in line.offers
        if offer.supplier_code in {code for code, _ in selected.get(line.rfq_line_no, [])}
    ]
    estimates = {
        line["line_no"]: line["estimate"]
        for line in rows(
            db,
            """
            select l.line_no, coalesce(r.est_price, i.standard_price) as estimate
            from rfq_line l
            left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
            left join item i on i.code = l.item_code where l.rfq_no = :n
        """,
            n=no,
        )
    }
    decision = autopilot.may_do(
        db,
        tenant,
        "rfq.award",
        cases[0],
        subject={"type": "rfq", "ref": no, "version": 1, "location": rfq["delivery_location"]},
        facts={
            "recommendation_id": recommendation_id,
            "quotes": [
                {
                    "line_no": line.rfq_line_no,
                    "qualifying_count": line.qualifying,
                    "required_count": comp.min_quotes,
                    "rule_version": comp.min_quotes_rule or comp.rule,
                }
                for line in comp.lines
            ],
            "supplier": [
                {
                    "code": offer.supplier_code,
                    "active": offer.supplier_status == "active",
                    "eligible": offer.compliant and offer.counts,
                    "documents_valid": offer.compliant,
                }
                for _, offer in chosen
            ]
            + [
                {"code": code, "active": True, "eligible": False, "documents_valid": True}
                for code in sorted(set(stopped_shares))
            ],
            "price": [
                {
                    "line_no": line.rfq_line_no,
                    "baseline_unit_price": offer.last_price or estimates.get(line.rfq_line_no),
                    "proposed_unit_price": offer.net_price,
                    "baseline_source": "last_paid" if offer.last_price else "request_estimate",
                }
                for line, offer in chosen
            ],
            "rules": [{"ref": "supplier_selection", "version": comp.rule, "resolved": bool(comp.rule)}],
        },
        now=now,
        attempt_key=f"close:{no}:{cutoff_of(rfq).isoformat()}",
    )
    db.execute(
        text("""
        update rfq set autopilot_closed_at = :now, autopilot_recommendation_id = :rec where no = :n
    """),
        {"now": now, "n": no, "rec": recommendation_id},
    )
    audit.record(db, autopilot.ACTOR, "autopilot.rfq_close", "rfq", no, after={"log_id": decision.log_id})
    if decision.allowed and selected and all(selected.values()) and not comp.supplier_limit_note:
        events.emit(
            db,
            AWARD_EVENT,
            f"{no}:{cutoff_of(rfq).isoformat()}",
            source="autopilot",
            payload={"requests": quotes._source_requests(db, no, list(selected))},
            occurred_at=now,
        )
        quotes.award(
            db,
            no,
            {n: parts[0][0] for n, parts in selected.items() if len(parts) == 1},
            autopilot.ACTOR,
            splits={n: parts for n, parts in selected.items() if len(parts) > 1},
            as_of=today,
            tenant=None,
            regret_notes=False,
            internal_recommendation=True,
            cutoff=cutoff,
        )
    notes.flush(db)
    return decision


@events.route(AWARD_EVENT)
def _order_award(db: Session, tenant: str, event: events.EventRow) -> None:
    from p2p.orders import service as ordering

    for request in sorted(event.payload["requests"]):
        ordering.order_request(
            db,
            tenant,
            request,
            autopilot.ACTOR,
            as_of=business_date(event.occurred_at),
            now=event.occurred_at,
            consolidate=False,
        )


@worker.register(CLOSE_JOB)
def _close_job(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        close_rfq(db, ctx.tenant, str(ctx.payload["rfq_no"]), now=ctx.now)
        db.commit()


def _retry_route(db: Session, tenant: str, subject: dict[str, Any], case: str, attempt: str, now: datetime) -> None:
    request = str(subject["ref"])
    current = db.execute(text("select version from request where no = :n"), {"n": request}).scalar()
    if str(current) == str(subject.get("version")):
        advance_buying(db, tenant, request, now=now, attempt_key=attempt)


def _retry_rfq_send(db: Session, tenant: str, subject: dict[str, Any], case: str, attempt: str, now: datetime) -> None:
    found = rows(db, "select * from rfq where no = :n and status = 'draft'", n=subject["ref"])
    if found:
        _send(db, tenant, found[0], now, attempt)


autopilot.register_retry("source.route", _retry_route)
autopilot.register_retry("rfq.send", _retry_rfq_send)


class QuoteLine(BaseModel):
    line_no: int = Field(gt=0)
    qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(gt=0)
    lead_days: int | None = Field(ge=0)
    freight: Decimal = Field(default=Decimal(0), ge=0)
    valid_until: date | None = None
    uom: str | None = None
    gst_rate: Decimal | None = Field(default=None, ge=0, le=100)
    discount_pct: Decimal = Field(default=Decimal(0), ge=0, le=100)


@dataclass(frozen=True)
class QuoteResult:
    quote_no: str | None
    draft_id: int | None
    status: str
    reasons: list[str]


def _input(
    db: Session, no: str, supplier: str, source: str, ref: str, values: list[QuoteLine], today: date
) -> quotes.QuoteInput:
    expected = {
        r["line_no"]: r
        for r in rows(
            db,
            """
        select l.line_no, l.uom, i.gst_rate_before, i.gst_rate_after, i.gst_rate_change_date
        from rfq_line l left join item i on i.code = l.item_code where l.rfq_no = :n
    """,
            n=no,
        )
    }
    lines: list[quotes.QuoteLineInput] = []
    for line in values:
        want = expected.get(line.line_no)
        if want is None or (line.uom is not None and line.uom != want["uom"]):
            raise quotes.QuoteError(f"Line {line.line_no} must use the RFQ unit of measure")
        expected_rate = current_gst_rate(
            want["gst_rate_before"],
            want["gst_rate_after"],
            want["gst_rate_change_date"],
            today,
        )
        rate = line.gst_rate if line.gst_rate is not None else expected_rate
        if rate is None:
            raise quotes.QuoteError(f"Line {line.line_no} needs a GST rate")
        lines.append(
            quotes.QuoteLineInput(
                line.line_no,
                line.unit_price,
                rate,
                discount_pct=line.discount_pct,
                delivery_days=line.lead_days,
                qty=line.qty,
            )
        )
    return quotes.QuoteInput(
        supplier,
        lines,
        valid_until=min((line.valid_until for line in values if line.valid_until is not None), default=None),
        freight=sum((line.freight for line in values), Decimal(0)),
        document_ref=f"{source}:{ref}",
    )


def accept_quote(
    db: Session,
    tenant: str,
    rfq_no: str,
    supplier_code: str,
    *,
    actor: Actor,
    source: Literal["mail", "portal", "replay", "staff"],
    source_ref: str,
    lines: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, Any],
    now: datetime,
    portal_remarks: str | None = None,
) -> QuoteResult:
    require_tenant(db, tenant)
    if not source_ref.strip():
        raise autopilot_release.ReleaseError("A quote needs a source reference", 422)
    cases = autopilot_release.rfq_cases(db, rfq_no)
    autopilot_release.lock_cases(db, cases)
    found = rows(db, "select * from rfq where no = :n for update", n=rfq_no)
    if not found:
        raise autopilot_release.ReleaseError("Quotation request not found", 404)
    rfq = found[0]
    if source == "staff":
        if actor.kind != "user" or not permissions.can(
            db, int(actor.id), "rfq.create", location=rfq["delivery_location"]
        ):
            raise autopilot_release.ReleaseError("A scoped buyer is required", 403)
    elif source == "portal":
        if actor.kind != "supplier" or str(actor.id) != supplier_code or evidence.get("confirmed") is not True:
            raise autopilot_release.ReleaseError("A confirmed submission from the invited supplier is required", 403)
    elif source not in {"mail", "replay"} or actor.kind != "service":
        raise autopilot_release.ReleaseError("This actor cannot submit a quote through this source", 403)
    params = {"n": rfq_no, "s": supplier_code, "source": source, "ref": source_ref}
    old = db.execute(
        text("""
        select result from autopilot_quote_ingress
        where rfq_no = :n and supplier_code = :s and source = :source and source_ref = :ref
    """),
        params,
    ).scalar()
    if old is not None:
        return QuoteResult(**old)
    invited = db.execute(
        text("""
        select invited_at from rfq_supplier where rfq_no = :n and supplier_code = :s
    """),
        params,
    ).first()
    if invited is None or (source != "staff" and invited[0] is None):
        raise autopilot_release.ReleaseError("Supplier invitation not found", 404)
    draft = evidence.get("draft_id")
    result: QuoteResult
    if now >= cutoff_of(rfq) or rfq["autopilot_closed_at"] is not None:
        result = QuoteResult(None, draft, "needs_review", ["late_quote"])
    elif source == "mail" and not all(evidence.get(k) is True for k in ("authenticated", "registered", "grounded")):
        result = QuoteResult(None, draft, "needs_review", ["unverified_quote"])
    else:
        try:
            values = [QuoteLine.model_validate(line) for line in lines]
            data = _input(db, rfq_no, supplier_code, source, source_ref, values, business_date(now))
            if source != "portal" and any(line.lead_days is None for line in values):
                raise quotes.QuoteError("A quote needs delivery lead times")
            if source == "mail" and (not values or any(line.gst_rate is None for line in values)):
                raise quotes.QuoteError("The mail needs complete prices, quantities, tax and delivery")
            with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
                if source == "portal":
                    data.channel = "portal"
                    data.remarks = portal_remarks
                    data.contact_id = evidence.get("contact_id")
                    data.sender_address = evidence.get("email")
                    data.received_on = business_date(now)
                    quote = quotes.enter_portal_quote(writer, rfq_no, data, actor, now=now)
                    writer.commit()
                else:
                    quote = quotes.enter_quote(writer, rfq_no, data, actor, now=now, after_quote=False)
            result = QuoteResult(quote, draft, "accepted", [])
        except (ValidationError, quotes.QuoteError) as exc:
            result = QuoteResult(None, draft, "needs_review", [str(exc)])
    db.execute(
        text("""
        insert into autopilot_quote_ingress (rfq_no, supplier_code, source, source_ref, result)
        values (:n, :s, :source, :ref, cast(:result as jsonb))
    """),
        {**params, "result": json.dumps(asdict(result))},
    )
    audit_actor = Actor("service", actor.identity.removeprefix("service:")) if source == "portal" else actor
    audit.record(db, audit_actor, "autopilot.quote_ingress", "rfq", rfq_no, after=asdict(result))
    db.commit()
    return result


def comparison_basis(db: Session, po: dict[str, Any], today: date) -> dict[str, Any]:
    no, version = po["no"], po["version"]
    sources = rows(
        db,
        """
        select distinct s.request_no, s.request_line_no, d.route, d.rfq_no
        from po_line_source s left join sourcing_decision d
          on d.request_no = s.request_no and d.line_no = s.request_line_no
        where s.po_no = :n and s.status <> 'cancelled' order by s.request_no, s.request_line_no
    """,
        n=no,
    )
    comparison: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []
    chosen_lines: list[dict[str, Any]] = []
    rules: list[str] = []
    explanation: list[str] = []
    recommendation_ids: list[int] = []
    reason = None
    for rfq in sorted({s["rfq_no"] for s in sources if s["rfq_no"]}):
        comp = quotes.planned_comparison(db, rfq, today)
        rec = db.execute(text("select autopilot_recommendation_id from rfq where no = :n"), {"n": rfq}).scalar()
        if rec is not None:
            recommendation_ids.append(rec)
        rules.append(comp.rule)
        rfq_lines = rows(db, "select line_no, request_no, request_line_no from rfq_line where rfq_no = :n", n=rfq)
        requested = {(s["request_no"], s["request_line_no"]) for s in sources if s["rfq_no"] == rfq}
        relevant = {r["line_no"] for r in rfq_lines if (r["request_no"], r["request_line_no"]) in requested}
        for line in comp.lines:
            if line.rfq_line_no not in relevant:
                continue
            explanation.append(line.why)
            picked = dict(line.awarded_parts)
            if line.award_overridden:
                reason = line.award_reason or reason
            chosen_lines.extend(
                {"rfq_no": rfq, "line_no": line.rfq_line_no, "supplier_code": code, "qty": str(qty)}
                for code, qty in _recommended(line, comp.walk_aways)
            )
            selected.extend(
                {"rfq_no": rfq, "line_no": line.rfq_line_no, "supplier_code": code, "qty": str(qty)}
                for code, qty in line.awarded_parts
            )
            comparison.append(
                {
                    "rfq_no": rfq,
                    "line_no": line.rfq_line_no,
                    "minimum": comp.min_quotes,
                    "qualifying_count": line.qualifying,
                    "rule_version": comp.min_quotes_rule or comp.rule,
                    "offers": [
                        {
                            "supplier": o.supplier_code,
                            "quantity": str(o.qty_offered or line.qty),
                            "unit_price": str(o.unit_price),
                            "total_cost": str(o.cost),
                            "delivery": o.delivery_days,
                            "validity": db.execute(
                                text("select valid_until from quote where no = :n"), {"n": o.quote_no}
                            ).scalar(),
                            "selected_quantity": str(picked.get(o.supplier_code, Decimal(0))),
                            "rank": o.rank,
                            "eligibility_reasons": o.flags,
                            "eligible": o.compliant and o.counts,
                        }
                        for o in line.offers
                    ],
                }
            )
    if not sources or not selected:
        selected = [{"supplier_code": po["supplier_code"]}]
    return {
        "route": sorted({s["route"] for s in sources if s["route"]}),
        "comparison": comparison,
        "selected": selected,
        "override_reason": reason,
        "recommendation": {
            "id": recommendation_ids[0] if len(recommendation_ids) == 1 else f"{no}:{version}",
            "source_ids": recommendation_ids,
            "chosen_lines": chosen_lines,
            "rule_version": rules,
            "explanation": " ".join(explanation),
        },
    }
