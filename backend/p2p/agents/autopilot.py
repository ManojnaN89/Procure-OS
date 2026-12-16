"""The live Autopilot gate. Call it under the subject lock and commit with the business action."""

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import Decimal, DecimalException
from typing import Any, Literal
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_jobs, autonomy, autopilot_owners, capabilities
from p2p.agents.autopilot_policy import (
    Policy,
    Stage,
    business_date,
    lock_switch,
    mode_for,
    money,
    policy_in_force,
    require_tenant,
    stage_mode,
)
from p2p.erp import freshness
from p2p.formulas.calendar import business_now
from p2p.formulas.contracts import ceiling_breach
from p2p.formulas.money import format_qty, to_decimal
from p2p.formulas.words import count
from p2p.platform import audit, events, outbox, permissions, reference, settings, sod, tasks, tenants, workflows
from p2p.platform.rows import rows

Outcome = Literal["allow", "stop", "trial", "external", "disabled"]
Status = Literal["pass", "fail", "skip"]
Facts = Mapping[str, Any]
ACTOR = sod.Actor("service", "autopilot")
STAGES: dict[str, Stage] = {
    "mrp.run": "mrp",
    "stock_check.confirm": "request",
    "request.create": "request",
    "request.approve": "request",
    "source.route": "po",
    "rfq.send": "po",
    "quote.read": "po",
    "rfq.award": "po",
    "po.draft": "po",
    "po.issue": "po",
    "po.send": "po",
    "supplier.change": "po",
    "supplier.remind": "po",
    "delivery.remind": "po",
    "receipt.reconcile": "receipt",
}
RELEASE = {"po.issue", "po.send"}
PRICED = RELEASE | {"rfq.award"}
AUTHENTICATED = {"quote.read", "supplier.change", "supplier.remind", "delivery.remind", "receipt.reconcile"}
REQUIRES_RULES = PRICED | {"mrp.run", "stock_check.confirm", "request.approve", "source.route"}
BUYING_ROUTES = {
    "contract",
    "quotation",
    "quote",
    "rfq",
    "direct",
    "reorder",
    "safe_reorder",
    "single_source",
    "emergency",
    "price_list",
}
SOURCES = {"erp_pr", "manual", "plain_word", "plain_words", "mrp", "local_mrp", "erp_mrp", "replenishment", "planning"}
DUPLICATE_SOURCES = {"erp_pr", "manual", "plain_word", "plain_words"}
CHECK_OWNERS = {
    "stale_data": "mrp.run",
    "no_budget": "budget.manage",
    "unclear_rule": "admin.rules",
    **dict.fromkeys(autopilot_owners.BUYER_STOPS, "po.create"),
    "over_limit_request": "request.approve",
    "over_limit_po": "po.approve",
    "stock_on_hold": "material.manage",
}
ACTION_OWNERS = {
    "mrp.run": "mrp.run",
    "stock_check.confirm": "material.manage",
    "request.create": "request.create",
    "request.approve": "request.approve",
    "rfq.send": "rfq.send",
    "receipt.reconcile": "grn.create",
}
# Only these fields are written to evidence. Domain references stand in for protected source records.
EVIDENCE_FIELDS = {
    "freshness": ("entity", "required", "stale", "last_synced_at", "threshold_hours", "rule_version"),
    "duplicates": ("ref", "version", "decision", "decision_candidate_version", "decision_ref"),
    "budget": ("ref", "available", "taxable", "locked", "rule_version"),
    "supplier": ("code", "active", "eligible", "documents_valid", "why"),
    "stock": ("item", "location", "need", "free", "quality_hold", "reserved", "safety", "short"),
    "contract": ("ref", "remaining_qty", "remaining_value", "draw_qty", "draw_value", "rule_version"),
    "price": ("line_no", "baseline_unit_price", "proposed_unit_price", "baseline_source", "rule_version"),
    "quotes": ("line_no", "qualifying_count", "required_count", "rule_version", "agreed_by"),
    "rules": ("resolved", "version", "ref"),
}


@dataclass(frozen=True)
class Check:
    code: str
    status: Status
    detail: str
    evidence: dict[str, Any]


@dataclass(frozen=True)
class Decision:
    allowed: bool
    outcome: Outcome
    reason_code: str
    reason: str
    checks: list[Check]
    policy_revision: int
    log_id: int
    task_id: int | None
    assignee_id: int | None
    next_action: dict[str, str] | None


