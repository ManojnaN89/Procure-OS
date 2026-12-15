"""Versioned policy and deterministic evidence for a demand decision."""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot, autopilot_policy
from p2p.erp import uom
from p2p.formulas import material as cover
from p2p.formulas import need_check as rules
from p2p.formulas.calendar import IST
from p2p.platform import reference, setting_changes, settings, tenants
from p2p.platform.sod import Actor
from p2p.requests import drafts, duplicates, estimates, reservation, supply_dates
from p2p.sourcing.price_history import last_paid_at


class NeedError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class NeedCheck:
    policy_revision: int
    autopilot_revision: int
    lines: dict[int, dict[str, Any]]


def require_tenant(db: Session, tenant: str) -> None:
    if not tenant or tenants.slug_of(str(db.get_bind().engine.url.database or "")) != tenant:
        raise NeedError("A matching tenant context is required.", 403)


def policy_in_force(db: Session, on: date) -> dict[str, Any]:
    row = (
        db.execute(
            text(
                "select * from need_check_policy_version where effective_from <= :d "
                "order by effective_from desc, revision desc limit 1"
            ),
            {"d": on},
        )
        .mappings()
        .one()
    )
    return dict(row)


def planning_days(db: Session, on: date, key: str) -> int:
    """Carry forward legacy settings until a company opts in or publishes a need-check version."""
    policy = policy_in_force(db, on)
    days = int(policy[key])
    if policy["revision"] == 1 and not autopilot_policy.policy_in_force(db, on).enabled:
        return int(settings.number(db, key, str(days)))
    return days


def save_policy(
    db: Session, tenant: str, actor: Actor, fields: dict[str, Any], *, expected_revision: int, now: datetime
) -> dict[str, Any]:
    require_tenant(db, tenant)
    db.execute(text("select pg_advisory_xact_lock(hashtext('need_check_policy_version'))"))
    old = policy_in_force(db, now.astimezone(IST).date())
    revision = int(db.execute(text("select max(revision) from need_check_policy_version")).scalar_one())
    if expected_revision != revision:
        raise NeedError("The policy has a newer revision.")
    if fields["effective_from"] < now.astimezone(IST).date():
        raise NeedError("The effective date must be today or later.", 422)
    why = fields["reason"].strip()
    if not why:
        raise NeedError("A reason is required.", 422)
    if not hasattr(setting_changes, "record_applied"):
        raise NeedError("The settings change service is awaiting integration.", 503)
    row = (
        db.execute(
            text("""
            insert into need_check_policy_version
                (revision, effective_from, usage_lookback_days, unusual_qty_multiplier, unusual_price_pct,
                 combine_window_days, actor, reason, created_at)
            values (:revision, :effective_from, :usage_lookback_days, :unusual_qty_multiplier, :unusual_price_pct,
                    :combine_window_days, :actor, :reason, :now)
            returning *
        """),
            {**fields, "revision": revision + 1, "actor": actor.identity, "reason": why, "now": now},
        )
        .mappings()
        .one()
    )
    new = dict(row)
    setting_changes.record_applied(  # NEEDS Step 3
        db,
        actor,
        tenant=tenant,
        area="autopilot",
        key="need_check",
        old=json.loads(json.dumps(old, default=str)),
        new=json.loads(json.dumps(new, default=str)),
        reason=why,
    )
    return new


def _other_supply(db: Session, params: dict[str, Any], today: date, latest: date) -> dict[str, list[dict[str, Any]]]:
    orders = db.execute(
        text("""
        select p.no as ref, l.line_no, l.promised_date, l.need_by,
            greatest((l.qty - l.received_qty - l.short_closed_qty) * coalesce(l.base_qty, l.qty)
                / nullif(l.qty, 0) - coalesce((
                    select sum(s.qty) from supply_peg s join material_request_line m on m.id = s.mr_line_id
                    where s.po_no = l.po_no and s.po_line_no = l.line_no and m.status = 'open'
                ), 0) - coalesce((
                    select sum(greatest(s.ordered_base - s.done_base, 0)) from po_source_supply s
                    where s.po_no = l.po_no and s.po_line_no = l.line_no and exists (
                        select 1 from material_request_buy b join material_request_line m on m.id = b.mr_line_id
                        where b.request_no = s.request_no and b.request_line_no = s.request_line_no and m.status = 'open'
                    )
                ), 0), 0) as qty
        from po_line l join po p on p.no = l.po_no
        where p.ship_to_location = :loc and l.item_code = :item and l.status in ('open', 'part_received')
          and p.status in ('sent', 'acknowledged', 'part_received')
        order by p.no, l.line_no
    """),
        params,
    ).mappings()
    requests = db.execute(
        text("""
        select r.no as ref, l.line_no, coalesce(l.need_by, r.need_by) as need_by, null as promised_date,
            greatest(coalesce(l.base_qty, l.qty) - coalesce((
                select sum(s.ordered_base) from po_source_supply s
                where s.request_no = l.request_no and s.request_line_no = l.line_no
            ), 0) - coalesce((
                select sum(b.qty) from material_request_buy b join material_request_line m on m.id = b.mr_line_id
                where b.request_no = r.no and b.request_line_no = l.line_no and m.status = 'open'
            ), 0), 0) as qty
        from request_line l join request r on r.no = l.request_no
        where l.item_code = :item and coalesce(l.delivery_location, r.ship_to_location) = :loc
          and r.status in ('submitted', 'approved') and l.status in ('open', 'sourcing') and not (r.no = any(:excluded))
        order by r.no, l.line_no
    """),
        params,
    ).mappings()

    def dated(rows: Any) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for line in rows:
            if line["qty"] and line["need_by"]:
                arrival = cover.supply_date(line["promised_date"], line["need_by"], today)
                result.append({**line, "arrival": arrival, "timely": arrival <= latest})
        return result

    return {"orders": dated(orders), "requests": dated(requests)}


