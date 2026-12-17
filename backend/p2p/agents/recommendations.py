"""The recommendation record (task 11a.3, D39 rule 7): what an agent recommended, on what, and who confirmed it.

One row per recommendation: the capability and kind, the business key, the agent's words, the evidence (tool results,
documents, mails), the engine's figures it was given and their hash, the rule versions, the run and workflow, the
proposal a person decides, who directed the agent (the maker, C1) and who confirmed it. The evidence never changes once
written (a database trigger). A newer recommendation of the same kind and key supersedes an open one.

Before a person's confirmation runs, the figures are worked out again (platform/workflows.py): changed figures make the
recommendation stale and ask for a fresh one, and the confirmation does not run. Whoever directed the agent never
confirms its recommendation.
"""

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.platform import audit, permissions, workflows
from p2p.platform.routing import TenantContext
from p2p.platform.sod import Actor

KEY = "_recommendation_id"  # in a proposal's payload: the recommendation it was made from (executors drop `_` keys)
CARD_REVISION = "_card_revision"


class RecommendationError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def record(
    db: Session,
    *,
    capability: str,
    kind: str,
    business_key: str,
    summary: str,
    evidence: list[dict[str, Any]],
    engine_figures: dict[str, Any],
    actor: Actor,
    rule_versions: dict[str, Any] | None = None,
    run_id: int | None = None,
    workflow_id: int | None = None,
    event_id: int | None = None,
    directed_by: int | None = None,
) -> int:
    """Keep a recommendation; an open one of the same kind and key is superseded by it. Does not commit."""
    if not summary.strip():
        raise ValueError("a recommendation needs the agent's words")
    if not evidence:
        raise ValueError("a recommendation needs its evidence")
    if not engine_figures:
        raise ValueError("a recommendation needs the engine's figures it was based on")
    figures = json.loads(json.dumps(engine_figures, default=str))
    basis_hash = workflows.hash_of(figures)
    rules = json.loads(json.dumps(rule_versions or {}, default=str))
    identity = {"k": kind, "b": business_key}
    db.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": json.dumps(["recommendation", kind, business_key])},
    )
    previous = db.execute(
        text(
            "select engine_figures, rule_versions from recommendation "
            "where kind = :k and business_key = :b order by id desc limit 1"
        ),
        identity,
    ).first()
    revision = int(figures.get("revision", 1))
    if previous is not None:
        prior_figures = dict(previous.engine_figures)
        revision = int(prior_figures.pop(CARD_REVISION, prior_figures.get("revision", 1)))
        if workflows.hash_of(prior_figures) != basis_hash or previous.rule_versions != rules:
            revision += 1
    if revision != figures.get("revision", 1):
        # Some producers already use "revision" as a field of their domain basis.
        figures[CARD_REVISION] = revision
    rec_id = int(
        db.execute(
            text(
                "insert into recommendation (capability, kind, business_key, workflow_id, run_id, event_id, summary, "
                "evidence, engine_figures, rule_versions, basis_hash, created_by, directed_by) values (:c, :k, :b, :w, "
                ":r, :e, :s, cast(:ev as jsonb), cast(:f as jsonb), cast(:rv as jsonb), :h, :by, :d) returning id"
            ),
            {
                "c": capability, "k": kind, "b": business_key, "w": workflow_id, "r": run_id, "e": event_id,
                "s": summary, "ev": json.dumps(evidence, default=str), "f": json.dumps(figures),
                "rv": json.dumps(rules), "h": basis_hash, "by": f"{actor.kind}:{actor.id}",
                "d": directed_by,
            },
        ).scalar_one()
    )  # fmt: skip
    older = db.execute(
        text(
            "update recommendation set status = 'superseded', superseded_by = :n "
            "where kind = :k and business_key = :b and status = 'proposed' and id <> :n returning id"
        ),
        {"n": rec_id, "k": kind, "b": business_key},
    ).scalars()
    audit.record(
        db, actor, "recommendation.record", "recommendation", rec_id,
        after={"capability": capability, "kind": kind, "key": business_key, "basis_hash": basis_hash, "revision": revision,
               "supersedes": list(older)},
        rule_version=json.dumps(rule_versions, sort_keys=True, default=str) if rule_versions else None,
    )  # fmt: skip
    return rec_id


