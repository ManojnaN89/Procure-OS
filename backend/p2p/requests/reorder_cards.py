"""Watch reorder points and send the replenishment engine's recommendation to the responsible person."""

from datetime import date, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_feed, capabilities, recommendations
from p2p.approvals.workflow import org_code_of
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_qty
from p2p.platform import audit, permissions, settings, users
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.platform.sod import user
from p2p.requests import demand_list, replenishment

KIND = "reorder_point"
OWNER_SETTING = "replenishment_owner"
ACTIONS = ("material.manage", "replenishment.run")


def _eligible(db: Session, uid: int, figures: dict[str, Any]) -> bool:
    return any(
        permissions.can(db, uid, action, location=figures["location"], department=figures["department"])
        for action in ACTIONS
    )


def can_read(db: Session, uid: int, rec: dict[str, Any]) -> bool:
    figures = rec["engine_figures"]
    return bool(figures.get("owner_id") == uid and _eligible(db, uid, figures))


def _candidates(db: Session, today: date, restock: replenishment.Restock) -> dict[tuple[str, str], dict[str, Any]]:
    requests, _ = replenishment.plan(db, today, restock=restock)
    found = {}
    for request in requests:
        for line in request.lines:
            key = (line.item_code, request.location_code)
            evidence = restock.evidence[key]
            found[key] = {
                "item_code": line.item_code,
                "item_name": line.item_name,
                "location": request.location_code,
                "department": request.department,
                "qty": format_qty(line.qty),
                "uom": line.uom,
                "value": str(line.value),
                **evidence,
            }
    return found


def _owner(db: Session, active: list[int], preferred: int | None, figures: dict[str, Any]) -> int | None:
    if preferred in active and preferred is not None and _eligible(db, preferred, figures):
        return preferred
    return next(
        (
            uid
            for uid in active
            if permissions.can(
                db, uid, "material.manage", location=figures["location"], department=figures["department"]
            )
        ),
        None,
    )


def _record(db: Session, key: tuple[str, str], figures: dict[str, Any]) -> int:
    ref = "@".join(key)
    subject = {"type": "reorder_point", "ref": ref, "version": None}
    facts = [
        ai_feed.fact(field, label, figures[field], subject, unit)
        for field, label, unit in (
            ("qty", "Suggested quantity", figures["uom"]),
            ("on_hand", "On hand", figures["stock_uom"]),
            ("free", "Unreserved stock", figures["stock_uom"]),
            ("reorder_point", "Reorder point", figures["stock_uom"]),
            ("usage", "Used in the last 90 days", figures["stock_uom"]),
            ("lead_days", "Lead time", "days"),
            ("open_supply", "Open supply for stock", figures["stock_uom"]),
        )
    ]
    return recommendations.record(
        db,
        capability="replenishment",
        kind=KIND,
        business_key=ref,
        summary=figures["reason"],
        actor=audit.SYSTEM,
        evidence=facts,
        engine_figures={**figures, "subject": subject},
        rule_versions={"reorder": {"point": figures["reorder_point"], "maximum": figures["max_qty"]}},
    )


def watch(db: Session, tenant: str, now: datetime, *, automatic: bool) -> None:
    today = now.astimezone(IST).date()
    replenishment.lock(db)
    restock = replenishment.Restock(set(db.execute(text("select code from location")).scalars()))
    candidates = _candidates(db, today, restock)
    active = sorted(capabilities.active_people(tenant))
    email = settings.value(db, OWNER_SETTING, "")
    preferred = users.user_id_by_email(tenant, email) if email else None
    latest = {
        r["business_key"]: r
        for r in rows(
            db,
            """
        select distinct on (business_key) id, business_key, engine_figures, status, decision_note
        from recommendation where kind = 'reorder_point' order by business_key, id desc
        """,
        )
    }
    open_cards = {}
    for key, figures in candidates.items():
        owner = _owner(db, active, preferred, figures)
        if owner is None:
            continue
        figures["owner_id"] = owner
        ref = "@".join(key)
        prior = latest.get(ref)
        if (
            prior
            and prior["status"] in ("proposed", "rejected")
            and all(prior["engine_figures"].get(field) == value for field, value in figures.items())
        ):
            if prior["status"] == "proposed":
                open_cards[key] = prior["id"]
        else:
            open_cards[key] = _record(db, key, figures)
    live_refs = {"@".join(key) for key in open_cards}
    for ref, rec in latest.items():
        if rec["status"] == "proposed" and ref not in live_refs:
            recommendations.withdraw(db, rec["id"], "Stock, supply or responsibility changed")
    if automatic:
        # Keep the scheduled run's approval, price, budget and Autopilot checks.
        autopilot = demand_list.is_enabled(db, today)
        with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as work:
            result = replenishment.run(
                work, as_of=today, tenant=tenant, submit=True, now=now, restock=restock if autopilot else None
            )
            work.commit()
        for req in result.requests:
            for line in req.lines:
                if rec_id := open_cards.get((line.item_code, req.location_code)):
                    assert req.no is not None
                    recommendations.applied(db, rec_id, req.no)
        for key, rec_id in open_cards.items():
            if request_no := result.combined.get("@".join(key)):
                recommendations.applied(db, rec_id, request_no)
    db.commit()