def base_quantity(db: Session, info: dict[str, Any], unit: str | None, qty: Decimal) -> Decimal:
    purchase_unit, factor = drafts.purchase_unit(info)
    if unit == info["base_uom"]:
        return qty
    if unit == purchase_unit:
        return qty * factor
    if unit is None:
        raise NeedError("The demand line needs a unit.")
    try:
        return uom.convert(db, info["code"], qty, unit, info["base_uom"])
    except uom.UomError as exc:
        raise NeedError(str(exc)) from None


def _facts(db: Session, row: dict[str, Any], policy: dict[str, Any], window: int, today: date) -> dict[str, Any]:
    flags: list[str] = []
    basics = {
        "qty": row["qty"],
        "uom": row["uom"],
        "need_by": row["need_by"],
        "location_code": row["location_code"],
        "source_revision": row["source_revision"],
        "usage_lookback_days": policy["usage_lookback_days"],
        "unusual_qty_multiplier": policy["unusual_qty_multiplier"],
        "unusual_price_pct": policy["unusual_price_pct"],
        "duplicate_window_days": window,
        "combine_window_days": policy["combine_window_days"],
        "receiving_buffer_days": policy["receiving_buffer_days"],
    }
    if not row["item_code"]:
        return {"flags": ["clarification"], "figures": basics}
    item, loc = str(row["item_code"]), str(row["location_code"])
    own = db.execute(
        text("""
        select distinct l.document_type, l.document_ref from autopilot_demand_link l
        join autopilot_demand_line d on d.id = l.demand_id
        where (d.id = :id or d.intake_group_id = :grp) and l.document_type in ('request', 'material_request', 'requirement')
    """),
        {"id": row["id"], "grp": row["intake_group_id"]},
    ).all()
    params = {
        "item": item,
        "loc": loc,
        "day": today,
        "excluded": [r[1] for r in own if r[0] == "request"],
        "start": today - timedelta(days=policy["usage_lookback_days"]),
        "need": row["need_by"],
        "requirements": [int(r[1]) for r in own if r[0] == "requirement"],
        "material": [r[1] for r in own if r[0] == "material_request"],
    }
    info = drafts.item_info(db, [item])[item]
    qty = base_quantity(db, info, row["uom"], Decimal(row["qty"]))
    latest = cover.latest_arrival(
        row["need_by"], int(policy["receiving_buffer_days"]), reference.calendar_for_location(db, loc)
    )
    stock = Decimal(
        db.execute(
            text("""
        select coalesce(sum(on_hand), 0) from stock_level where item_code = :item and location_code = :loc
    """),
            params,
        ).scalar_one()
    )
    reserved = Decimal(
        db.execute(
            text("""
        select coalesce(sum(reserved_qty), 0) from material_request_line
        where item_code = :item and location_code = :loc and status = 'open' and not (mr_no = any(:material))
    """),
            params,
        ).scalar_one()
    )
    safety = reservation.safety_stock(db, [(item, loc)]).get((item, loc), rules.ZERO)
    free = cover.free_stock(stock, reserved, safety) if today <= row["need_by"] else rules.ZERO
    from p2p.requests.demand_sources import item_kinds  # noqa: PLC0415 - avoid loading the intake stack at import

    if item_kinds(db, [item]).get(item) != "stock":
        free = rules.ZERO
    supply = _other_supply(db, params, today, latest)
    ordered = sum((r["qty"] for r in supply["orders"] if r["timely"]), rules.ZERO)
    requested = sum((r["qty"] for r in supply["requests"] if r["timely"]), rules.ZERO)
    overlap = [
        dict(r)
        for r in db.execute(
            text("""
        select id, source_kind, source_doc_no, line_key, need_by, base_qty from material_requirement
        where item_code = :item and location_code = :loc and need_by <= :need and status in ('open', 'raised')
          and source_kind in ('production_order', 'mrp', 'joiner') and not (id = any(:requirements)) order by need_by, id
    """),
            params,
        ).mappings()
    ]
    if row["source_kind"] in ("manual", "plain_words", "erp_pr"):
        coverage = rules.coverage_flag(qty, free, ordered, requested)
        if coverage:
            flags.append(coverage)
    count, used = db.execute(
        text("""
        select count(*), coalesce(sum(i.qty - coalesce(r.qty, 0)), 0)
        from stock_movement i
        left join lateral (
            -- A positive stock adjustment referencing the issue movement puts that consumption back.
            select least(i.qty, sum(a.qty)) as qty
            from stock_movement a
            where i.qty > 0 and a.item_code = i.item_code and a.location_code = i.location_code
              and a.ref_doc = i.id and a.type = 'adjust' and a.qty > 0 and a.date >= i.date and a.date < :day
            having count(*) > 0
        ) r on true
        where i.item_code = :item and i.location_code = :loc and i.type = 'issue'
          and i.date >= :start and i.date < :day
    """),
        params,
    ).one()
    days, multiplier = policy["usage_lookback_days"], policy["unusual_qty_multiplier"]
    if (
        count
        and row["source_kind"] in ("manual", "plain_words")
        and rules.unusual_quantity(qty, used, days, multiplier)
    ):
        flags.append("unusual_qty")
    last = last_paid_at(db, item, loc, row["uom"], today)
    estimate = estimates.for_item(db, item, row["uom"], row["qty"], today, info["standard_price"], loc)
    draft = db.execute(
        text("""
        select rl.est_price, rl.est_source from autopilot_demand_link l
        join request_line rl on rl.request_no = l.document_ref and cast(rl.line_no as text) = l.document_line
        where l.demand_id = :id and l.document_type = 'request' and l.role = 'origin'
    """),
        {"id": row["id"]},
    ).first()
    price = row["intended_unit_price"]
    if price is None:
        price = draft.est_price if draft and draft.est_price is not None else (estimate.price if estimate else None)
    estimate_source = (
        draft.est_source if draft and draft.est_price is not None else (estimate.source if estimate else None)
    )
    if last and last.price > 0 and price is not None and row["source_kind"] in ("manual", "plain_words"):
        if rules.unusual_price(price, last.price, policy["unusual_price_pct"]):
            flags.append("unusual_price")
    matches = (
        duplicates.demand_candidates(db, item, loc, today, window, params["excluded"], row["need_by"])
        if row["source_kind"] in ("manual", "plain_words", "erp_pr")
        else []
    )
    if matches:
        flags.append("duplicate")
    return {
        "flags": flags,
        "figures": {
            **basics,
            **supply,
            "base_qty": qty,
            "base_uom": info["base_uom"],
            "free_stock": free,
            "stock_on_hand": stock,
            "reserved_elsewhere": reserved,
            "safety_stock": safety,
            "timely_po_qty": ordered,
            "timely_request_qty": requested,
            "latest_arrival": latest,
            "planned": overlap,
            "planned_qty": sum((r["base_qty"] for r in overlap), rules.ZERO),
            "usage_from": params["start"],
            "usage_until": today,
            "usage_movements": count,
            "used_qty": used,
            "usual_monthly_use": rules.monthly_use(used, days),
            "usage_history": "recorded" if count else "no_history",
            "unit_price": price,
            "estimate_source": estimate_source,
            "last_paid": last.price if last and last.price > 0 else None,
            "last_paid_ref": last.po_no if last and last.price > 0 else None,
            "last_paid_on": last.on if last and last.price > 0 else None,
            "price_history": "recorded" if last and last.price > 0 else "no_history",
            "duplicates": matches,
        },
    }


def evaluate(db: Session, tenant: str, demand_ids: list[int], *, now: datetime) -> NeedCheck:
    require_tenant(db, tenant)
    today = now.astimezone(IST).date()
    policy = {**policy_in_force(db, today), "receiving_buffer_days": supply_dates.buffer_days(db)}
    try:
        gate = autopilot.policy_in_force(db, today)
    except NotImplementedError:
        raise NeedError("Autopilot policy is awaiting integration.", 503) from None
    rows = db.execute(
        text("select * from autopilot_demand_line where id = any(:ids) order by id"), {"ids": demand_ids}
    ).mappings()
    lines = {int(row["id"]): _facts(db, dict(row), policy, gate.duplicate_window_days, today) for row in rows}
    if lines.keys() != set(demand_ids):
        raise NeedError("Demand line not found.", 404)
    return NeedCheck(policy["revision"], gate.revision, lines)