def _entries(value: Any) -> list[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("expected a list of facts")
    return list(value)


def _field(value: Any, *fields: str) -> Any:
    if isinstance(value, Mapping):
        return {
            key: value[key]
            for key in fields
            if key in value
            and (value[key] is None or isinstance(value[key], (str, int, bool, Decimal, datetime, date)))
        }
    if isinstance(value, (list, tuple)):
        return [_field(row, *fields) for row in value]
    return value if value is None or isinstance(value, (str, int, bool, Decimal, datetime, date)) else None


def _boolean(row: Any, key: str) -> bool:
    if not isinstance(row[key], bool):
        raise ValueError("expected a boolean fact")
    return bool(row[key])


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative count")
    return value


def _decimal(value: Any) -> Decimal:
    number = to_decimal(value)
    if not number.is_finite() or number < 0:
        raise ValueError("expected a nonnegative decimal")
    return number


def _many(value: Any, predicate: Callable[[Any], bool]) -> bool:
    values = _entries(value) if isinstance(value, (list, tuple)) else [value]
    return bool(values) and all(predicate(row) for row in values)


def _check(
    code: str,
    label: str,
    facts: Facts,
    key: str,
    required: bool,
    test: Callable[[Any], bool],
    **extra: Any,
) -> Check:
    if not required and key not in facts:
        return Check(code, "skip", f"{label} does not apply at this checkpoint", {})
    evidence = {key: _field(facts.get(key), *EVIDENCE_FIELDS.get(key, ())), **extra}
    try:
        passed = test(facts[key])
    except (KeyError, TypeError, ValueError, DecimalException, AttributeError):
        return Check(code, "fail", f"{label} needs complete evidence", evidence)
    return Check(code, "pass" if passed else "fail", f"{label}: {'passed' if passed else 'needs review'}", evidence)


def _fresh(value: Any, expected: set[str], required: bool) -> bool:
    applicable = {row["entity"]: row for row in _entries(value) if _boolean(row, "required")}
    return (
        (not required or bool(applicable))
        and expected <= applicable.keys()
        and all(
            isinstance(row["last_synced_at"], (datetime, str))
            and bool(row["last_synced_at"])
            and _decimal(row["threshold_hours"]) >= 0
            and not _boolean(row, "stale")
            for row in applicable.values()
        )
    )


STALE_ERP_REASON = "ERP data not fresh"
STALE_ERP_NEXT = "Load or sync the ERP data, then it goes on."


def freshness_facts(db: Session, entities: list[str], *, now: datetime) -> list[dict[str, Any]]:
    """Adapter for callers reading the current ERP states, including required exports that never arrived."""
    return [
        {
            "entity": state.entity,
            "required": True,
            "stale": state.stale or state.last_synced_at is None,
            "last_synced_at": state.last_synced_at,
            "threshold_hours": state.threshold_hours,
            "rule_version": state.revision,
        }
        for state in freshness.states(db, entities, now)
    ]


def _duplicates_clear(value: Any) -> bool:
    return all(
        isinstance(row, Mapping)
        and bool(row["ref"])
        and row["version"] is not None
        and row["version"] == row.get("decision_candidate_version")
        and row.get("decision") == "allow"
        for row in _entries(value)
    )


def _contract_fits(row: Any) -> bool:
    remaining_qty = row["remaining_qty"]
    remaining_value = row["remaining_value"]
    qty, value = _decimal(row["draw_qty"]), money(row["draw_value"])
    return (
        bool(row["ref"])
        and (remaining_qty is None or qty <= _decimal(remaining_qty))
        and not ceiling_breach(None if remaining_value is None else money(remaining_value), Decimal(0), value)
    )


def _price_fits(row: Any, pct: Decimal) -> bool:
    base, proposed = _decimal(row["baseline_unit_price"]), _decimal(row["proposed_unit_price"])
    # Compare the exact unit prices. A display percentage rounded for a touchless note loses precision at the limit.
    return (
        bool(row["line_no"] is not None and row["baseline_source"])
        and base > 0
        and proposed * 100 <= base * (100 + pct)
    )


def _supplier_ok(row: Any) -> bool:
    return (
        isinstance(row, Mapping)
        and bool(row.get("code"))
        and all(row.get(key) is True for key in ("active", "eligible", "documents_valid"))
    )


def _supplier_result(action: str, value: Any) -> bool:
    # every invitee too for an RFQ (owner decision 3 Dec): a new or flagged supplier goes to the Buyer first
    results = [_supplier_ok(row) for row in _entries(value)]
    return bool(results) and all(results)


def _supplier_words(value: Any) -> str:
    """Which suppliers need the Buyer, and why, in words."""
    problems = [
        f"{row.get('code')}: {row.get('why') or ('not active' if row.get('active') is False else 'not eligible')}"
        for row in (value if isinstance(value, list) else [])
        if isinstance(row, Mapping) and not _supplier_ok(row)
    ]
    return "; ".join(problems) or "no supplier is invited"


def _supplier_reason(value: Any) -> str:
    if not isinstance(value, list) or not value:
        return "no_supplier"
    if any(isinstance(row, Mapping) and row.get("new") is True for row in value):
        return "supplier_new"
    if any(isinstance(row, Mapping) and row.get("active") is False for row in value):
        return "supplier_inactive"
    if any(isinstance(row, Mapping) and row.get("documents_valid") is False for row in value):
        return "supplier_documents"
    return "no_supplier"


def _quote_fits(row: Any) -> bool:
    """Enough qualifying quotes, or an approver agreed the award with fewer (`agreed_by` is the proposal that did)."""
    return (
        row["line_no"] is not None
        and row["rule_version"] is not None
        and (_count(row["qualifying_count"]) >= _count(row["required_count"]) or row.get("agreed_by") is not None)
    )


def _enough_suppliers(facts: Facts) -> Check:
    """An RFQ goes by itself only to as many suppliers as the buying rule needs (owner decision 3 Dec)."""
    invited, needed = len(_entries(facts.get("supplier") or [])), _count(facts["invitees_required"])
    evidence = {"invited": invited, "required": needed, "rule": _field(facts.get("invitees_rule"))}
    if invited >= needed:
        return Check("too_few_suppliers", "pass", f"{count(invited, 'supplier')} invited; the rule needs {needed}",
                     evidence)  # fmt: skip
    return Check(
        "too_few_suppliers",
        "fail",
        f"Only {invited} supplier{'s' if invited != 1 else ''} invited and the buying rule needs {needed}: "
        "the Buyer adds suppliers or decides",
        evidence,
    )


def _stock_safe(value: Any) -> Check:
    """A stock check is confirmed by itself only when it uses usable stock: nothing on quality hold is needed to cover
    it. Reservations for production and safety stock are never taken by the store check (requests/reservation.py), so
    the check also says they are kept."""
    rows = [row for row in _entries(value) if isinstance(row, Mapping)]
    evidence = {"stock": _field(rows, *EVIDENCE_FIELDS["stock"])}
    held = [row for row in rows if _decimal(row.get("short") or 0) > 0 and _decimal(row.get("quality_hold") or 0) > 0]
    if held:
        words = "; ".join(
            f"{row['item']}: {format_qty(_decimal(row['short']))} short while {format_qty(_decimal(row['quality_hold']))} "
            "is on quality hold"
            for row in held
        )
        return Check(
            "stock_on_hold",
            "fail",
            f"Stock on quality hold could cover this ({words}): Operations decides whether to wait for inspection or buy",
            evidence,
        )
    return Check(
        "stock_on_hold",
        "pass",
        "Only usable stock is used: nothing on quality hold, no production reservation touched, safety stock kept",
        evidence,
    )


def _limit(limit: Any, value: Any, code: str) -> Check:
    return _check(
        code,
        "Taxable value against the company limit",
        {"taxable": value},
        "taxable",
        True,
        lambda amount: money(amount) <= money(limit),
        limit=limit,
    )


def _request_limit(facts: Facts) -> Check:
    """A request's limit is where its approval rule stops approving itself (the caller reads it from the rule table, so
    the rule and this check never disagree). A request the system made has none: it needs no approval."""
    if facts.get("no_approval") is True:
        return Check("over_limit_request", "skip", "No approval needed: the system made this request", {})
    return _limit(facts.get("request_limit"), facts.get("request_taxable"), "over_limit_request")


def _budget_check(action: str, facts: Facts) -> Check:
    check = _check(
        "no_budget",
        "Budget headroom",
        facts,
        "budget",
        action in RELEASE | {"request.approve"},
        lambda value: _many(
            value, lambda row: not _boolean(row, "locked") and money(row["taxable"]) <= money(row["available"])
        ),
    )
    value = facts.get("budget")
    missing = [
        row
        for row in (value if isinstance(value, (list, tuple)) else [])
        if isinstance(row, Mapping) and row.get("ref") and row.get("available") is None
    ]
    if check.status == "fail" and missing:  # no budget row: say so, not "needs complete evidence"
        names = ", ".join(
            f"{row['ref']} / GL {row['gl_code']}" if row.get("gl_code") else str(row["ref"]) for row in missing
        )
        return replace(check, detail=f"No budget set for {names}")
    return check


def _checks(action: str, policy: Policy, facts: Facts, cap: Check | None) -> list[Check]:
    """Evaluate all applicable checks in policy order, regardless of the first failure."""
    routes = facts.get("buying_route", facts.get("route"))
    route_set = {str(route) for route in routes} if isinstance(routes, (list, tuple)) else {str(routes)}
    source = facts.get("source_kind")
    entities = facts.get("erp_entities") or []
    needs_erp = (
        bool(entities)
        or facts.get("requires_erp") is True
        or (
            facts.get("requires_erp") is not False
            and (source in {"erp_pr", "erp_mrp"} or action in {"mrp.run", "stock_check.confirm"})
        )
    )
    supplier = _check(
        "supplier_ineligible",
        "Supplier eligibility",
        facts,
        "supplier",
        action in PRICED | {"rfq.send"},
        lambda value: _supplier_result(action, value),
    )
    if supplier.status == "fail":
        supplier.evidence["supplier_reason"] = _supplier_reason(supplier.evidence["supplier"])
        if action == "rfq.send":
            words = _supplier_words(facts.get("supplier"))
            supplier = replace(supplier, detail=f"A supplier needs the Buyer before the RFQ goes ({words})")
    elif supplier.status == "pass" and action == "rfq.send":
        supplier.evidence["eligible_invitees"] = [row["code"] for row in facts["supplier"] if _supplier_ok(row)]
    check_contract = action in PRICED and "contract" in route_set
    check_quotes = action == "rfq.award" or (action in RELEASE and bool(route_set & {"quotation", "quote", "rfq"}))
    check_duplicates = action in {"request.create", "request.approve"} and source in DUPLICATE_SOURCES
    checks = [
        _check(
            "stale_data",
            "ERP freshness",
            facts,
            "freshness",
            needs_erp,
            lambda value: _fresh(value, set(entities), needs_erp),
            required_entities=_field(entities),
        ),
        _check(
            "duplicate",
            "Open duplicate demand",
            facts if check_duplicates else {},
            "duplicates",
            check_duplicates,
            _duplicates_clear,
            window_days=policy.duplicate_window_days,
        ),
        _budget_check(action, facts),
        supplier,
        _check(
            "contract_no_room",
            "Contract headroom",
            facts if check_contract or action == "po.draft" else {},
            "contract",
            check_contract,
            lambda value: _many(value, _contract_fits),
        ),
        _check(
            "price_jump",
            "Unit price against its baseline",
            facts,
            "price",
            action in PRICED,
            lambda value: _many(value, lambda row: _price_fits(row, policy.price_check_pct)),
            limit_pct=policy.price_check_pct,
        ),
        _check(
            "too_few_quotes",
            "Qualifying quotes",
            facts if check_quotes or action == "po.draft" else {},
            "quotes",
            check_quotes,
            lambda value: _many(value, _quote_fits),
        ),
        cap or Check("daily_cap", "skip", "There is no final PO exposure at this checkpoint", {}),
        _check(
            "unclear_rule",
            "Applicable rule resolution",
            facts,
            "rules",
            action in REQUIRES_RULES,
            lambda value: (
                _many(value, lambda row: _boolean(row, "resolved") and bool(row["ref"]) and row["version"] is not None)
                and (action not in RELEASE | {"source.route"} or bool(route_set) and route_set <= BUYING_ROUTES)
            ),
            buying_route=_field(routes),
        ),
    ]
    if action in {"request.create", "request.approve"} and source not in SOURCES:
        checks[-1] = Check(
            "unclear_rule", "fail", "The request source is missing or unknown", {"source_kind": _field(source)}
        )
    if action == "rfq.send" and "invitees_required" in facts:
        checks.append(_enough_suppliers(facts))
    if action == "stock_check.confirm" and "stock" in facts:
        checks.append(_stock_safe(facts["stock"]))
    if action == "request.approve":
        checks.append(_request_limit(facts))
    if action in RELEASE:  # a split purchase is checked on its added-up value (orders/small_decisions.split_judged)
        checks.append(
            _limit(policy.autopilot_limit, facts.get("limit_value", facts.get("po_taxable")), "over_limit_po")
        )
    return checks


def _subject_key(action: str, subject: Facts) -> str:
    return json.dumps([action, subject["type"], str(subject["ref"])])


def _lock_subject(db: Session, action: str, subject: Facts) -> None:
    db.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "autopilot:" + _subject_key("po.release" if action in RELEASE else action, subject)},
    )