def get(db: Session, rec_id: int, *, lock: bool = False) -> dict[str, Any] | None:
    row = (
        db.execute(
            text("select * from recommendation where id = :i" + (" for update" if lock else "")),  # noqa: S608 - fixed text
            {"i": rec_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def link_proposal(db: Session, rec_id: int, proposal_id: int) -> None:
    db.execute(text("update recommendation set proposal_id = :p where id = :i"), {"p": proposal_id, "i": rec_id})
    audit.record(db, audit.SYSTEM, "recommendation.link", "recommendation", rec_id, after={"proposal": proposal_id})


def applied(db: Session, rec_id: int, result_ref: str) -> None:
    _set(db, rec_id, "accepted", "recommendation.apply", audit.SYSTEM, decided_at=_now(db), decision_note=result_ref)


def _set(db: Session, rec_id: int, status: str, action: str, actor: Actor, **cols: Any) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    db.execute(
        text(f"update recommendation set status = :s{', ' + sets if sets else ''} where id = :i"),  # noqa: S608 - fixed column names
        {"s": status, "i": rec_id, **cols},
    )
    audit.record(db, actor, action, "recommendation", rec_id, after={"status": status, **cols})


def decide(db: Session, rec_id: int, user_id: int, *, accepted: bool, note: str | None = None) -> None:
    """A person confirms or turns down a recommendation. The person who directed the agent may turn it down, never
    confirm it. Does not commit."""
    rec = get(db, rec_id, lock=True)
    if rec is None:
        raise RecommendationError(f"recommendation {rec_id} not found", 404)
    if rec["status"] != "proposed":
        raise RecommendationError(f"recommendation {rec_id} is {rec['status']} and cannot be decided")
    if accepted and rec["directed_by"] is not None and int(rec["directed_by"]) == user_id:
        raise permissions.PermissionDenied("whoever directed the agent cannot confirm what it recommends (C1)")
    _set(
        db, rec_id, "accepted" if accepted else "rejected",
        "recommendation.accept" if accepted else "recommendation.reject", Actor("user", str(user_id)),
        decided_by=user_id, decided_at=_now(db), decision_note=note,
    )  # fmt: skip


def _now(db: Session) -> Any:
    return db.execute(text("select now()")).scalar_one()


def mark_stale(db: Session, rec_id: int, reason: str) -> dict[str, Any]:
    rec = get(db, rec_id, lock=True)
    if rec is None:
        raise RecommendationError(f"recommendation {rec_id} not found", 404)
    if rec["status"] == "proposed":
        _set(db, rec_id, "stale", "recommendation.stale", audit.SYSTEM, stale_reason=reason[:500])
    return rec


def withdraw(db: Session, rec_id: int, reason: str) -> None:
    db.execute(
        text(
            "update recommendation set status = 'withdrawn', decision_note = :r where id = :i and status = 'proposed'"
        ),
        {"r": reason, "i": rec_id},
    )
    audit.record(db, audit.SYSTEM, "recommendation.withdraw", "recommendation", rec_id, reason=reason)


def hand_over(db: Session, rec_id: int, task_id: int) -> None:
    _set(db, rec_id, "handed_over", "recommendation.hand_over", audit.SYSTEM, task_id=task_id)


# ---- the hooks proposals call -------------------------------------------------------------------------------------


def check_before_confirm(db: Session, payload: dict[str, Any], user_id: int) -> str | None:
    """Before a person's confirmation of a proposal made from a recommendation runs: the maker cannot confirm it, and
    its figures must still hold. Returns why it is stale (it is then marked stale and a fresh one asked for), else None.
    Raises PermissionDenied for the maker."""
    rec_id = payload.get(KEY)
    if rec_id is None:
        return None
    rec = get(db, int(rec_id), lock=True)
    if rec is None or rec["status"] != "proposed":
        return "The recommendation is no longer pending"
    if rec["directed_by"] is not None and int(rec["directed_by"]) == user_id:
        raise permissions.PermissionDenied("whoever directed the agent cannot confirm what it recommends (C1)")
    got = workflows.revalidate(db, str(rec["kind"]), str(rec["business_key"]), str(rec["basis_hash"]))
    if isinstance(got, workflows.Stale):
        workflows.refresh(db, int(rec_id), got)
        return got.reason
    return None


def on_decision(db: Session, payload: dict[str, Any], user_id: int, *, accepted: bool, note: str | None) -> None:
    """A proposal made from a recommendation was decided: the recommendation records it in the same transaction."""
    rec_id = payload.get(KEY)
    if rec_id is None:
        return
    rec = get(db, int(rec_id))
    if rec is not None and rec["status"] == "proposed":
        decide(db, int(rec_id), user_id, accepted=accepted, note=note)


# The API uses the same recommendations and domain proposal executors as the legacy routes.
def card_subject(db: Session, rec: dict[str, Any]) -> dict[str, Any] | None:
    from p2p.agents import ai_feed  # noqa: PLC0415

    figures = rec["engine_figures"]
    subject = figures.get("subject")
    if isinstance(subject, dict) and {"type", "ref"} <= subject.keys():
        return {"version": None, **subject}
    key = rec["business_key"].split("/", 1)[0]
    for kind in ("request", "rfq", "po", "material_request"):
        subject = {"type": kind, "ref": key, "version": None}
        if ai_feed.scope_of(db, subject):
            return subject
    return None


def _card_proposal(db: Session, rec: dict[str, Any]) -> dict[str, Any] | None:
    from p2p.platform.rows import rows  # noqa: PLC0415

    found = rows(db, "select * from proposal where id = :i", i=rec["proposal_id"])
    return found[0] if found else None


def _may_decide(
    db: Session, ctx: TenantContext, rec: dict[str, Any], subject: dict[str, Any], proposal: dict[str, Any] | None
) -> bool:
    from p2p.agents import ai_feed  # noqa: PLC0415
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415

    if rec["status"] != "proposed" or rec["directed_by"] == ctx.user_id:
        return False
    figures = rec["engine_figures"]
    owner = figures.get("owner_id")
    if rec["kind"] == "ai_forecast":
        return bool(owner == ctx.user_id)
    if rec["kind"] == "path_case":
        figures = rec["engine_figures"]
        assigned = db.execute(
            text("""
            select 1 from task where kind = 'path_case' and assignee = :uid and status in ('open', 'overdue')
            and payload->>'request_no' = :request and payload->>'line_no' = :line
        """),
            {"uid": ctx.user_id, "request": figures.get("request"), "line": str(figures.get("line"))},
        ).scalar()
        return bool(assigned and ai_feed.can_act_on(db, ctx.user_id, subject, "rfq.create"))
    if proposal:
        if proposal["status"] != "pending" or proposal["action"] not in {
            "rfq.award",
            "rfq.award_approve",
            "po.issue",
            "po.send",
            "rfq.send",
        }:
            return False
        payload = proposal["payload"]
        person = org_code_of(db, ctx.user_id)
        assigned = bool(owner == ctx.user_id) or (
            person is not None and person in (payload.get("approver"), payload.get("delegate"))
        )
        return assigned and ai_feed.can_act_on(db, ctx.user_id, subject, proposal["required_permission"])
    return False


def _card_why(rec: dict[str, Any], facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Short evidence from the recorded decision, available for older cards too."""
    rows = []
    for fact in facts:
        value = fact["value"]
        if value is None or not isinstance(value, (str, int, bool)):
            continue
        unit = fact.get("unit")
        label = f"{fact['label']} · {fact['id'][:7]}" if rec["kind"] == "ai_forecast" else str(fact["label"])
        rows.append([label, f"{value} {unit}" if unit else str(value)])
    rules = [f"{key.replace('_', ' ').replace('.', ' ').capitalize()} · {value}"
             for key, value in rec["rule_versions"].items() if value is not None]  # fmt: skip
    if not rows:
        fields = {
            "ranking": (("quoted", "Quotes received"), ("min_quotes", "Quotes required"), ("basis", "Compared on")),
            "rfq_draft": (("location_name", "Delivery"), ("min_quotes", "Quotes required")),
            "award": (("value_total", "Value with GST"), ("basis", "Compared on")),
            "negotiation_brief": (("target", "Target price"), ("saving_at_target", "Saving at target")),
        }.get(rec["kind"], ())
        figures = rec["engine_figures"]
        rows = [[label, str(figures[key])] for key, label in fields if figures.get(key) is not None]
    return {"rule": " · ".join(rules), "rows": rows[:3]}


def card(
    db: Session, ctx: TenantContext, rec_id: int, *, lock: bool = False
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    from p2p.agents import advice_cards, ai_feed, capabilities  # noqa: PLC0415
    from p2p.requests import reorder_cards  # noqa: PLC0415 - the producer builds on these records

    rec = get(db, rec_id, lock=lock)
    if rec is not None and rec["kind"] == advice_cards.KIND:
        from p2p.formulas.calendar import business_now  # noqa: PLC0415

        if not advice_cards.can_read(db, ctx, rec, business_now()):
            raise capabilities.AIError(404, "not_found", "Recommendation not found.")
        return advice_cards.card(rec), rec, None
    subject = card_subject(db, rec) if rec else None
    reorder = rec is not None and rec["kind"] == reorder_cards.KIND
    if (
        rec is None
        or subject is None
        or not (reorder_cards.can_read(db, ctx.user_id, rec) if reorder else ai_feed.can_read(db, ctx.user_id, subject))
    ):
        raise capabilities.AIError(404, "not_found", "Recommendation not found")
    proposal = _card_proposal(db, rec)
    figures = rec["engine_figures"]
    status = {
        "proposed": "pending",
        "accepted": "accepted",
        "rejected": "changed",
        "stale": "stale",
        "handed_over": "handed_over",
        "superseded": "stale",
        "withdrawn": "handed_over",
    }[rec["status"]]
    if status == "accepted":
        changed = db.execute(
            text(
                "select 1 from audit_event where action = 'ai.card.decide' and entity = 'recommendation' "
                "and entity_id = :id and after->>'status' = 'changed'"
            ),
            {"id": str(rec_id)},
        ).scalar()
        if changed:
            status = "changed"
    allowed = status == "pending" if reorder else _may_decide(db, ctx, rec, subject, proposal)
    fields = {
        "ai_forecast": [{"name": "qty", "type": "decimal", "options": None}],
        "path_case": [{"name": "path", "type": "choice", "options": ["A", "B"]}],
    }.get(rec["kind"], [])
    facts = [f for f in rec["evidence"] if isinstance(f, dict) and {"id", "label", "value", "source"} <= f.keys()]
    if rec["kind"] == "path_case":
        facts.extend(
            ai_feed.fact(key, key.replace("_", " "), figures[key], subject)
            for key in ("qty", "contract_price", "market", "saving", "market_date")
            if key in figures
        )
    return (
        {
            "id": rec_id,
            "revision": figures.get(CARD_REVISION, figures.get("revision", 1)),
            "subject": subject,
            "advice": rec["summary"],
            "facts": facts,
            "why": _card_why(rec, facts),
            "confidence": figures.get("confidence", "low"),
            "status": status,
            "can_accept": allowed,
            "can_change": allowed and bool(fields),
            "change_fields": fields,
        },
        rec,
        proposal,
    )


def decide_card(
    db: Session,
    ctx: TenantContext,
    recommendation_id: int,
    *,
    revision: int,
    action: str,
    changes: dict[str, Any],
    reason: str | None,
    key: str,
    now: datetime,
    forecast_only: bool = False,
) -> dict[str, Any]:
    from p2p.agents import ai_insights, capabilities  # noqa: PLC0415
    from p2p.platform import proposals  # noqa: PLC0415
    from p2p.platform.rows import rows  # noqa: PLC0415

    policy_key = "forecast.demand" if forecast_only else "decision.card"
    policy = capabilities.require_policy(db, policy_key, now.astimezone(IST).date(), lock=True)
    _, candidate, pending = card(db, ctx, recommendation_id)
    if candidate["kind"] == "ai_forecast":
        capabilities.require_policy(db, "forecast.demand", now.astimezone(IST).date(), lock=True)
        ai_insights.lock_forecast(db, candidate["business_key"])
    elif candidate["kind"] == "path_case":
        figures = candidate["engine_figures"]
        db.execute(
            text("select line_no from sourcing_decision where request_no = :n and line_no = :l for update"),
            {"n": figures.get("request"), "l": figures.get("line")},
        )
    elif pending:
        db.execute(text("select id from proposal where id = :i for update"), {"i": pending["id"]})
    view, rec, proposal = card(db, ctx, recommendation_id, lock=True)
    if forecast_only and rec["kind"] != "ai_forecast":
        raise capabilities.AIError(404, "not_found", "Forecast recommendation not found")
    if view["revision"] != revision or view["status"] != "pending":
        raise capabilities.AIError(409, "stale", "The recommendation has changed")
    if proposal and (proposal["status"] != "pending" or (proposal["expires_at"] and proposal["expires_at"] <= now)):
        raise capabilities.AIError(409, "stale", "The linked proposal changed or expired")
    if not view["can_accept"]:
        raise capabilities.AIError(403, "forbidden", "Only the assigned person may decide")
    if action == "change" and (not reason or not reason.strip() or not changes or not view["can_change"]):
        raise capabilities.AIError(422, "invalid_change", "An allowed change and a reason are required")
    if action == "accept" and changes:
        raise capabilities.AIError(422, "invalid_change", "Accept uses the stored inputs")
    result_ref: str | None = None
    if rec["kind"] == "ai_forecast":
        result_ref = ai_insights.confirm_forecast(db, ctx, rec, changes=changes, reason=reason, now=now)
        decide(db, recommendation_id, ctx.user_id, accepted=True, note=reason)
    elif rec["kind"] == "path_case":
        from p2p.sourcing import service as sourcing  # noqa: PLC0415

        if changes and (set(changes) != {"path"} or changes["path"] not in ("A", "B")):
            raise capabilities.AIError(422, "invalid_change", "Choose path A or B")
        figures = rec["engine_figures"]
        try:
            path = sourcing.decide_path(
                db,
                ctx.slug,
                figures["request"],
                figures["line"],
                changes.get("path", "B"),
                ctx.user_id,
                reason=reason,
                as_of=now.astimezone(IST).date(),
            )
        except sourcing.PathError as exc:
            raise capabilities.AIError(
                exc.status, "stale" if exc.status == 409 else "invalid_change", str(exc)
            ) from None
        result_ref = path.get("rfq_no") or view["subject"]["ref"]
    elif proposal:
        got = workflows.revalidate(db, rec["kind"], rec["business_key"], rec["basis_hash"])
        if isinstance(got, workflows.Stale):
            raise capabilities.AIError(409, "stale", got.reason)
        proposals.approve(db, int(proposal["id"]), ctx.user_id, note=reason, now=now)
        execution = rows(db, "select execution from proposal where id = :i", i=proposal["id"])[0]
        if execution["execution"] != "ok":
            raise capabilities.AIError(409, "conflict", "The domain decision could not be applied")
        result_ref = view["subject"]["ref"]
    status = "changed" if action == "change" else "accepted"
    audit.record(
        db,
        Actor("user", str(ctx.user_id)),
        "ai.card.decide",
        "recommendation",
        recommendation_id,
        after={
            "status": status,
            "result_ref": result_ref,
            "basis": rec["basis_hash"],
            "rules": rec["rule_versions"],
            "key": key,
        },
        reason=reason,
        rule_version=str(policy["revision"]),
    )
    return {"id": recommendation_id, "status": status, "result_ref": result_ref, "task_id": None}


def handover_ai(
    db: Session, tenant: str, capability: str, parameters: dict[str, Any], reason: str, now: datetime
) -> list[int]:
    from p2p.agents import ai_feed, capabilities  # noqa: PLC0415
    from p2p.platform import tasks  # noqa: PLC0415

    ids = (
        db.execute(
            text(
                "select id from recommendation where capability = :c and status = 'proposed' and proposal_id is null order by id"
            ),
            {"c": capability},
        )
        .scalars()
        .all()
    )
    result = []
    for rec_id in ids:
        rec = get(db, rec_id, lock=True)
        if not rec or rec["status"] != "proposed":
            continue
        owner = rec["engine_figures"].get("owner_id")
        subject = card_subject(db, rec)
        if not owner or not subject or not ai_feed.can_read(db, owner, subject):
            continue
        task_id = tasks.create_task(
            db,
            tenant,
            kind=capabilities.TASK_KIND,
            title="AI recommendation needs a decision",
            assignee=owner,
            sla_hours=capabilities.number_param(parameters, "handover_hours"),
            case_key=f"ai.handover:{rec_id}",
            payload={"recommendation_id": rec_id, "reason": reason},
            now=now,
            email=False,
        )
        hand_over(db, rec_id, task_id)
        result.append(task_id)
    return result
