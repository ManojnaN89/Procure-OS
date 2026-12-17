"""Tenant demand identities, evidence and transitions over the existing domain services."""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot, autopilot_feedback, autopilot_policy, recommendations
from p2p.ai_steps import need_check_note
from p2p.ai_steps.gateway import Gateway
from p2p.approvals import chasing, deputies, workflow
from p2p.erp import freshness
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import round_money
from p2p.formulas.words import count
from p2p.mrp import quantities
from p2p.platform import audit, notifications, permissions, tasks, workflows
from p2p.platform.sod import Actor, user
from p2p.requests import drafts, estimates, lifecycle, need_check
from p2p.requests.need_check import NeedError as NeedError

PERSONAL = ("manual", "plain_words")
READ_ACTIONS = ("request.create", "request.approve", "material.manage", "mrp.run", "rfq.create", "grn.create")


@dataclass(frozen=True)
class DemandDecision:
    demand_id: int
    status: str
    disposition: str | None
    task_id: int | None


def record(
    db: Session,
    actor: Actor,
    *,
    kind: str,
    system: str,
    ref: str,
    line: str,
    item: str | None,
    uom: str | None,
    qty: Decimal,
    need_by: date,
    location: str,
    requester: str | None = None,
    department: str | None = None,
    group: str | None = None,
    price: Decimal | None = None,
    case_key: str | None = None,
    status: str = "pending",
    disposition: str | None = None,
) -> int:
    params = {
        "kind": kind,
        "system": system,
        "ref": ref,
        "line": line,
        "item": item,
        "uom": uom,
        "qty": qty,
        "need": need_by,
        "loc": location,
        "requester": requester,
        "dep": department,
        "group": group,
        "price": price,
        "key": case_key or f"{'manual' if kind == 'plain_words' else kind}:{ref}:{line}",
        "status": status,
        "disposition": disposition,
    }
    changed = db.execute(
        text("""
        insert into autopilot_demand_line as d
            (source_kind, source_system, source_ref, source_line, intake_group_id, item_code, uom, qty, need_by,
             location_code, requester, department_code, intended_unit_price, case_key, status, disposition)
        values (:kind, :system, :ref, :line, :group, :item, :uom, :qty, :need, :loc, :requester,
                :dep, :price, :key, :status, :disposition)
        on conflict (source_kind, source_system, source_ref, source_line) do update
        set item_code = excluded.item_code, uom = excluded.uom, qty = excluded.qty, need_by = excluded.need_by,
            location_code = excluded.location_code, requester = excluded.requester, department_code = excluded.department_code,
            intended_unit_price = excluded.intended_unit_price, source_revision = d.source_revision + 1,
            updated_at = now(), status = excluded.status, disposition = excluded.disposition
        where (d.item_code, d.uom, d.qty, d.need_by, d.location_code, d.requester, d.department_code, d.intended_unit_price)
            is distinct from
              (excluded.item_code, excluded.uom, excluded.qty, excluded.need_by, excluded.location_code,
               excluded.requester, excluded.department_code, excluded.intended_unit_price)
           or (excluded.status = 'cancelled' and d.status <> 'cancelled')
           or (excluded.status <> 'cancelled' and d.status = 'cancelled')
        returning id, source_revision
    """),
        params,
    ).first()
    if changed:
        audit.record(
            db,
            actor,
            "demand.record",
            "autopilot_demand_line",
            changed.id,
            after={"case_key": params["key"], "revision": changed.source_revision, "qty": str(qty)},
        )
        return int(changed.id)
    return int(
        db.execute(
            text("""
        select id from autopilot_demand_line
        where (source_kind, source_system, source_ref, source_line) = (:kind, :system, :ref, :line)
    """),
            params,
        ).scalar_one()
    )


def link(
    db: Session,
    actor: Actor,
    demand_id: int,
    document_type: str,
    ref: str,
    line: str,
    role: str,
    qty: Decimal,
) -> None:
    changed = db.execute(
        text("""
        insert into autopilot_demand_link as l
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select id, :type, :ref, :line, :role, :qty, source_revision from autopilot_demand_line where id = :id
        on conflict (demand_id, document_type, document_ref, document_line, role)
        do update set qty = excluded.qty, source_revision = excluded.source_revision
        where (l.qty, l.source_revision) is distinct from (excluded.qty, excluded.source_revision)
        returning source_revision
    """),
        {"id": demand_id, "type": document_type, "ref": ref, "line": line, "role": role, "qty": qty},
    ).scalar()
    if changed is not None:
        audit.record(
            db,
            actor,
            "demand.link",
            "autopilot_demand_line",
            demand_id,
            after={"type": document_type, "ref": ref, "line": line, "qty": str(qty), "role": role, "revision": changed},
        )


def links_of(db: Session, ids: list[int]) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text("""
        select * from autopilot_demand_link where demand_id = any(:ids)
        order by document_type, document_ref, document_line, role
    """),
            {"ids": ids},
        ).mappings()
    ]


def group_for_request(db: Session, no: str) -> int | None:
    found = db.execute(
        text("""
        select min(l.demand_id) from autopilot_demand_link l join autopilot_demand_line d on d.id = l.demand_id
        where l.document_type = 'request' and l.document_ref = :no and d.intake_group_id is not null
    """),
        {"no": no},
    ).scalar_one()
    return int(found) if found is not None else None


def _get(db: Session, demand_id: int) -> dict[str, Any]:
    row = db.execute(text("select * from autopilot_demand_line where id = :id"), {"id": demand_id}).mappings().first()
    if row is None:
        raise NeedError("Demand line not found.", 404)
    return dict(row)


def visible(db: Session, row: dict[str, Any], user_id: int) -> bool:
    loc, dep = row["location_code"], row["department_code"]
    if row["requester"] == workflow.org_code_of(db, user_id) and row["requester"]:
        return permissions.can(db, user_id, "request.create", location=loc, department=dep) or (
            row["source_kind"] == "unordered_receipt" and permissions.can(db, user_id, "grn.create", location=loc)
        )
    return any(permissions.can(db, user_id, action, location=loc, department=dep) for action in READ_ACTIONS[1:])


def visible_line(db: Session, demand_id: int, user_id: int) -> dict[str, Any]:
    row = _get(db, demand_id)
    if not visible(db, row, user_id):
        raise NeedError("Demand line not found.", 404)
    return row


def _assignee(db: Session, task_id: int | None) -> int | None:
    if not task_id:
        return None
    return db.execute(text("select assignee from task where id = :id"), {"id": task_id}).scalar()