def _subject(row: Facts) -> dict[str, Any]:
    return {
        "type": row["subject_type"],
        "ref": row["subject_ref"],
        "version": row["subject_version"],
        "location": row["location_code"],
    }


def _same_version(left: Facts, right: Facts) -> bool:
    return str(left.get("version")) == str(right.get("version"))


def _decision(row: Facts) -> Decision:
    return Decision(
        row["decision"] == "allow",
        row["decision"],
        row["reason_code"],
        row["reason_text"],
        [Check(**check) for check in row["checks"]],
        row["policy_revision"],
        row["id"],
        row["task_id"],
        row["assignee_id"],
        row["next_action"],
    )


def _owner_permission(action: str, code: str, facts: Facts) -> str:
    if code == "duplicate" and facts.get("source_kind") != "erp_pr":
        return "request.approve"
    if code == "duplicate":
        return "po.create"
    if code in autopilot_owners.BUYER_STOPS and action == "rfq.send":
        return "rfq.send"
    return CHECK_OWNERS.get(code, ACTION_OWNERS.get(action, "po.create"))


def _stop_task(
    db: Session,
    tenant: str,
    action: str,
    case_key: str,
    subject: Facts,
    facts: Facts,
    code: str,
    reason: str,
    now: datetime,
) -> tuple[int | None, int | None, dict[str, str] | None, dict[str, Any]]:
    permission = _owner_permission(action, code, facts)
    owner = autopilot_owners.resolve(db, tenant, action, code, subject, facts, permission, business_date(now))
    who, setup = owner.user_id, owner.missing is not None
    if owner.missing is not None:
        reason = f"No eligible {owner.missing.replace('_', ' ')} is configured for this case. {reason}"
        permission = "admin.settings"
    assignment = {
        "permission": permission,
        "department": facts.get("department"),
        "setup_exception": setup,
        "owner_role": owner.role,
        "missing_owner_role": owner.missing,
        "delegate_for": owner.delegate_for,
        "owner_rule": asdict(owner.rule) if owner.rule else None,
        "excluded_user_ids": _field(facts.get("excluded_user_ids", [])),
    }
    if who is None:
        audit.record(
            db,
            ACTOR,
            "autopilot.no_owner",
            "autopilot_case",
            case_key,
            reason=reason,
            after={"action": action, "permission": permission},
        )
        return None, None, None, assignment

    next_action = (facts.get("next_actions") or {}).get(code, facts.get("next_action"))
    if setup:
        next_action = {
            "method": "GET",
            "path": f"/api/autopilot/log?case_key={quote(case_key, safe='')}",
            "label": "Review the missing company role",
        }
    elif next_action is None and code in {"over_limit_request", "over_limit_po"}:
        path = "requisitions" if code == "over_limit_request" else "purchase-orders"
        next_action = {
            "method": "POST",
            "path": f"/api/{path}/{quote(str(subject['ref']), safe='')}/approve",
            "label": "Review for approval",
        }
    if (
        not isinstance(next_action, dict)
        or not all(isinstance(next_action.get(key), str) for key in ("method", "path", "label"))
        or not next_action["path"].startswith("/api/")
    ):
        next_action = {
            "method": "GET",
            "path": f"/api/autopilot/log?case_key={quote(case_key, safe='')}",
            "label": "Review the Autopilot stop",
        }
    next_action = {key: next_action[key] for key in ("method", "path", "label")}
    key = "autopilot:" + _subject_key(action, subject)
    demand_group = facts.get("demand_stop_group") if code == "stale_data" else None
    if demand_group:
        key = "autopilot:demand:" + json.dumps([action, demand_group, who], separators=(",", ":"))
        assignment["grouped_demand_task"] = True
    payload = {
        "case_key": case_key,
        "subject": _field(subject, "type", "ref", "version", "location"),
        "action": action,
        "next_action": next_action,
        "reason": reason,
        **assignment,
    }
    if document := facts.get("demand_stop_document"):
        item = facts.get("demand_stop_item")
        label = f"{document} · {item}" if item else document
        next_step = f" {STALE_ERP_NEXT}" if code == "stale_data" else ""
        title = f"{label}: {reason.rstrip('.')}.{next_step}"[:200]
    else:
        title = f"{'Company setup: ' if setup else ''}{action} for {subject['ref']}: {reason}"[:200]
    existing = db.execute(
        text("select id from task where case_key = :k and status in ('open', 'overdue') for update"),
        {"k": key},
    ).scalar()
    if existing is None:
        # The existing task service commits its session. A joined savepoint keeps the task and decision atomic.
        with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
            task_id = tasks.create_task(
                task_db,
                tenant,
                kind="autopilot_stop",
                title=title,
                assignee=who,
                now=now,
                actor=ACTOR,
                sla_hours=settings.number(db, "case_due_days", "2") * 9,
                payload=payload,
                calendar=reference.calendar_for_location(db, subject.get("location")),
                case_key=key,
                step=action,
                email=False,
            )
    elif demand_group:
        task_id = int(existing)
    else:
        task_id = int(existing)
        db.execute(
            text("update task set assignee = :who, title = :title, payload = cast(:payload as jsonb) where id = :id"),
            {"id": task_id, "who": who, "title": title, "payload": json.dumps(payload, default=str)},
        )
        audit.record(
            db, ACTOR, "autopilot.task_updated", "task", task_id, after={"assignee": who, "case_key": case_key}
        )
    return task_id, who, next_action, assignment