def _result(db: Session, rec: dict[str, Any]) -> dict[str, Any]:
    no = rec["decision_note"] if rec["status"] == "accepted" else None
    order = None
    if no:
        order = db.execute(
            text("""
            select p.no from po p join po_request r on r.po_no = p.no
            join po_line l on l.po_no = p.no and l.item_code = :item
            where r.request_no = :no and p.touchless and p.sent_at is not null and p.status <> 'cancelled'
            order by p.sent_at desc limit 1
        """),
            {"no": no, "item": rec["engine_figures"]["item_code"]},
        ).scalar()
    return {"request_no": no, "order_no": order, "href": f"#/track/{quote(no, safe='')}" if no else None}


def cards(db: Session, ctx: TenantContext) -> list[dict[str, Any]]:
    mine = rows(
        db,
        """
        select * from (
            select distinct on (business_key) * from recommendation where kind = 'reorder_point'
            order by business_key, id desc
        ) latest where engine_figures->>'owner_id' = :uid
          and (status = 'proposed' or (status = 'accepted' and decided_by is null))
        order by (status = 'proposed') desc, id desc
        """,
        uid=str(ctx.user_id),
    )
    found = []
    for rec in mine:
        if can_read(db, ctx.user_id, rec):
            view = recommendations.card(db, ctx, rec["id"])[0]
            found.append(
                {
                    **view,
                    "item": rec["engine_figures"]["item_name"],
                    "location": rec["engine_figures"]["location_name"],
                    **_result(db, rec),
                }
            )
        if len(found) == 12:
            break
    return found


def decide(
    db: Session, ctx: TenantContext, rec_id: int, *, revision: int, action: str, now: datetime
) -> dict[str, Any]:
    replenishment.lock(db)
    view, rec, _ = recommendations.card(db, ctx, rec_id, lock=True)
    if not view["can_accept"] or view["revision"] != revision:
        raise capabilities.AIError(409, "stale", "The recommendation has changed. Refresh the dashboard.")
    if action == "dismiss":
        recommendations.decide(db, rec_id, ctx.user_id, accepted=False)
        return {"id": rec_id, "status": "dismissed", "result_ref": None}
    if action != "accept":
        raise capabilities.AIError(422, "validation", "Choose Create request or Dismiss.")
    basis = rec["engine_figures"]
    today = now.astimezone(IST).date()
    key = (basis["item_code"], basis["location"])
    restock = replenishment.Restock({key[1]}, {key: None}, org_code_of(db, ctx.user_id))
    fresh = _candidates(db, today, restock).get(key)
    if fresh is None or any(basis.get(field) != value for field, value in fresh.items()):
        raise capabilities.AIError(409, "stale", "Stock or supply changed. Run the reorder check for current figures.")
    result = replenishment.run(
        db,
        as_of=today,
        location=key[1],
        tenant=ctx.slug,
        actor=user(ctx.user_id),
        restock=restock,
        now=now,
        use_autopilot=False,
    )
    no = result.requests[0].no if result.requests else None
    if no is None:
        raise capabilities.AIError(409, "stale", "The item no longer needs a restock request.")
    recommendations.decide(db, rec_id, ctx.user_id, accepted=True, note=no)
    return {"id": rec_id, "status": "accepted", "result_ref": no, "href": f"#/track/{quote(no, safe='')}"}