def _person_name(db: Session, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    return db.execute(text("select display_name from user_profile where user_id = :u"), {"u": user_id}).scalar()


def _check_why(figures: dict[str, Any]) -> dict[str, Any]:
    labels = {
        "stock_covers": "Usable stock covers the need",
        "already_ordered": "Stock and timely open purchasing cover the need",
        "unusual_qty": "Quantity above usual use",
        "unusual_price": "Price outside the last-paid threshold",
        "duplicate": "Similar open request",
        "clarification": "Catalogue item needs clarification",
    }
    flags = figures["flags"]
    return {
        "outcome": "Flag" if flags else "Go",
        "rule": f"Need check v{figures['policy_revision']}",
        "reasons": [labels.get(flag, flag.replace("_", " ").capitalize()) for flag in flags] or ["No need check flags"],
    }


def _current_check(row: dict[str, Any], rec: dict[str, Any] | None) -> dict[str, Any] | None:
    if rec and rec["engine_figures"]["revision"] == row["source_revision"]:
        return dict(rec["engine_figures"])
    return None


def request_need_checks(db: Session, request_no: str, user_id: int) -> dict[str, list[dict[str, Any]]]:
    """Current need-check reasons for the visible demand behind each request line."""
    by_line: dict[str, list[dict[str, Any]]] = {}
    linked = db.execute(
        text("""
            select distinct d.*, l.document_line, r.engine_figures from autopilot_demand_link l
            join autopilot_demand_line d on d.id = l.demand_id join recommendation r on r.id = d.recommendation_id
            where l.document_type = 'request' and l.document_ref = :n order by d.id
        """),
        {"n": request_no},
    ).mappings()
    for raw in linked:
        row = dict(raw)
        figures = _current_check(row, row)
        if figures is not None and visible(db, row, user_id):
            by_line.setdefault(str(row["document_line"]), []).append(
                {
                    **_check_why(figures),
                    "source_kind": row["source_kind"],
                    "created_at": row["first_seen_at"].isoformat(),
                }
            )
    return by_line


def checked(db: Session, row: dict[str, Any]) -> dict[str, Any]:
    rec_id = row["recommendation_id"]
    rec = recommendations.get(db, rec_id) if rec_id else None
    figures = _current_check(row, rec)
    if figures is None or rec is None:
        raise NeedError("This revision has not been checked.")
    return {
        **figures,
        "recommendation": {**figures["recommendation"], "note": rec["ai_note"] or rec["summary"]},
        "assignee_id": _assignee(db, row["task_id"]),
        "next_action": figures["recommendation"]["next_action"],
        "why": _check_why(figures),
    }


def listing(
    db: Session, user_id: int, *, source_kind: str | None, status: str | None, after_id: int, limit: int
) -> dict[str, Any]:
    rows = db.execute(
        text("""
        select d.*, ur.status as receipt_status from autopilot_demand_line d
        left join unordered_receipt ur on d.source_kind = 'unordered_receipt' and ur.no = d.source_ref
        where d.id > :after and (cast(:kind as text) is null or d.source_kind = :kind)
          and (cast(:status as text) is null or coalesce(ur.status, d.status) = :status)
        order by d.id
    """),
        {"after": after_id, "kind": source_kind, "status": status},
    ).mappings()
    entries: list[dict[str, Any]] = []
    mode = autopilot_mode(db, business_today())
    for raw in rows:
        row = dict(raw)
        receipt_status = row.pop("receipt_status")
        if receipt_status:
            row["status"] = receipt_status
        if not visible(db, row, user_id):
            continue
        if len(entries) == limit:
            return {"entries": entries, "next_after_id": entries[-1]["id"], "autopilot_mode": mode}
        rec = recommendations.get(db, row["recommendation_id"]) if row["recommendation_id"] else None
        check = _current_check(row, rec)
        entries.append(
            {
                **row,
                "qty": str(row["qty"]),
                "revision": row["source_revision"],
                "reasons": rec["engine_figures"]["flags"] if rec else [],
                "need_why": _check_why(check) if check is not None else None,
                "links": [{**ln, "qty": str(ln["qty"])} for ln in links_of(db, [row["id"]])],
                "assignee_id": _assignee(db, row["task_id"]),
                "waiting_reason": WAITING_WHY.get(mode) if row["status"] in ("pending", "advancing") else None,
            }
        )
    return {"entries": entries, "next_after_id": None, "autopilot_mode": mode}


def _locked_group(db: Session, demand_id: int) -> list[dict[str, Any]]:
    row = _get(db, demand_id)
    return [
        dict(r)
        for r in db.execute(
            text("""
        select * from autopilot_demand_line where id = :id or intake_group_id = :grp order by id for update
    """),
            {"id": demand_id, "grp": row["intake_group_id"]},
        ).mappings()
    ]


def _set(
    db: Session,
    row: dict[str, Any],
    status: str,
    disposition: str | None,
    *,
    now: datetime,
    rec_id: int | None = None,
    task_id: int | None = None,
    actor: Actor = audit.SYSTEM,
) -> DemandDecision:
    db.execute(
        text("""
        update autopilot_demand_line set status = :status, disposition = :disposition, updated_at = :now,
            recommendation_id = coalesce(:rec, recommendation_id), task_id = :task where id = :id
    """),
        {"id": row["id"], "status": status, "disposition": disposition, "now": now, "rec": rec_id, "task": task_id},
    )
    audit.record(
        db,
        actor,
        "demand.advance",
        "autopilot_demand_line",
        row["id"],
        before={"status": row["status"]},
        after={"status": status, "disposition": disposition, "recommendation_id": rec_id, "task_id": task_id},
    )
    old_task = row["task_id"]
    if old_task and old_task != task_id and row["source_kind"] in ("erp_mrp", "erp_pr"):
        still_held = db.execute(
            text(
                "select 1 from autopilot_demand_line where task_id = :task and status in ('held', 'advancing') limit 1"
            ),
            {"task": old_task},
        ).first()
        if still_held is None:
            with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
                tasks.complete_task(task_db, old_task, None, now=now)
    return DemandDecision(row["id"], status, disposition, task_id)


def _basis(check: need_check.NeedCheck, row: dict[str, Any]) -> dict[str, Any]:
    data = check.lines[row["id"]]
    return dict(
        json.loads(
            json.dumps(
                {
                    **data,
                    "revision": row["source_revision"],
                    "policy_revision": check.policy_revision,
                    "autopilot_revision": check.autopilot_revision,
                },
                default=str,
            )
        )
    )


def _record_check(db: Session, tenant: str, row: dict[str, Any], basis: dict[str, Any]) -> int:
    prior = recommendations.get(db, row["recommendation_id"]) if row["recommendation_id"] else None
    if prior and prior["status"] == "proposed" and prior["engine_figures"]["basis_hash"] == workflows.hash_of(basis):
        return int(prior["id"])
    with Session(db.connection(), join_transaction_mode="create_savepoint") as note_db:
        note = need_check_note.explain(basis["flags"], basis["figures"], db=note_db, gateway=Gateway())
    return recommendations.record(
        db,
        capability="autopilot",
        kind="demand.need_check",
        business_key=str(row["id"]),
        summary=note["note"],
        evidence=[{"source": row["case_key"], "revision": row["source_revision"]}],
        engine_figures={**basis, "basis_hash": workflows.hash_of(basis), "recommendation": note},
        rule_versions={
            "need_check": basis["policy_revision"],
            "combining": basis["policy_revision"],
            "receiving_buffer": basis["policy_revision"],
            "autopilot": basis["autopilot_revision"],
        },
        actor=audit.SYSTEM,
        directed_by=notifications.login_of(db, tenant, row["requester"]),
    )


def _manager(db: Session, tenant: str, row: dict[str, Any]) -> int | None:
    code = db.execute(
        text("select manager_code from org_user where code = :code and active"), {"code": row["requester"]}
    ).scalar()
    login = notifications.login_of(db, tenant, code)
    if login and permissions.can(
        db, login, "request.approve", location=row["location_code"], department=row["department_code"]
    ):
        return login
    return None


def _hold(
    db: Session,
    tenant: str,
    rows: list[dict[str, Any]],
    bases: dict[int, dict[str, Any]],
    recs: dict[int, int],
    now: datetime,
    *,
    task_id: int | None = None,
) -> list[DemandDecision]:
    head = rows[0]
    assignee = _manager(db, tenant, head) if head["source_kind"] in PERSONAL else None
    if task_id is None and assignee:
        note = " ".join(need_check_note.template(bases[r["id"]]["flags"]) for r in rows if bases[r["id"]]["flags"])
        task_id = tasks.create_task(
            db,
            tenant,
            kind="demand_need_check",
            title="Review the request need",
            assignee=assignee,
            sla_hours=chasing.escalation_days(db) * chasing.calendar(db).hours_per_day,
            now=now,
            email_note=note,
            payload={"demand_ids": list(recs)},
            case_key=f"demand.need:{head['intake_group_id'] or head['id']}",
        )
    decisions = [_set(db, row, "held", "to_person", now=now, rec_id=recs[row["id"]], task_id=task_id) for row in rows]
    requester = notifications.login_of(db, tenant, head["requester"])
    if requester and (head["status"] != "held" or head["task_id"] != task_id):
        notifications.notify(
            db,
            tenant,
            requester,
            kind="demand_need_check",
            title="Your request needs review",
            body=" ".join(need_check_note.template(bases[r["id"]]["flags"]) for r in rows),
        )
    return decisions


def _source_facts(db: Session, row: dict[str, Any], now: datetime) -> dict[str, Any]:
    kind = row["source_kind"]
    facts: dict[str, Any] = {
        "source_kind": {
            "joiner_plan": "planning",
            "reorder_point": "replenishment",
        }.get(kind, kind),
        "department": row["department_code"],
        "requester": row["requester"],
    }
    entities = []
    if kind == "erp_pr":
        entities = ["erp_purchase_requests"]
    elif kind == "erp_mrp":
        if row["source_system"] == "platform":
            facts["source_kind"] = "local_mrp"
        else:
            entities = (
                ["production_plan", "production_order_line"]
                if row["case_key"].startswith("production_order:")
                else ["mrp_results"]
            )
    required = freshness.required_entities(db, entities) if entities else []
    facts["requires_erp"] = bool(required)
    if entities:
        facts["erp_entities"] = required
        facts["freshness"] = autopilot.freshness_facts(db, required, now=now)
    return facts


def _gate(
    db: Session,
    tenant: str,
    row: dict[str, Any],
    basis: dict[str, Any],
    now: datetime,
    attempt_key: str,
    *,
    reviewed: bool,
    rec_id: int,
    action: str = "request.create",
) -> Any:
    source_facts = _source_facts(db, row, now)
    stop_facts = {}
    if row["source_kind"] in ("erp_mrp", "erp_pr", "joiner_plan"):
        item_name = db.execute(text("select name from item where code = :code"), {"code": row["item_code"]}).scalar()
        stop_facts = {
            "demand_stop_document": row["source_ref"],
            "demand_stop_item": item_name or row["item_code"],
            "demand_stop_group": [row[key] for key in ("source_kind", "source_system", "source_ref", "location_code")],
        }
    candidates = [
        {
            "ref": match["request_no"],
            "version": match["approval_round"],
            "decision": "allow" if reviewed else None,
            "decision_candidate_version": match["approval_round"] if reviewed else None,
            "decision_ref": rec_id if reviewed else None,
        }
        for match in basis["figures"].get("duplicates", [])
    ]
    requester = notifications.login_of(db, tenant, row["requester"])
    owner = _manager(db, tenant, row) if row["source_kind"] in PERSONAL and requester else None
    return autopilot.may_do(
        db,
        tenant,
        action,
        row["case_key"],
        subject={
            "type": "autopilot_demand_line",
            "ref": str(row["id"]),
            "version": row["source_revision"],
            "location": row["location_code"],
        },
        facts={
            **source_facts,
            **stop_facts,
            "duplicates": candidates,
            "owners": {"duplicate": owner, "request.create": owner},
            "excluded_user_ids": [requester] if requester else [],
            "recommendation_id": rec_id,
            "rules": [{"resolved": True, "version": basis["policy_revision"], "ref": "need_check"}],
        },
        now=now,
        attempt_key=f"{attempt_key}:{row['source_revision']}:{workflows.hash_of((basis, source_facts))}",
    )


def _documents(db: Session, ids: list[int]) -> tuple[list[str], list[str]]:
    links = links_of(db, ids)
    purchases = sorted({ln["document_ref"] for ln in links if ln["document_type"] == "request"})
    material = sorted({ln["document_ref"] for ln in links if ln["document_type"] == "material_request"})
    return purchases, material


def _progress(
    db: Session,
    tenant: str,
    rows: list[dict[str, Any]],
    bases: dict[int, dict[str, Any]],
    recs: dict[int, int],
    now: datetime,
    attempt_key: str,
    *,
    reviewed: bool,
) -> list[DemandDecision]:
    if not _admit_group(db, tenant, rows, bases, recs, now, attempt_key, reviewed=reviewed):
        current = [_get(db, r["id"]) for r in rows]
        return [DemandDecision(r["id"], r["status"], r["disposition"], r["task_id"]) for r in current]
    from p2p.requests import material  # noqa: PLC0415 - material projects its decisions here

    _, mr_nos = _documents(db, list(recs))
    if mr_nos:
        material._reserve_and_buy(  # noqa: SLF001 - same allocation path as a confirmed stock check
            db,
            tenant=tenant,
            demand_mrs=set(mr_nos),
            today=now.astimezone(IST).date(),
            submit=False,
        )
    return _finish_group(db, tenant, rows, bases, recs, now, attempt_key)


def _admit_group(
    db: Session,
    tenant: str,
    rows: list[dict[str, Any]],
    bases: dict[int, dict[str, Any]],
    recs: dict[int, int],
    now: datetime,
    attempt_key: str,
    *,
    reviewed: bool,
) -> bool:
    for row in rows:
        decision = _gate(db, tenant, row, bases[row["id"]], now, attempt_key, reviewed=reviewed, rec_id=recs[row["id"]])
        if not decision.allowed:
            if decision.outcome == "external" and row["source_kind"] not in PERSONAL:
                _set(db, row, "observed", "to_person", now=now, rec_id=recs[row["id"]])
            else:
                _hold(db, tenant, rows, bases, recs, now, task_id=decision.task_id)
            return False
    if not reviewed and any(b["flags"] for b in bases.values()) and rows[0]["source_kind"] in PERSONAL:
        _hold(db, tenant, rows, bases, recs, now)
        return False
    allocated = {ln["demand_id"] for ln in links_of(db, list(recs)) if ln["document_type"] == "material_request"}
    for row in rows:
        if row["id"] in allocated:
            decision = _gate(
                db,
                tenant,
                row,
                bases[row["id"]],
                now,
                attempt_key,
                reviewed=reviewed,
                rec_id=recs[row["id"]],
                action="stock_check.confirm",
            )
            if not decision.allowed:
                _hold(db, tenant, rows, bases, recs, now, task_id=decision.task_id)
                return False
    for row in rows:
        _set(db, row, "advancing", None, now=now, rec_id=recs[row["id"]], task_id=row["task_id"])
    return True


def _finish_group(
    db: Session,
    tenant: str,
    rows: list[dict[str, Any]],
    bases: dict[int, dict[str, Any]],
    recs: dict[int, int],
    now: datetime,
    attempt_key: str,
) -> list[DemandDecision]:
    ids = list(recs)
    for row in rows:
        if row["source_kind"] in ("erp_pr", "erp_mrp", "joiner_plan"):
            _make_direct_request(db, row, now.astimezone(IST).date())
    pr_nos, _ = _documents(db, ids)
    for no in pr_nos:
        stopped = workflow.submit_autopilot(
            db,
            tenant,
            no,
            now=now,
            attempt_key=attempt_key,
            source_facts={
                **_source_facts(db, rows[0], now),
                "duplicates": [],
                "recommendation_id": recs[rows[0]["id"]],
            },
        )
        if stopped is not None:
            return _hold(db, tenant, rows, bases, recs, now, task_id=stopped.task_id)
    task_ids = {r["task_id"] for r in rows if r["task_id"] and r["source_kind"] not in ("erp_mrp", "erp_pr")}
    for task_id in task_ids:
        tasks.complete_task(db, task_id, None, now=now)
    buying = {ln["demand_id"] for ln in links_of(db, ids) if ln["document_type"] == "request" and ln["qty"] > 0}
    return [
        _set(
            db,
            row,
            "submitted",
            "automatic_request" if row["id"] in buying else "reserve_stock",
            now=now,
            rec_id=recs[row["id"]],
        )
        for row in rows
    ]


def advance(
    db: Session, tenant: str, demand_ids: list[int], *, now: datetime, attempt_key: str
) -> list[DemandDecision]:
    need_check.require_tenant(db, tenant)
    results: list[DemandDecision] = []
    visited: set[int] = set()
    ids_by_need = (
        db.execute(
            text("select id from autopilot_demand_line where id = any(:ids) order by need_by, id"), {"ids": demand_ids}
        )
        .scalars()
        .all()
    )
    if set(ids_by_need) != set(demand_ids):
        raise NeedError("Demand line not found.", 404)
    for demand_id in ids_by_need:
        if demand_id in visited:
            continue
        rows = _locked_group(db, demand_id)
        ids = [r["id"] for r in rows]
        visited.update(ids)
        if all(r["status"] in ("submitted", "declined", "cancelled", "observed", "withdrawn") for r in rows):
            results.extend(DemandDecision(r["id"], r["status"], r["disposition"], r["task_id"]) for r in rows)
            continue
        check = need_check.evaluate(db, tenant, ids, now=now)
        bases = {r["id"]: _basis(check, r) for r in rows}
        recs = {r["id"]: _record_check(db, tenant, r, bases[r["id"]]) for r in rows}
        results.extend(_progress(db, tenant, rows, bases, recs, now, attempt_key, reviewed=False))
        autopilot_feedback.demand(db, tenant, {r["id"]: (r["status"], r["disposition"], r["task_id"]) for r in rows})
    return results


INCOMPLETE = "needs complete evidence"  # how the Autopilot gate words a check whose facts are missing


def held_reason(db: Session, rows: list[dict[str, Any]]) -> str:
    """Why demand lines are held, in words: the Autopilot stop on the held task, else the need check's own sentence."""
    from p2p.agents.autopilot_activity import _stop_reason  # noqa: PLC0415, SLF001 - the one wording of a stop

    stop = (
        db.execute(
            text("select * from autopilot_log where task_id = :t and decision = 'stop' order by id desc limit 1"),
            {"t": rows[0]["task_id"]},
        )
        .mappings()
        .first()
    )
    if stop:
        said = str(stop["reason_text"] or "")
        if said.endswith(INCOMPLETE):  # a check with nothing to go on is not a check that failed
            return f"{said.removesuffix(INCOMPLETE)}could not be checked: a price, an account or a budget is missing."
        return _stop_reason(dict(stop))
    found = (recommendations.get(db, r["recommendation_id"]) for r in rows if r["recommendation_id"])
    notes = sorted({rec["summary"] for rec in found if rec})
    return " ".join(notes) or "It needs a person to review it."


# once the need has its purchase request, that request (submitted by its requester) is what waits, not the need
UNBOUGHT = "not exists (select 1 from autopilot_demand_link k where k.demand_id = d.id and k.document_type = 'request')"


def person_reviews(db: Session) -> list[dict[str, Any]]:
    """The typed needs a person must allow or decline (`decide`), one per request: its open task, why, what it repeats."""
    groups: dict[str, dict[str, Any]] = {}
    for raw in db.execute(
        text(f"""
            select d.id, d.source_ref, d.source_revision, d.intake_group_id, t.id as task_id, t.assignee, t.created_at,
                t.case_key, r.engine_figures from autopilot_demand_line d
            join task t on t.id = d.task_id and t.status in ('open', 'overdue')
            left join recommendation r on r.id = d.recommendation_id
            where d.status = 'held' and d.source_kind = any(:personal) and {UNBOUGHT} order by d.id
        """),  # noqa: S608 - fixed clause
        {"personal": list(PERSONAL)},
    ).mappings():
        figures = raw["engine_figures"] or {}
        group = groups.setdefault(str(raw["intake_group_id"] or raw["id"]), {**raw, "flags": [], "repeats": []})
        group["flags"] += [f for f in figures.get("flags", []) if f not in group["flags"]]
        found = [m["request_no"] for m in (figures.get("figures") or {}).get("duplicates", [])]
        group["repeats"] += [no for no in dict.fromkeys(found) if no not in group["repeats"]]
    return list(groups.values())


def review_state(db: Session, mr_nos: list[str]) -> dict[str, dict[str, str | None]]:
    """For material needs held for a person or declined by one: which, and who decides."""
    rows = db.execute(
        text(f"""
            select distinct on (d.source_ref) d.source_ref, d.status, t.assignee from autopilot_demand_line d
            left join task t on t.id = d.task_id
            where d.source_ref = any(:nos) and d.source_kind = any(:personal) and d.status in ('held', 'declined')
                and {UNBOUGHT}
            order by d.source_ref, d.id
        """),  # noqa: S608 - fixed clause
        {"nos": mr_nos, "personal": list(PERSONAL)},
    ).mappings()
    return {r["source_ref"]: {"state": r["status"], "decider": _person_name(db, r["assignee"])} for r in rows}


def request_hold(db: Session, request_no: str) -> str | None:
    """The reason a draft request's demand is held for a person, or None when nothing holds it."""
    held = [
        dict(r)
        for r in db.execute(
            text("""
                select distinct d.* from autopilot_demand_link l join autopilot_demand_line d on d.id = l.demand_id
                where l.document_type = 'request' and l.document_ref = :n and d.status = 'held' order by d.id
            """),
            {"n": request_no},
        ).mappings()
    ]
    return held_reason(db, held) if held else None


def _response(db: Session, results: list[DemandDecision]) -> dict[str, Any]:
    ids = [r.demand_id for r in results]
    pr_nos, mr_nos = _documents(db, ids)
    actors = workflow.approval_actors(db, pr_nos) if pr_nos else {}
    distinct = set(actors.values())
    status = results[0].status
    return {
        "status": status,
        **({"reason": held_reason(db, [_get(db, i) for i in ids])} if status == "held" else {}),
        "demand_ids": ids,
        "request_nos": pr_nos,
        "material_request_nos": mr_nos,
        "task_id": results[0].task_id,
        "approved_by": next(iter(distinct)) if len(distinct) == 1 else None,
        "request_approvals": actors,
    }


def submit_group(
    db: Session, tenant: str, demand_id: int, user_id: int, revision: int | None, *, now: datetime
) -> dict[str, Any]:
    need_check.require_tenant(db, tenant)
    rows = _locked_group(db, demand_id)
    for row in rows:
        if (
            row["source_kind"] not in PERSONAL
            or not row["requester"]
            or row["requester"] != workflow.org_code_of(db, user_id)
            or not permissions.can(
                db, user_id, "request.submit", location=row["location_code"], department=row["department_code"]
            )
        ):
            raise NeedError("Only the scoped requester can submit this group.", 403)
        if row["id"] == demand_id and revision is not None and revision != row["source_revision"]:
            raise NeedError("The demand revision has changed.")
    results = advance(db, tenant, [demand_id], now=now, attempt_key="submit")
    response = _response(db, results)
    db.commit()
    return response


def decide(
    db: Session, tenant: str, demand_id: int, user_id: int, *, revision: int, accepted: bool, reason: str, now: datetime
) -> dict[str, Any]:
    need_check.require_tenant(db, tenant)
    why = reason.strip()
    if not why:
        raise NeedError("A reason is required.", 422)
    rows = _locked_group(db, demand_id)
    chosen = next(r for r in rows if r["id"] == demand_id)
    head = rows[0]
    assignee = _assignee(db, head["task_id"])
    if head["source_kind"] in PERSONAL:
        owner = _manager(db, tenant, head)
        is_deputy = False
        if owner:
            manager = workflow.org_code_of(db, owner)
            if manager:
                is_deputy = deputies.acting_for(
                    db, tenant, user_id, manager, deputies.APPROVALS, on=now.astimezone(IST).date()
                )
        eligible = (user_id == owner and user_id == assignee) or is_deputy
    else:
        eligible = (
            head["source_kind"] == "erp_pr"
            and user_id == assignee
            and permissions.can(
                db, user_id, "po.create", location=head["location_code"], department=head["department_code"]
            )
        )
    if not eligible or workflow.org_code_of(db, user_id) == head["requester"] and head["requester"]:
        raise NeedError(
            f"This demand decision belongs to {_person_name(db, assignee) or 'the assigned reviewer'}.", 403
        )
    if chosen["source_revision"] != revision or chosen["status"] != "held":
        raise NeedError("The demand revision or state has changed.")
    ids = [r["id"] for r in rows]
    check = need_check.evaluate(db, tenant, ids, now=now)
    bases = {r["id"]: _basis(check, r) for r in rows}
    recs = {r["id"]: _record_check(db, tenant, r, bases[r["id"]]) for r in rows}
    if any(recs[r["id"]] != r["recommendation_id"] for r in rows):
        _hold(db, tenant, rows, bases, recs, now, task_id=head["task_id"])
        db.commit()
        raise NeedError("The figures have changed. Review the latest need check.")
    if accepted and any("clarification" in bases[r["id"]]["flags"] for r in rows):
        raise NeedError("Resolve the unidentified item before confirming.")
    for rec in recs.values():
        recommendations.decide(db, rec, user_id, accepted=accepted, note=why)
    if accepted:
        results = _progress(db, tenant, rows, bases, recs, now, f"review:{recs[demand_id]}", reviewed=True)
    else:
        if head["task_id"]:
            tasks.complete_task(db, head["task_id"], user_id, now=now)
        results = [_set(db, r, "declined", "to_person", now=now, actor=user(user_id)) for r in rows]
    response = _response(db, results)
    db.commit()
    return {
        "status": response["status"],
        "disposition": results[0].disposition,
        "request_nos": response["request_nos"],
        "task_id": response["task_id"],
        "approved_by": response["approved_by"],
        "request_approvals": response["request_approvals"],
    }


def _make_direct_request(db: Session, row: dict[str, Any], today: date) -> None:
    if _documents(db, [row["id"]]) != ([], []):
        return
    item = drafts.item_info(db, [row["item_code"]])[row["item_code"]]
    attributes = db.scalar(text("select attributes from item where code = :item"), {"item": item["code"]})
    unit, base_unit = row["uom"], item["base_uom"]
    qty = quantities.round_up(
        Decimal(row["qty"]), quantities.whole_numbers_only(unit, attributes if unit == base_unit else None)
    )
    base = need_check.base_quantity(db, item, unit, qty)
    rounded_base = quantities.round_up(base, quantities.whole_numbers_only(base_unit, attributes))
    if rounded_base != base:
        qty, unit, base = rounded_base, base_unit, rounded_base
    if not 0 < base < quantities.STORED_QTY_LIMIT or qty >= quantities.STORED_QTY_LIMIT:
        raise NeedError(f"Enter a quantity within the stock limits for {item['code']}.")
    quote = estimates.for_item(db, item["code"], unit, qty, today, item["standard_price"], row["location_code"])
    if quote is None or quote.price <= 0:
        raise NeedError("The item needs a usable estimate.")
    dept = row["department_code"] or drafts.planning_department(db)
    line = drafts.DraftLine(
        item["code"],
        item["name"],
        qty,
        unit,
        base,
        quote.price,
        round_money(qty * quote.price),
        row["need_by"],
        item["gl"],
        "Imported demand",
        category_code=item["category_code"],
        est_source=quote.source,
        cost_centre_code=drafts.cost_centre(db, dept, row["location_code"]),
    )
    request = drafts.DraftRequest(
        row["location_code"],
        item["category_code"],
        "normal",
        [line],
        department=dept,
        owner_code=drafts.department_head(db, dept),
    )
    no = drafts.write(
        db, audit.SYSTEM, request, as_of=today, source_ref=row["case_key"], justification="Imported demand"
    )
    link(db, audit.SYSTEM, row["id"], "request", no, "1", "request", base)


def project_requirements(db: Session, actor: Actor) -> None:
    """Project connector and planning domain rows, including requirements with no material request."""
    rows = (
        db.execute(
            text("""
        select q.*, m.mr_no, m.line_no, m.reserved_qty,
               nullif(split_part(i.source, 'ERP:', 2), '') as import_system,
               to_jsonb(q)->>'source_system' as external_system, to_jsonb(q)->>'origin_ref' as origin_ref,
               to_jsonb(q)->>'origin_line' as origin_line
        from material_requirement q join demand_import i on i.id = q.import_id
        left join material_request_line m on m.requirement_id = q.id
        where q.source_kind in ('production_order', 'mrp', 'joiner', 'erp_pr')
          and (q.status in ('open', 'raised') or exists (
              select 1 from autopilot_demand_link l
              where l.document_type = 'requirement' and l.document_ref = cast(q.id as text)
          ))
        order by q.id
    """)
        )
        .mappings()
        .all()
    )
    latest: dict[tuple[str, str, str, str], Any] = {}
    for row in rows:
        source = row["source_kind"]
        kind = {"erp_pr": "erp_pr", "joiner": "joiner_plan"}.get(source, "erp_mrp")
        system = row["external_system"] or row["import_system"] or ("platform" if row["mrp_run_id"] else "erp")
        ref = row["origin_ref"] or (f"local:{row['location_code']}" if row["mrp_run_id"] else row["source_doc_no"])
        line = row["origin_line"] or row["line_key"]
        latest[(kind, system, ref, line)] = row
    for (kind, system, ref, line), row in latest.items():
        origin_kind = {"production_order": "production_order", "mrp": "mrp_result"}.get(row["source_kind"], kind)
        demand_id = record(
            db,
            actor,
            kind=kind,
            system=system,
            ref=ref,
            line=line,
            item=row["item_code"],
            uom=row["unit"],
            qty=row["qty"],
            need_by=row["need_by"],
            location=row["location_code"],
            department=row["department_code"],
            status="cancelled" if row["status"] == "cancelled" else "pending",
            case_key=f"{origin_kind}:{ref}:{line}",
        )
        link(db, actor, demand_id, "requirement", str(row["id"]), "1", "origin", row["base_qty"])
        if row["mr_no"]:
            link(db, actor, demand_id, "material_request", row["mr_no"], str(row["line_no"]), "origin", row["base_qty"])
            if row["reserved_qty"]:
                link(
                    db,
                    actor,
                    demand_id,
                    "material_request",
                    row["mr_no"],
                    str(row["line_no"]),
                    "reservation",
                    row["reserved_qty"],
                )


def record_material_cover(db: Session, actor: Actor, mr_line_id: int) -> None:
    row = db.execute(
        text("""
        select m.mr_no, m.line_no, m.reserved_qty, l.demand_id from material_request_line m
        join material_request h on h.no = m.mr_no
        join autopilot_demand_link l on l.document_type = 'material_request' and l.document_ref = m.mr_no
          and l.document_line = cast(m.line_no as text) and l.role = 'origin'
        join autopilot_demand_line d on d.id = l.demand_id
        where m.id = :id and (
            exists (
                select 1 from autopilot_demand_link origin where origin.demand_id = d.id
                  and origin.document_type = 'requirement' and origin.role = 'origin'
                  and origin.document_ref = cast(m.requirement_id as text)
            )
            or (d.source_kind in ('manual', 'plain_words') and d.first_seen_at >= h.created_at)
        )
    """),
        {"id": mr_line_id},
    ).first()
    if row is None:
        return
    link(db, actor, row.demand_id, "material_request", row.mr_no, str(row.line_no), "reservation", row.reserved_qty)
    purchases = db.execute(
        text("""
        select b.request_no, b.request_line_no, b.qty from material_request_buy b where b.mr_line_id = :id
    """),
        {"id": mr_line_id},
    ).all()
    for no, line_no, qty in purchases:
        link(db, actor, row.demand_id, "request", no, str(line_no), "request", qty)


def process_planning(
    db: Session,
    tenant: str,
    *,
    now: datetime,
    places: list[tuple[str, str]] | None = None,
    location: str | None = None,
    import_id: int | None = None,
    source_system: str | None = None,
) -> list[str]:
    if not is_enabled(db, now.astimezone(IST).date()):
        if source_system is not None:
            project_requirements(db, audit.SYSTEM)
            db.commit()
        return []
    from p2p.requests import material  # noqa: PLC0415 - the store check invokes this planner

    if import_id is None:  # file uploads already made the material requests
        material.make_requests(db, today=now.astimezone(IST).date())
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    rows = db.execute(
        text("""
        select d.id, d.item_code, d.location_code from autopilot_demand_line d
        where d.source_kind in ('erp_mrp', 'erp_pr', 'joiner_plan')
          and ((d.status in ('pending', 'advancing')
          and (cast(:system as text) is null or d.source_system = :system)
          and (cast(:import_id as bigint) is null or exists (
              select 1 from autopilot_demand_link l
              join material_requirement q on cast(q.id as text) = l.document_ref
              where l.demand_id = d.id and l.document_type = 'requirement' and l.role = 'origin'
                and (q.import_id = :import_id or exists (
                    select 1 from demand_change c
                    where c.import_id = :import_id and (
                        c.requirement_id = q.id
                        or (c.doc_no = q.source_doc_no and (
                            (c.kind = 'production_order' and q.source_kind = 'production_order')
                            or (c.kind = 'joiner_plan' and q.source_kind = 'joiner')
                        ))
                    )
                ))
          ))) or (d.status = 'held' and (
             select l.reason_code from autopilot_log l where l.subject_type = 'autopilot_demand_line'
               and l.subject_ref = cast(d.id as text) and l.phase = 'decision' order by l.id desc limit 1
          ) = 'stale_data'))
        order by d.need_by, d.id
    """),
        {"import_id": import_id, "system": source_system},
    ).all()
    ids = [
        r.id
        for r in rows
        if (places is None or (r.item_code, r.location_code) in places)
        and (location is None or location == r.location_code)
    ]
    if not ids:
        db.commit()
        return []
    check = need_check.evaluate(db, tenant, ids, now=now)
    before: dict[int, autopilot_feedback.DemandState] = {}
    admitted: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for demand_id in ids:
        row = _locked_group(db, demand_id)[0]
        if row["status"] not in ("pending", "advancing", "held"):
            continue
        before[demand_id] = row["status"], row["disposition"], row["task_id"]
        basis = _basis(check, row)
        rec_id = _record_check(db, tenant, row, basis)
        if _admit_group(db, tenant, [row], {demand_id: basis}, {demand_id: rec_id}, now, "planning", reviewed=False):
            admitted.append((row, basis, rec_id))
    _, material_nos = _documents(db, [r["id"] for r, _, _ in admitted])
    if material_nos:
        material._reserve_and_buy(  # noqa: SLF001 - one pass preserves allocation order and combines draft lines
            db,
            tenant=tenant,
            today=now.astimezone(IST).date(),
            demand_mrs=set(material_nos),
            submit=False,
        )
    for row, basis, rec_id in admitted:
        _finish_group(db, tenant, [row], {row["id"]: basis}, {row["id"]: rec_id}, now, "planning")
    autopilot_feedback.demand(db, tenant, before)
    db.commit()
    return material_nos


def resume_waiting(db: Session, tenant: str, *, now: datetime) -> list[str]:
    """Plan the demand that waited because Autopilot was off (or not yet set up) and propose its store checks, as an
    import does. Called when the policy is published as enabled; a demo company is made with its demand waiting."""
    from p2p.requests import material  # noqa: PLC0415 - the store check invokes this planner

    resumed = process_planning(db, tenant, now=now)
    if resumed:
        material.store_check(db, audit.SYSTEM, tenant=tenant, mr_nos=resumed, trigger="import", skip_pending=True)
    return resumed


def autopilot_mode(db: Session, on: date) -> str:
    """off, trial or on: what the demand screens say about why a line may be waiting."""
    policy = autopilot_policy.policy_in_force(db, on)
    return "off" if not policy.enabled or autonomy.switch_is_on(db) else "trial" if policy.trial_mode else "on"


WAITING_WHY = {
    "off": "Autopilot is off: this demand waits and is planned when Autopilot is switched on.",
    "trial": "Autopilot is in trial: it decides nothing yet, so this demand waits for a person.",
}


def store_holds(db: Session, user_id: int, *, location: str | None = None) -> list[dict[str, Any]]:
    """The open material request lines a storekeeper cannot check while Autopilot holds them."""
    rows = db.execute(
        text("""
        select distinct m.no, m.order_no, ml.id, ml.location_code, coalesce(i.name, ml.item_code) as item,
               coalesce(t.case_key, d.case_key) as case_key, d.department_code,
               stop.reason_code, stop.reason, stop.evidence->>'owner_role' as role, u.display_name as owner
        from material_request_line ml join material_request m on m.no = ml.mr_no
        join autopilot_demand_link dl on dl.document_type = 'material_request' and dl.document_ref = m.no
          and dl.document_line = cast(ml.line_no as text) and dl.role = 'origin'
        join autopilot_demand_line d on d.id = dl.demand_id and d.status = 'held'
        left join lateral (
            select l.reason_code, coalesce(failed.entry->>'detail', l.reason_text) as reason, l.evidence
            from autopilot_log l
            left join lateral (
                select entry from jsonb_array_elements(l.checks) with ordinality c(entry, ordinal)
                where entry->>'status' = 'fail' and entry->>'code' = l.reason_code order by ordinal limit 1
            ) failed on true
            where l.phase in ('decision', 'held') and l.decision = 'stop'
              and l.task_id is not distinct from d.task_id
              and ((l.subject_type = 'autopilot_demand_line' and l.subject_ref = d.id::text)
                   or (l.subject_type = 'request' and l.task_id is not null))
            order by l.id desc limit 1
        ) stop on true
        left join task t on t.id = d.task_id left join user_profile u on u.user_id = t.assignee
        left join item i on i.code = ml.item_code
        where m.status = 'open' and ml.status = 'open' and ml.issued_qty < ml.need_qty
          and (cast(:location as text) is null or ml.location_code = :location)
          and (exists (
              select 1 from autopilot_demand_link origin where origin.demand_id = d.id
                and origin.document_type = 'requirement' and origin.role = 'origin'
                and origin.document_ref = cast(ml.requirement_id as text)
          ) or (d.source_kind in ('manual', 'plain_words') and d.first_seen_at >= m.created_at))
        order by m.order_no, ml.id
    """),
        {"location": location},
    ).mappings()
    holds: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        if not permissions.can(
            db, user_id, "material.manage", location=row["location_code"], department=row["department_code"]
        ):
            continue
        stale = row["reason_code"] == "stale_data"
        reason = autopilot.STALE_ERP_REASON if stale else row["reason"] or "Needs review"
        role = (row["role"] or "planner").capitalize() if stale else "Owner"
        key = (row["no"], reason, role, row["owner"])
        hold = holds.setdefault(
            key,
            {
                "order_no": row["order_no"],
                "reason": reason,
                "owner": row["owner"],
                "role": role,
                "case_key": row["case_key"],
                "next_step": autopilot.STALE_ERP_NEXT if stale else None,
                "items": {},
            },
        )
        hold["items"][row["id"]] = row["item"]
    for hold in holds.values():
        hold["items"] = list(hold["items"].values())
        line_count = hold["line_count"] = len(hold["items"])
        lines = count(line_count, "line")
        verb = "is" if line_count == 1 else "are"
        owner = hold["owner"] or "Unassigned"
        reason = hold["reason"].rstrip(".")
        hold["message"] = (
            f"{lines} of {hold['order_no']} {verb} held by an automated action: {reason}. {hold['role']}: {owner}."
        )
    return list(holds.values())


def is_enabled(db: Session, on: date) -> bool:
    """The effective policy opts the company into automatic demand processing."""
    return autopilot_policy.policy_in_force(db, on).enabled


def manages_intake(db: Session, demand_id: int, on: date) -> bool:
    """Keep in-progress need decisions under review when the company switches Autopilot off."""
    if is_enabled(db, on):
        return True
    return (
        db.execute(
            text("""
            select recommendation_id is not null from autopilot_demand_line where id = :id
        """),
            {"id": demand_id},
        ).scalar_one()
        is True
    )


def reorder_episodes(db: Session, *, location: str | None) -> dict[tuple[str, str], dict[str, Any]]:
    rows = db.execute(
        text("""
        select distinct on (item_code, location_code) * from autopilot_demand_line
        where source_kind = 'reorder_point' and (cast(:loc as text) is null or location_code = :loc)
        order by item_code, location_code, id desc
    """),
        {"loc": location},
    ).mappings()
    return {(r["item_code"], r["location_code"]): dict(r) for r in rows}


def close_reorder(db: Session, actor: Actor, row: dict[str, Any], *, now: datetime) -> None:
    if row["status"] != "closed":
        _set(db, row, "closed", row["disposition"], now=now, actor=actor)
        row["status"] = "closed"


def admit_replenishment(db: Session, tenant: str, demand_id: int, *, now: datetime) -> bool:
    row = _locked_group(db, demand_id)[0]
    if row["status"] == "submitted" and _documents(db, [demand_id])[0]:
        return False
    check = need_check.evaluate(db, tenant, [demand_id], now=now)
    basis = _basis(check, row)
    rec_id = _record_check(db, tenant, row, basis)
    decision = _gate(db, tenant, row, basis, now, "reorder", reviewed=False, rec_id=rec_id)
    if not decision.allowed:
        _hold(db, tenant, [row], {demand_id: basis}, {demand_id: rec_id}, now, task_id=decision.task_id)
        return False
    _set(db, row, "advancing", None, now=now, rec_id=rec_id)
    return True


def finish_replenishment(db: Session, tenant: str, ids: list[int], *, now: datetime, submit: bool) -> None:
    blocked: dict[str, int | None] = {}
    if submit:
        for no in _documents(db, ids)[0]:
            decision = workflow.submit_autopilot(
                db,
                tenant,
                no,
                now=now,
                attempt_key="reorder",
                source_facts={"source_kind": "replenishment"},
            )
            if decision is not None:
                blocked[no] = decision.task_id
    for demand_id in ids:
        row = _get(db, demand_id)
        stops = [blocked[no] for no in _documents(db, [demand_id])[0] if no in blocked]
        _set(
            db,
            row,
            "held" if stops else "submitted",
            "to_person" if stops else "automatic_request",
            now=now,
            task_id=stops[0] if stops else None,
        )
    db.commit()


def pending_plain_words(db: Session, user_id: int) -> int | None:
    row = db.execute(
        text("""
        select id from autopilot_demand_line where requester = :person and source_kind = 'plain_words'
          and status = 'pending' order by id desc limit 1
    """),
        {"person": workflow.org_code_of(db, user_id)},
    ).scalar()
    return int(row) if row is not None else None


def intake_documents(db: Session, requester: str, intake_ref: str) -> tuple[list[str], list[str]] | None:
    ids = list(
        db.execute(
            text("""
        select id from autopilot_demand_line
        where source_kind = 'plain_words' and source_system = 'platform' and source_ref = :ref
          and requester = :requester
    """),
            {"ref": intake_ref, "requester": requester},
        ).scalars()
    )
    return _documents(db, ids) if ids else None


def withdraw_held(db: Session, tenant: str, demand_id: int, user_id: int, *, now: datetime) -> bool:
    need_check.require_tenant(db, tenant)
    rows = _locked_group(db, demand_id)
    if any(row["status"] != "held" for row in rows):
        return False
    requester = workflow.org_code_of(db, user_id)
    if not requester or any(
        row["requester"] != requester
        or not permissions.can(
            db, user_id, "request.submit", location=row["location_code"], department=row["department_code"]
        )
        for row in rows
    ):
        raise permissions.Refused(
            "Only the requester with access to this place and department can withdraw this group.", "request.submit"
        )
    from p2p.requests import material  # noqa: PLC0415 - cancel through the domain workflow

    requests, material_requests = _documents(db, [r["id"] for r in rows])
    why = "Withdrawn by the requester while waiting for the need decision."
    for no in requests:
        lifecycle.cancel(db, tenant, no, user_id, why)
    for no in material_requests:
        material.cancel(db, user_id, no, why, tenant=tenant)
    for task_id in {row["task_id"] for row in rows if row["task_id"]}:
        tasks.cancel_task(db, task_id, user_id, reason=why)
    for row in rows:
        if row["recommendation_id"]:
            recommendations.withdraw(db, row["recommendation_id"], why)
        _set(db, row, "withdrawn", "to_person", now=now, actor=user(user_id))
    db.commit()
    return True