def _write(
    db: Session,
    action: str,
    case_key: str,
    attempt_key: str,
    subject: Facts,
    now: datetime,
    policy: Policy,
    outcome: Outcome,
    reason_code: str,
    reason: str,
    checks: list[Check],
    *,
    task_id: int | None = None,
    assignee_id: int | None = None,
    next_action: dict[str, str] | None = None,
    facts: Facts | None = None,
    evidence: Facts | None = None,
    actor: sod.Actor = ACTOR,
    phase: str = "decision",
) -> Decision:
    data = facts or {}
    versions: list[Any] = []
    for check in checks:
        key = {
            "unclear_rule": "rules",
            "too_few_quotes": "quotes",
            "stale_data": "freshness",
            "no_budget": "budget",
            "contract_no_room": "contract",
            "price_jump": "price",
        }.get(check.code)
        if key is None:
            continue
        items = check.evidence.get(key)
        for row in items if isinstance(items, list) else [items]:
            if isinstance(row, dict):
                version = row.get("rule_version", row.get("version"))
                if version is not None:
                    versions.append(
                        {"type": key, "ref": row.get("ref", row.get("entity", row.get("line_no"))), "version": version}
                    )
    stored_checks = json.dumps([asdict(check) for check in checks], default=str)
    log_id = int(
        db.execute(
            text("""
            insert into autopilot_log (
                case_key, action, task_id, attempt_key, subject_type, subject_ref, subject_version, location_code,
                occurred_at, business_date, actor, policy_revision, related_rule_versions, decision, checks,
                reason_code, reason_text, assignee_id, next_action, recommendation_id, evidence, phase
            ) values (
                :case, :action, :task, :attempt, :type, :ref, :version, :location, :now, :day, :actor, :revision,
                cast(:versions as jsonb), :outcome, cast(:checks as jsonb), :code, :reason, :assignee,
                cast(:next as jsonb), :recommendation, cast(:evidence as jsonb), :phase
            ) returning id
        """),
            {
                "case": case_key,
                "action": action,
                "task": task_id,
                "attempt": attempt_key,
                "type": subject["type"],
                "ref": str(subject["ref"]),
                "version": str(subject["version"]) if subject.get("version") is not None else None,
                "location": subject.get("location"),
                "now": now,
                "day": business_date(now),
                "actor": actor.identity,
                "revision": policy.revision,
                "versions": json.dumps(versions, default=str),
                "outcome": outcome,
                "checks": stored_checks,
                "code": reason_code,
                "reason": reason,
                "assignee": assignee_id,
                "next": json.dumps(next_action) if next_action else None,
                "recommendation": data.get("recommendation_id"),
                "evidence": json.dumps(evidence or {}, default=str),
                "phase": phase,
            },
        ).scalar_one()
    )
    audit.record(
        db,
        actor,
        f"autopilot.{phase}",
        "autopilot_log",
        log_id,
        reason=reason,
        rule_version=str(policy.revision),
        after={"action": action, "outcome": outcome, "case_key": case_key},
    )
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant:
        ai_jobs.project_after(db, tenant, "autopilot", log_id, now)
        if (action, phase) in {("rfq.send", "queued"), ("po.send", "sent")}:
            from p2p.agents import autopilot_feedback

            ref = str(subject["ref"])
            title = f"Automated action queued {ref}" if phase == "queued" else f"Automated action sent {ref}"
            autopilot_feedback.record(db, tenant, str(subject["type"]), ref, title)
    return Decision(
        outcome == "allow",
        outcome,
        reason_code,
        reason,
        [Check(**row) for row in json.loads(stored_checks)],
        policy.revision,
        log_id,
        task_id,
        assignee_id,
        next_action,
    )


def _prior(db: Session, action: str, case_key: str, attempt_key: str) -> dict[str, Any] | None:
    found = rows(
        db,
        "select * from autopilot_log where action = :a and case_key = :c and attempt_key = :k",
        a=action,
        c=case_key,
        k=attempt_key,
    )
    return found[0] if found else None


def _latest_stop(db: Session, action: str, subject: Facts) -> dict[str, Any] | None:
    found = rows(
        db,
        "select l.* from autopilot_log l left join task t on t.id = l.task_id "
        "where l.action = :a and l.subject_type = :type and l.subject_ref = :ref "
        "and l.decision = 'stop' and l.phase in ('decision', 'held') "
        "and (t.status in ('open', 'overdue') or l.task_id is null) "
        "and not exists (select 1 from autopilot_log later where later.action = l.action "
        "and later.subject_type = l.subject_type and later.subject_ref = l.subject_ref and later.id > l.id "
        "and later.phase = 'decision' and later.decision = 'allow') "
        "order by l.id desc limit 1",
        a=action,
        type=subject["type"],
        ref=str(subject["ref"]),
    )
    return found[0] if found else None


def held_reason(db: Session, request_no: str) -> str | None:
    """Why a draft request is held for a person (the open stop on its approval check), in the words the check stored."""
    stop = _latest_stop(db, "request.approve", {"type": "request", "ref": request_no})
    return str(stop["reason_text"]) if stop and stop["reason_text"] else None


def _prerequisite(
    action: str,
    policy: Policy,
    kill: bool,
    facts: Facts,
) -> tuple[Outcome, str, str] | None:
    if action not in STAGES:
        return "stop", "action_locked", "This action requires a person"
    if kill or not policy.enabled:
        return "stop", "autopilot_off", "Autopilot is switched off"
    mode = mode_for(policy, STAGES[action])
    if mode != "local":
        return (
            ("external", "stage_external", "The ERP owns this stage")
            if mode == "erp"
            else ("disabled", "stage_disabled", "This stage is switched off")
        )
    if action in policy.person_actions:
        return (
            "stop",
            "kept_for_person",
            f"The company's Autopilot policy (revision {policy.revision}) keeps “{autonomy.label(action)}” with a person",
        )
    case_actors = facts.get("case_actors")
    if case_actors is not None:
        try:
            sod.check_segregation(case_actors, facts["duty"], facts.get("actor", ACTOR))
        except (sod.SegregationError, KeyError, ValueError, AttributeError, TypeError):
            return "stop", "segregation_of_duties", "Segregation of duties requires another person"
    if facts.get("sod_ok") is False:
        return "stop", "segregation_of_duties", "Segregation of duties requires another person"
    if action in AUTHENTICATED and not (facts.get("authenticated") is True and facts.get("current") is True):
        return "stop", "unverified_reference", "This transition needs an authenticated, current reference"
    return None


def may_do(
    db: Session,
    tenant: str,
    action: str,
    case_key: str,
    *,
    subject: Facts,
    facts: Facts,
    now: datetime,
    attempt_key: str,
) -> Decision:
    """Evaluate and audit one attempt. The caller owns the transaction and must enforce the subject version."""
    from p2p.agents import autopilot_capacity

    require_tenant(db, tenant)
    if not case_key or not attempt_key or not subject.get("type") or not subject.get("ref"):
        raise ValueError("Autopilot requires an action, case, subject and attempt reference")
    today = business_date(now)
    lock_switch(db)
    _lock_subject(db, action, subject)
    if old := _prior(db, action, case_key, attempt_key):
        if _subject_key(action, _subject(old)) != _subject_key(action, subject) or not _same_version(
            _subject(old), subject
        ):
            raise ValueError("This Autopilot attempt refers to a different subject or version")
        previous = _decision(old)
        if previous.allowed and autonomy.switch_is_on(db):
            return replace(previous, allowed=False, outcome="stop", reason_code="autopilot_off",
                           reason="Autopilot is switched off")  # fmt: skip
        return previous
    policy = policy_in_force(db, today)
    if "erp_entities" in facts and "freshness" not in facts:
        facts = {**facts, "freshness": freshness_facts(db, facts["erp_entities"], now=now)}
    cap = None
    if action in RELEASE or (action in {"po.draft", "rfq.award", "source.route"} and "po_taxable" in facts):
        cap = autopilot_capacity.check(
            db,
            policy,
            today,
            facts.get("po_taxable"),
            subject=subject if action in RELEASE else None,
        )
    checks = _checks(action, policy, facts, cap)
    failure = next((check for check in checks if check.status == "fail"), None)
    outcome: Outcome = "stop" if failure else "allow"
    code, reason = (failure.code, failure.detail) if failure else ("allowed", "The applicable Autopilot checks passed")
    stop = _latest_stop(db, action, subject)
    prerequisite = _prerequisite(action, policy, autonomy.switch_is_on(db), facts)
    if prerequisite:
        outcome, code, reason = prerequisite
    elif policy.trial_mode:
        outcome, code, reason = "trial", "trial_mode", f"Trial: {reason}"
    elif attempt_key.startswith("retry:") and not _queued_retry_is_current(
        db, tenant, stop, subject, attempt_key, today
    ):
        outcome, code, reason = "disabled", "retry_superseded", "The authorised retry is no longer current"
    elif stop and stop["reason_code"] in {"autopilot_off", "work_held"} and not attempt_key.startswith("retry:"):
        outcome, code, reason = "stop", "work_held", "This case is held until its owner retries it"
    task_id = assignee = None
    next_action = None
    evidence = {
        "department": _field(facts.get("department")),
        "source_kind": _field(facts.get("source_kind")),
        "owners": _field(facts.get("owners", {}), "autopilot_off", action),
        "excluded_user_ids": _field(facts.get("excluded_user_ids", [])),
    }
    if outcome == "trial":
        evidence["would_outcome"] = "stop" if failure else "allow"
    if outcome == "stop" and action in STAGES:
        if code == "stale_data" and facts.get("demand_stop_document"):
            reason = STALE_ERP_REASON
        task_id, assignee, next_action, assignment = _stop_task(
            db,
            tenant,
            action,
            case_key,
            subject,
            facts,
            code,
            reason,
            now,
        )
        evidence.update(assignment)
    if outcome == "allow" and stop and stop["task_id"] is not None and not stop["evidence"].get("grouped_demand_task"):
        with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
            tasks.complete_task(task_db, stop["task_id"], None, now=now, reason="Autopilot was able to continue.")
    actor = facts.get("actor", ACTOR)
    result = _write(
        db,
        action,
        case_key,
        attempt_key,
        subject,
        now,
        policy,
        outcome,
        code,
        reason,
        checks,
        task_id=task_id,
        assignee_id=assignee,
        next_action=next_action,
        facts=facts,
        evidence=evidence,
        actor=actor,
    )
    if (
        outcome == "stop"
        and subject["type"] in {"request", "po", "rfq"}
        and (
            not stop
            or stop["reason_code"] != code
            or stop["assignee_id"] != assignee
            or not _same_version(_subject(stop), subject)
        )
    ):
        from p2p.agents import autopilot_feedback

        ref = str(subject["ref"])
        message = STALE_ERP_REASON if code == "stale_data" else reason
        autopilot_feedback.record(
            db,
            tenant,
            str(subject["type"]),
            ref,
            f"Automated action paused {ref}: {message}",
            assignee=assignee,
            stopped=True,
            task_id=task_id,
        )
    return result


def _pending(db: Session, action: str, subject: Facts) -> dict[str, Any] | None:
    found = rows(
        db,
        "select * from autopilot_log where action = :a and subject_type = :type and subject_ref = :ref "
        "and subject_version is not distinct from cast(:version as text) "
        "and phase in ('queued', 'retry_queued', 'committed', 'undone', 'sent', 'held') order by id desc limit 1",
        a=action,
        type=subject["type"],
        ref=str(subject["ref"]),
        version=str(subject["version"]) if subject.get("version") is not None else None,
    )
    return found[0] if found else None


def _live_intent(db: Session, original: Facts, subject: Facts, policy: Policy, kill: bool, day: date) -> bool:
    action = original["action"]
    if (
        _prerequisite(action, policy, kill, {"authenticated": True, "current": True})
        or policy.trial_mode
        or original["policy_revision"] != policy.revision
        or original["business_date"] != day
    ):
        return False
    latest = db.execute(
        text(
            "select max(id) from autopilot_log where action = :a and subject_type = :t and subject_ref = :r "
            "and phase in ('decision', 'held', 'retry_queued')"
        ),
        {"a": action, "t": subject["type"], "r": str(subject["ref"])},
    ).scalar_one()
    return bool(latest == original["id"])


def live_intent(db: Session, tenant: str, log_id: int, *, subject: Facts, now: datetime) -> bool:
    """Recheck a version-bound allowed decision before starting queued work or handing mail to transport."""
    require_tenant(db, tenant)
    day = business_date(now)
    lock_switch(db)
    matches = rows(
        db, "select * from autopilot_log where id = :id and phase = 'decision' and decision = 'allow'", id=log_id
    )
    if not matches:
        return False
    original = matches[0]
    action = original["action"]
    if _subject_key(action, _subject(original)) != _subject_key(action, subject) or not _same_version(
        _subject(original), subject
    ):
        return False
    _lock_subject(db, action, subject)
    return _live_intent(db, original, subject, policy_in_force(db, day), autonomy.switch_is_on(db), day)


def record_phase(
    db: Session,
    tenant: str,
    decision: Decision,
    *,
    subject: Facts,
    phase: Literal["queued", "committed", "undone", "sent"],
    now: datetime,
    message_ids: tuple[str, ...] = (),
    facts: Facts | None = None,
) -> int:
    """Record durable work in the caller's transaction. Associate only its automatic outbox messages."""
    require_tenant(db, tenant)
    day = business_date(now)
    lock_switch(db)
    policy = policy_in_force(db, day)
    found = rows(db, "select * from autopilot_log where id = :id and phase = 'decision'", id=decision.log_id)
    if not found or found[0]["decision"] != "allow":
        raise ValueError("This phase requires an allowed Autopilot decision")
    original = found[0]
    action, case = original["action"], original["case_key"]
    if _subject_key(action, _subject(original)) != _subject_key(action, subject) or not _same_version(
        _subject(original),
        subject,
    ):
        raise ValueError("The Autopilot decision belongs to a different subject version")
    _lock_subject(db, action, subject)
    key = f"phase:{decision.log_id}:{phase}"
    if previous := _prior(db, action, case, key):
        return int(previous["id"])
    if phase in {"queued", "committed"} and not _live_intent(
        db, original, subject, policy, autonomy.switch_is_on(db), day
    ):
        raise ValueError("This transition requires a fresh live Autopilot decision")
    latest = _pending(db, action, subject)
    if phase == "sent" and (not latest or latest["phase"] not in {"queued", "committed"}):
        raise ValueError("Only a queued or committed send can be recorded as sent")
    evidence = dict(latest["evidence"]) if latest and latest["phase"] in {"queued", "retry_queued", "committed"} else {}
    evidence["decision_log_id"] = decision.log_id
    if message_ids:
        evidence["message_ids"] = list(dict.fromkeys(message_ids))
    if phase == "queued":
        wf = workflows.join_or_start(db, "autopilot", _subject_key(action, subject), capability="autopilot")
        evidence["workflow_id"] = wf.id
        metadata = {**original["evidence"], **(facts or {})}
        for name in ("department", "source_kind"):
            evidence[name] = _field(metadata.get(name))
        evidence["owners"] = _field(metadata.get("owners", {}), "autopilot_off", action)
        evidence["excluded_user_ids"] = _field(metadata.get("excluded_user_ids", []))
    elif evidence.get("workflow_id") and (phase in {"sent", "undone"} or not evidence.get("message_ids")):
        workflows.close(db, int(evidence["workflow_id"]), "cancelled" if phase == "undone" else "done", phase)
    return _write(
        db,
        action,
        case,
        key,
        subject,
        now,
        policy,
        "allow",
        phase,
        f"Autopilot work is {phase}",
        decision.checks,
        evidence=evidence,
        phase=phase,
        facts={"recommendation_id": original["recommendation_id"]},
    ).log_id


def handover(db: Session, tenant: str, *, reason: str, now: datetime) -> dict[str, list[int]]:
    """Hold durable automated work and cancel its unsent email in the switch transaction."""
    from p2p.agents import autopilot_capacity

    require_tenant(db, tenant)
    lock_switch(db, exclusive=True)
    policy = policy_in_force(db, business_date(now))
    pending = rows(
        db,
        "select * from (select distinct on (action, subject_type, subject_ref, subject_version) * from autopilot_log "
        "where phase in ('queued', 'retry_queued', 'committed', 'undone', 'sent', 'held') "
        "order by action, subject_type, subject_ref, subject_version, id desc) l "
        "where phase in ('queued', 'retry_queued') or (phase = 'committed' and evidence ? 'message_ids') order by id",
    )
    messages = sorted({msg for row in pending for msg in row["evidence"].get("message_ids", [])})
    if messages:
        db.execute(
            text("select id from email_message where message_id = any(:ids) order by id for update"), {"ids": messages}
        ).all()
        for message_id in messages:
            outbox.cancel(db, message_id, reason)
    reservations = db.execute(
        text("select po_no, version from autopilot_po_capacity where state = 'reserved' order by po_no, version")
    ).all()
    for po_no, version in reservations:
        autopilot_capacity.finish_po_capacity(db, po_no, version, disposition="release", now=now)
    ids: list[int] = []
    for row in pending:
        subject = _subject(row)
        action, case = row["action"], row["case_key"]
        _lock_subject(db, action, subject)
        task_id, who, next_action, assignment = _stop_task(
            db,
            tenant,
            action,
            case,
            subject,
            row["evidence"],
            "autopilot_off",
            reason,
            now,
        )
        if task_id is not None:
            ids.append(task_id)
        workflow_id = row["evidence"].get("workflow_id")
        if workflow_id:
            workflows.close(db, int(workflow_id), "handed_over", reason, task_id=task_id)
        _write(
            db,
            action,
            case,
            f"hold:{row['id']}",
            subject,
            now,
            policy,
            "stop",
            "autopilot_off",
            reason,
            [],
            task_id=task_id,
            assignee_id=who,
            next_action=next_action,
            phase="held",
            evidence={**row["evidence"], **assignment, "prior_log_id": row["id"]},
        )
    return {"task_ids": list(dict.fromkeys(ids))}


RETRY_EVENT = "autopilot.retry"
Retry = Callable[[Session, str, dict[str, Any], str, str, datetime], None]
RETRY_HANDLERS: dict[str, Retry] = {}


def register_retry(action: str, handler: Retry) -> None:
    """Register the domain transition. It must lock the subject, reload facts and call may_do with the retry key."""
    if action not in STAGES:
        raise ValueError("Unknown Autopilot action")
    RETRY_HANDLERS[action] = handler


def _can_review(db: Session, user_id: int, row: Facts) -> bool:
    evidence = row["evidence"]
    action = row["action"]
    if user_id == row["assignee_id"]:
        return True
    if action not in STAGES:
        return False
    location, department = row["location_code"], evidence.get("department")
    review = "request.approve" if action == "request.create" else ACTION_OWNERS.get(action, "po.create")
    return any(
        permissions.can(db, user_id, permission, location=location, department=department)
        for permission in (
            {_owner_permission(action, row["reason_code"], evidence), review, "admin.settings"} - {"request.create"}
        )
    )


def log_page(
    db: Session,
    tenant: str,
    user_id: int,
    *,
    case_key: str | None,
    action: str | None,
    after_id: int,
    limit: int,
) -> dict[str, Any]:
    require_tenant(db, tenant)
    if user_id not in capabilities.active_people(tenant):
        raise HTTPException(403, "An active company login is required")
    admin = permissions.can(db, user_id, "admin.settings")
    entries: list[dict[str, Any]] = []
    cursor = after_id
    while len(entries) <= limit:
        batch = rows(
            db,
            "select l.*, u.display_name as assignee_name from autopilot_log l "
            "left join user_profile u on u.user_id = l.assignee_id "
            "where l.id > :after and (cast(:case as text) is null or l.case_key = :case) "
            "and (cast(:action as text) is null or l.action = :action) order by l.id limit :limit",
            after=cursor,
            case=case_key,
            action=action,
            limit=limit + 1,
        )
        entries.extend(row for row in batch if admin or _can_review(db, user_id, row))
        if len(batch) <= limit:
            break
        cursor = batch[-1]["id"]
    return {"entries": entries[:limit], "next_after_id": entries[limit - 1]["id"] if len(entries) > limit else None}


def _can_retry(db: Session, tenant: str, user_id: int, row: Facts, on: date) -> bool:
    evidence = row["evidence"]
    permission = evidence.get("permission", _owner_permission(row["action"], row["reason_code"], evidence))
    return (
        row["assignee_id"] == user_id
        and user_id in capabilities.active_people(tenant)
        and not evidence.get("setup_exception", False)
        and str(user_id) not in {str(uid).removeprefix("user:") for uid in evidence.get("excluded_user_ids", [])}
        and autopilot_owners.can_act(
            db,
            tenant,
            user_id,
            permission,
            evidence,
            row["location_code"],
            on,
        )
    )


def _queued_retry_is_current(
    db: Session,
    tenant: str,
    stop: Facts | None,
    subject: Facts,
    attempt_key: str,
    on: date,
) -> bool:
    if not stop or attempt_key != f"retry:{stop['id']}" or not _same_version(_subject(stop), subject):
        return False
    queued = _prior(db, stop["action"], stop["case_key"], f"retry_queued:{stop['id']}")
    if queued is None:
        return False
    assignee = db.execute(text("select assignee from task where id = :id for update"), {"id": stop["task_id"]}).scalar()
    return (
        assignee is not None
        and queued["assignee_id"] == assignee
        and _can_retry(
            db,
            tenant,
            assignee,
            {**stop, "assignee_id": assignee},
            on,
        )
    )


def queue_retry(
    db: Session,
    tenant: str,
    user_id: int,
    task_id: int,
    log_id: int,
    reason: str,
    *,
    now: datetime,
) -> None:
    require_tenant(db, tenant)
    if not reason.strip():
        raise HTTPException(422, "Give a reason for retrying the stop")
    lock_switch(db)
    found = rows(
        db,
        "select l.*, t.assignee as current_assignee from autopilot_log l join task t on t.id = l.task_id "
        "where l.task_id = :task and l.id = :log and l.decision = 'stop' and t.kind = 'autopilot_stop'",
        task=task_id,
        log=log_id,
    )
    if not found:
        raise HTTPException(404, "Autopilot stop not found")
    row = found[0]
    action, subject = row["action"], _subject(row)
    _lock_subject(db, action, subject)
    current_assignee = db.execute(
        text("select assignee from task where id = :task for update"), {"task": task_id}
    ).scalar()
    if current_assignee != user_id or not _can_retry(
        db, tenant, user_id, {**row, "assignee_id": current_assignee}, business_date(now)
    ):
        raise HTTPException(404, "Autopilot stop not found")
    policy = policy_in_force(db, business_date(now))
    current = _latest_stop(db, action, subject)
    if not current or current["id"] != log_id:
        raise HTTPException(409, "This Autopilot stop has been superseded")
    if (
        autonomy.switch_is_on(db)
        or not policy.enabled
        or policy.trial_mode
        or mode_for(policy, STAGES[action]) != "local"
    ):
        raise HTTPException(409, "Autopilot is disabled for this transition")
    case = row["case_key"]
    attempt = f"retry:{log_id}"
    phase_key = f"retry_queued:{log_id}"
    if _prior(db, action, case, phase_key):
        return
    _write(
        db,
        action,
        case,
        phase_key,
        subject,
        now,
        policy,
        "allow",
        "retry_queued",
        reason.strip(),
        [],
        task_id=task_id,
        assignee_id=user_id,
        next_action=row["next_action"],
        actor=sod.user(user_id),
        evidence={**row["evidence"], "stop_log_id": log_id},
        phase="retry_queued",
    )
    events.emit(
        db, RETRY_EVENT, attempt, source="autopilot", payload={"log_id": log_id, "user_id": user_id}, occurred_at=now
    )


@events.route(RETRY_EVENT)
def _run_retry(db: Session, tenant: str, event: events.EventRow) -> None:
    log_id, user_id = int(event.payload["log_id"]), int(event.payload["user_id"])
    row = rows(db, "select * from autopilot_log where id = :id", id=log_id)[0]
    action, subject = row["action"], _subject(row)
    current = _latest_stop(db, action, subject)
    if not current or current["id"] != log_id:
        return
    current_assignee = db.execute(text("select assignee from task where id = :id"), {"id": row["task_id"]}).scalar()
    now = business_now()
    if current_assignee != user_id or not _can_retry(db, tenant, user_id, row, business_date(now)):
        return
    if autonomy.switch_is_on(db):
        return
    policy = policy_in_force(db, business_date(now))
    if not policy.enabled or policy.trial_mode or mode_for(policy, STAGES[action]) != "local":
        return
    handler = RETRY_HANDLERS.get(action)
    if handler is None:
        raise RuntimeError(f"The domain retry handler for {action} is not registered")
    handler(db, tenant, subject, row["case_key"], event.key, now)


# The one front door for the steps that use Autopilot (spec step 4): policy and stage modes come from
# autopilot_policy; capacity lives in autopilot_capacity, which imports this module, so it is reached lazily.
__all__ = ["finish_po_capacity", "handover", "may_do", "policy_in_force", "reserve_po_capacity", "stage_mode"]


def reserve_po_capacity(*args: Any, **kwargs: Any) -> Any:
    from p2p.agents import autopilot_capacity

    return autopilot_capacity.reserve_po_capacity(*args, **kwargs)


def finish_po_capacity(*args: Any, **kwargs: Any) -> Any:
    from p2p.agents import autopilot_capacity

    return autopilot_capacity.finish_po_capacity(*args, **kwargs)
