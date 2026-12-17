"""Automatic replenishment: turn stock that has fallen to its reorder point into draft purchase requests.

A deterministic service. It reads the stock levels, works out how much of each item to buy with the formulas in
formulas/replenishment.py, and writes draft requests grouped by location, category and urgency (so each one has a
single buyer and a single ship-to). Nothing is sent anywhere: a draft waits for the approval step.

Running it twice does not double anything. An item-location that already has an open request line is skipped, and the
run holds a database lock so two runs at the same moment cannot both create requests.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, business_now
from p2p.formulas.money import format_qty, round_money
from p2p.formulas.replenishment import (
    USAGE_DAYS,
    capped_purchase_quantity,
    lead_time_need,
    purchase_quantity,
    shortfall,
)
from p2p.formulas.stock import ALL_RESERVED, BELOW_SAFETY, COVERED, NEGATIVE, REORDER, STOCKOUT
from p2p.formulas.words import count
from p2p.platform import audit, reference
from p2p.platform.sod import Actor
from p2p.receiving.stock import FREE_PEGGED, StockLine, stock_levels
from p2p.requests import combining, demand_list, demand_sources, drafts, estimates
from p2p.requests.drafts import DraftLine, DraftRequest

URGENT = {STOCKOUT, ALL_RESERVED, BELOW_SAFETY}
NEEDS_ORDER = URGENT | {REORDER}

__all__ = ["DraftLine", "DraftRequest", "RunResult", "Skipped", "plan", "run", "summary"]


@dataclass
class Skipped:
    item_code: str
    location_code: str
    reason: str


@dataclass
class Restock:
    locations: set[str]
    selected: dict[tuple[str, str], Decimal | None] | None = None
    requester: str | None = None
    evidence: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    def includes(self, key: tuple[str, str]) -> bool:
        return key[1] in self.locations and (self.selected is None or key in self.selected)


@dataclass
class RunResult:
    as_of: date
    dry_run: bool
    run_id: str
    requests: list[DraftRequest] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    combined: dict[str, str] = field(default_factory=dict)  # item@location -> the draft request whose line it joined

    @property
    def line_count(self) -> int:
        return sum(len(r.lines) for r in self.requests)

    @property
    def total_value(self) -> Decimal:
        return sum((r.total_value for r in self.requests), Decimal(0))


# the part of a request line bought for stock: what it says, else its quantity less what it buys for material requests
STOCK_PART = (
    "coalesce(rl.stock_qty, coalesce(rl.base_qty, rl.qty) - (select coalesce(sum(b.qty), 0) "
    "from material_request_buy b join material_request_line m on m.id = b.mr_line_id where m.status <> 'cancelled' "
    "and b.request_no = rl.request_no and b.request_line_no = rl.line_no))"
)


def _open_requests(db: Session) -> dict[tuple[str, str], str]:
    """Item-locations that already have something on the way for stock: an open request line, or an order not yet fully
    received.

    An order that does not bring the position above the reorder point still counts: nothing more is asked for until it
    has been received or cancelled, so repeating the run never buys the same shortfall twice. A request line, and an
    order line through its request line, counts only by its stock part: one that buys only for material requests (each
    linked with its own quantity) does not stop the restock, which judges the stock position without what is on order
    for them (DF-25). Nor does an order whose goods still to come a confirmed store check pegged for the orders.
    """
    found: dict[tuple[str, str], str] = {}
    for sql in (
        "select rl.item_code, rl.delivery_location, min(rl.request_no) from request_line rl "  # noqa: S608 - fixed SQL
        "join request r on r.no = rl.request_no "
        "where rl.status in ('open', 'sourcing') and r.status in ('draft', 'submitted', 'approved', 'returned') "
        f"and {STOCK_PART} > 0 group by rl.item_code, rl.delivery_location",
        # an order line counts by its request line's stock part; one with no request line (bought direct) counts fully;
        # either counts only while a confirmed store check has not pegged all it still brings for the orders
        "select pl.item_code, po.ship_to_location, min(po.no) from po_line pl join po on po.no = pl.po_no "  # noqa: S608
        "left join request_line rl on rl.request_no = pl.request_no and rl.line_no = pl.request_line_no "
        f"left join ({FREE_PEGGED}) pg on pg.po_no = pl.po_no and pg.line_no = pl.line_no "
        "where pl.status in ('open', 'part_received') "
        "and po.status in ('draft', 'submitted', 'approved', 'sent', 'acknowledged', 'part_received') "
        "and coalesce(pl.base_qty, pl.qty) * greatest(pl.qty - pl.received_qty, 0) / nullif(pl.qty, 0) "
        "> coalesce(pg.qty, 0) "
        f"and (rl.request_no is null or {STOCK_PART} > 0) group by pl.item_code, po.ship_to_location",
    ):
        found.update({(r[0], r[1]): r[2] for r in db.execute(text(sql))})
    return found


def _reason(line: StockLine) -> str:
    if line.policy == "minmax":
        plan = (
            "maximum stock quantity is unknown"
            if line.max_qty is None
            else f"order up to the maximum {format_qty(line.max_qty)}"
        )
    else:
        plan = (
            "standard order quantity is unknown"
            if line.order_qty is None
            else f"order the standard lot {format_qty(line.order_qty)}"
        )
    held = f" ({format_qty(line.reserved)} of {format_qty(line.on_hand)} set aside)" if line.reserved else ""
    stock = f"On hand {format_qty(line.free)} {line.uom}{held}"
    if line.reorder_point is None:
        stock += "; reorder point is unknown"
    elif line.free <= line.reorder_point:
        stock += f" is at or below the reorder point {format_qty(line.reorder_point)}"
    return f"{stock}; {plan}"


def _missing_target(line: StockLine, *, measured: bool = False) -> str | None:
    if line.policy == "minmax" and line.max_qty is None:
        return "The maximum stock quantity is unknown. Set it before reordering."
    if not measured and line.policy == "rop" and line.order_qty is None:
        return "The standard order quantity is unknown. Set it before reordering."
    if not measured and line.policy not in ("minmax", "rop"):
        return "The reorder quantity is unknown. Set a reorder policy before reordering."
    return None


def recent_usage(
    db: Session, as_of: date, locations: set[str], *, start: date | None = None
) -> dict[tuple[str, str], Decimal]:
    """Net issues before the business date, excluding transfers and returns of the same issue."""
    rows = db.execute(
        text("""
        select i.item_code, i.location_code, sum(i.qty - coalesce(reversed.qty, 0))
        from stock_movement i
        left join lateral (
            select least(i.qty, sum(a.qty)) as qty
            from stock_movement a
            where a.item_code = i.item_code and a.location_code = i.location_code
              and a.ref_doc = i.id and a.type = 'adjust' and a.qty > 0 and a.date >= i.date and a.date < :day
            having count(*) > 0
        ) reversed on true
        where i.type = 'issue' and i.qty > 0 and i.location_code = any(:places)
          and i.date >= :start and i.date < :day
        group by i.item_code, i.location_code
        """),
        {"start": start or as_of - timedelta(days=USAGE_DAYS), "day": as_of, "places": sorted(locations)},
    )
    return {(r[0], r[1]): r[2] for r in rows}


def _restock_quantity(
    line: StockLine,
    restock: Restock,
    usage: Decimal | None,
    lead: int,
    factor: Decimal,
    moq: Decimal,
) -> tuple[Decimal, str]:
    key = (line.item_code, line.location_code)
    position = line.free + line.free_on_order
    measured = usage is not None and lead > 0
    need = (
        lead_time_need(usage, lead, position, line.max_qty)
        if usage is not None and measured
        else shortfall(line.policy, position, max_qty=line.max_qty, order_qty=line.order_qty)
    )
    room = line.max_qty - position if line.max_qty is not None else None
    suggested = capped_purchase_quantity(need, base_per_purchase_unit=factor, moq=moq, room=room)
    chosen = (restock.selected or {}).get(key)
    qty = suggested if chosen is None else chosen
    reason = (
        f"{format_qty(usage)} {line.uom} used in {USAGE_DAYS} days. The reorder point triggered a top-up to "
        "expected lead-time usage, capped at the maximum, after free stock and incoming supply."
        if usage is not None and measured
        else "Recent usage or lead time is unavailable. The configured reorder policy sets the target."
    )
    if chosen is not None and (
        chosen <= 0 or chosen != purchase_quantity(chosen * factor, base_per_purchase_unit=factor, moq=moq)
    ):
        qty, reason = Decimal(0), "Use a positive quantity that meets the purchase unit and minimum order."
    elif room is not None and qty > 0 and qty * factor > room:
        qty, reason = Decimal(0), "This quantity would exceed the stock maximum."
    elif qty == 0 and need > 0:
        reason = "No valid pack or minimum order quantity fits below the stock maximum."
    elif qty == 0:
        reason = "Free stock and open supply cover the lead-time target." if measured else "No quantity to reorder."
    restock.evidence[key]["reason"] = reason
    return qty, reason


def _restock_evidence(line: StockLine, usage: Decimal | None, lead: int) -> dict[str, Any]:
    return {
        "usage": format_qty(usage) if usage is not None else None,
        "lead_days": lead or None,
        "open_supply": format_qty(line.free_on_order),
        "location_name": line.location_name,
        "stock_uom": line.uom,
        "on_hand": format_qty(line.on_hand),
        "free": format_qty(line.free),
        "reorder_point": format_qty(line.reorder_point) if line.reorder_point is not None else None,
        "max_qty": format_qty(line.max_qty) if line.max_qty is not None else None,
    }


def plan(
    db: Session, as_of: date, *, location: str | None = None, restock: Restock | None = None
) -> tuple[list[DraftRequest], list[Skipped]]:
    """Work out the draft requests without writing anything."""
    calendar = reference.calendar_for(db)
    levels = stock_levels(db, location=location)
    open_requests = _open_requests(db)
    skipped: list[Skipped] = []
    candidates: list[StockLine] = []
    measured_lines: list[StockLine] = []
    for line in levels:
        key = (line.item_code, line.location_code)
        if restock is not None and not restock.includes(key):
            continue
        if restock is not None and line.status in NEEDS_ORDER | {NEGATIVE, COVERED}:
            measured_lines.append(line)
        if line.status == NEGATIVE:
            skipped.append(Skipped(*key, "Books show negative stock: check the postings before ordering"))
        elif line.status == COVERED or (line.status in NEEDS_ORDER and key in open_requests):
            skipped.append(Skipped(*key, f"Already requested or on order ({open_requests.get(key, 'open request')})"))
        elif line.status in NEEDS_ORDER:
            candidates.append(line)
        elif restock is not None and restock.selected is not None:
            skipped.append(Skipped(*key, "Stock is above its reorder point or has no reorder policy."))
    if restock is not None and restock.selected is not None:
        known = {(line.item_code, line.location_code) for line in levels}
        skipped.extend(Skipped(*key, "This item is no longer stocked here.") for key in restock.selected.keys() - known)
    if not candidates and not measured_lines:
        return [], skipped

    info = drafts.item_info(db, [c.item_code for c in measured_lines or candidates])
    lead_override = {
        (r[0], r[1]): r[2]
        for r in db.execute(
            text(
                "select item_code, location_code, lead_days_override from item_location where lead_days_override is not null"
            )
        )
    }
    usage = recent_usage(db, as_of, restock.locations) if restock is not None else {}
    if restock is not None:
        restock.evidence.clear()
        for stock in measured_lines:
            key = stock.item_code, stock.location_code
            lead = lead_override.get(key, info[stock.item_code]["default_lead_days"]) or 0
            restock.evidence[key] = _restock_evidence(stock, usage.get(key), int(lead))
    groups: dict[tuple[str, str, str], list[DraftLine]] = {}
    for line in candidates:
        key = (line.item_code, line.location_code)
        item = info[line.item_code]
        if not item["active"]:
            skipped.append(Skipped(*key, "Item is inactive"))
            continue
        purchase_uom, factor = drafts.purchase_unit(item)
        lead = lead_override.get(key)
        if lead is None or (restock is None and lead == 0):
            lead = item["default_lead_days"] or 0
        moq = Decimal(item["moq"] or 0)
        used = usage.get(key)
        missing = _missing_target(line, measured=restock is not None and used is not None and lead > 0)
        if missing:
            skipped.append(Skipped(*key, missing))
            continue
        if restock is not None:
            qty, reason = _restock_quantity(line, restock, used, int(lead), factor, moq)
            need = qty * factor
        else:
            # Only free stock and supply earmarked for stock count towards this target.
            need = shortfall(
                line.policy, line.free + line.free_on_order, max_qty=line.max_qty, order_qty=line.order_qty
            )
            qty = purchase_quantity(need, base_per_purchase_unit=factor, moq=moq)
            reason = _reason(line)
        if qty == 0:
            skipped.append(Skipped(*key, reason if restock is not None else "Nothing to order"))
            continue
        estimate = estimates.for_item(
            db, line.item_code, purchase_uom, qty, as_of, item["standard_price"], line.location_code
        )
        if estimate is None:
            skipped.append(
                Skipped(*key, "No price to estimate the request with (no contract, no order, no standard price)")
            )
            continue
        priority = "urgent" if line.status in URGENT else "normal"
        groups.setdefault((line.location_code, item["category_code"], priority), []).append(
            DraftLine(
                item_code=line.item_code,
                item_name=line.item_name,
                qty=qty,
                uom=purchase_uom,
                base_qty=qty * factor,
                est_price=estimate.price,
                value=round_money(qty * estimate.price),
                need_by=calendar.add_working_days(as_of, int(lead)),
                gl_code=str(item["gl"]) if item["gl"] is not None else None,
                reason=reason,
                stock_status=line.status,
                stock_qty=need,
                est_source=estimate.source,
            )
        )
    department = drafts.planning_department(db)
    requests = [
        DraftRequest(
            loc,
            cat,
            prio,
            sorted(lines, key=lambda x: x.item_code),
            department=department,
            requester=restock.requester if restock is not None else None,
            system_source="replenishment",  # a reorder point, also when a person restocks (system_requests.sources)
        )
        for (loc, cat, prio), lines in sorted(groups.items())
    ]
    for req in requests:
        drafts.route(db, req, as_of)
    return requests, skipped


def _combine(
    db: Session,
    actor: Actor,
    req: DraftRequest,
    window: int,
    as_of: date,
    combined: dict[str, str],
    demand_ids: dict[tuple[str, str], int],
) -> None:
    """Restock lines that an open draft planning line can take (a shortfall of the same item and place needed within the
    window) join it as its stock part; the rest stay on the request."""
    kept = []
    for line in req.lines:
        target = combining.open_line(db, line.item_code, req.location_code, line.need_by, window, req.department)
        if target is None:
            kept.append(line)
            continue
        note = f"restock {format_qty(line.stock_qty)}"
        combining.join(db, actor, target, need_by=line.need_by, note=note, stock_qty=line.stock_qty)
        combined[f"{line.item_code}@{req.location_code}"] = target["request_no"]
        demand_id = demand_ids.get((line.item_code, req.location_code))
        if demand_id is not None:
            demand_list.link(
                db, actor, demand_id, "request", target["request_no"], str(target["line_no"]), "request", line.stock_qty
            )
    if len(kept) != len(req.lines):
        req.lines = kept
        if kept:
            drafts.route(db, req, as_of)


def run(
    db: Session,
    *,
    as_of: date,
    actor: Actor = audit.SYSTEM,
    dry_run: bool = False,
    location: str | None = None,
    tenant: str | None = None,
    submit: bool = False,
    now: datetime | None = None,
    restock: Restock | None = None,
    use_autopilot: bool = True,
) -> RunResult:
    """Create the draft requests (or, for a dry run, only report what would be created).

    With submit, each new request is then sent through approval: the rules approve small ones on the spot and hand the
    rest to the people in their chain. A request that cannot be routed stays a draft, with the reason in the result.
    """
    if submit and not tenant and not dry_run:
        raise ValueError("the company is needed to submit requests")
    if not dry_run:
        # one run at a time per company; the lock is released when this transaction ends
        lock(db)
    requests, skipped = plan(db, as_of, location=location, restock=restock)
    result = RunResult(as_of=as_of, dry_run=dry_run, run_id=uuid.uuid4().hex[:8], requests=requests, skipped=skipped)
    if dry_run:
        return result

    now = now or datetime.combine(as_of, business_now().astimezone(IST).timetz())
    demand_ids: dict[tuple[str, str], int] = {}
    managed = use_autopilot and tenant is not None and demand_list.is_enabled(db, as_of)
    _project_episodes(db, tenant if managed else None, actor, requests, result, demand_ids, now, location, restock)
    if use_autopilot and (restock is None or restock.requester is None):
        window = combining.window_days(db, as_of)
        for req in requests:
            _combine(db, actor, req, window, as_of, result.combined, demand_ids)
    result.requests = requests = [r for r in requests if r.lines]
    source = "Replenishment" if restock and restock.requester else "Automatic replenishment"
    for req in requests:
        drafts.write(
            db,
            actor,
            req,
            as_of=as_of,
            source_ref=f"replenishment:{as_of}:{result.run_id}",
            justification=f"{source}: {count(len(req.lines), 'item')} at or below their reorder point",
            audit_extra={"run": result.run_id},
        )
        # the restock is demand too: its requirement is recorded where every other source's is (kind `replenishment`,
        # already met by this request, so the store never covers it and no other run buys the same shortfall twice)
        origin_ids = demand_sources.replenishment(
            db,
            actor,
            run_id=result.run_id,
            as_of=as_of,
            request_no=str(req.no),
            lines=[
                {
                    "item_code": line.item_code,
                    "qty": line.stock_qty,
                    "need_by": line.need_by,
                    "location_code": req.location_code,
                    "department_code": req.department,
                }
                for line in req.lines
            ],
        )
        for index, (ln, origin) in enumerate(zip(req.lines, origin_ids, strict=True), start=1):
            demand_id = demand_ids.get((ln.item_code, req.location_code))
            if demand_id is not None:
                demand_list.link(db, actor, demand_id, "requirement", str(origin), "1", "origin", ln.stock_qty)
                demand_list.link(db, actor, demand_id, "request", str(req.no), str(index), "request", ln.stock_qty)
    audit.record(
        db,
        actor,
        "replenishment.run",
        "replenishment",
        result.run_id,
        after=json.loads(
            json.dumps(
                {
                    "as_of": as_of,
                    "requests": [r.no for r in requests],
                    "lines": result.line_count,
                    "combined": result.combined,
                    "total_value": result.total_value,
                    "skipped": len(skipped),
                },
                default=str,
            )
        ),
    )
    db.commit()
    if tenant and managed and demand_ids:
        demand_list.finish_replenishment(db, tenant, list(demand_ids.values()), now=now, submit=submit)
        if submit:
            drafts.record_outcomes(db, requests)  # the managed path submits by itself, so read what happened
    elif submit and tenant:
        drafts.submit(db, tenant, requests, actor, as_of)
    return result


def lock(db: Session) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtext('replenishment'))"))


def _project_episodes(
    db: Session,
    tenant: str | None,
    actor: Actor,
    requests: list[DraftRequest],
    result: RunResult,
    demand_ids: dict[tuple[str, str], int],
    now: datetime,
    location: str | None,
    restock: Restock | None = None,
) -> None:
    open_work = _open_requests(db)
    levels = {(ln.item_code, ln.location_code): ln for ln in stock_levels(db, location=location)}
    existing = demand_list.reorder_episodes(db, location=location)
    for key, open_episode in existing.items():
        stock = levels.get(key)
        if (
            (restock is None or restock.includes(key))
            and key not in open_work
            and stock
            and (stock.policy not in ("minmax", "rop") or _missing_target(stock) is None)
            and shortfall(stock.policy, stock.free, max_qty=stock.max_qty, order_qty=stock.order_qty) <= 0
        ):
            demand_list.close_reorder(db, actor, open_episode, now=now)
    for req in requests:
        admitted = []
        for line in req.lines:
            key = (line.item_code, req.location_code)
            episode = existing.get(key)
            demand_id = demand_list.record(
                db,
                actor,
                kind="reorder_point",
                system="platform",
                ref=f"{key[0]}@{key[1]}",
                line=episode["source_line"] if episode and episode["status"] != "closed" else result.run_id or "",
                case_key=f"reorder:{key[0]}:{result.as_of}",
                item=line.item_code,
                uom=levels[key].uom,
                qty=line.stock_qty,
                need_by=line.need_by,
                location=req.location_code,
                requester=req.requester,
                department=req.department,
                status="pending" if tenant else "submitted",
                disposition=None if tenant else ("to_person" if actor.kind == "user" else "automatic_request"),
            )
            if tenant is None or demand_list.admit_replenishment(db, tenant, demand_id, now=now):
                demand_ids[key] = demand_id
                admitted.append(line)
            else:
                result.skipped.append(Skipped(*key, "Waiting for the demand policy"))
        req.lines = admitted


def summary(result: RunResult) -> dict[str, Any]:
    """The run as plain data for the screen and the command line."""
    reasons: dict[str, int] = {}
    for s in result.skipped:
        key = s.reason.split(" (")[0]
        reasons[key] = reasons.get(key, 0) + 1
    return {
        "dry_run": result.dry_run,
        "as_of": result.as_of.isoformat(),
        "requests": [
            {
                "no": r.no,
                "location": r.location_code,
                "category": r.category_code,
                "priority": r.priority,
                "lines": len(r.lines),
                "total_value": str(r.total_value),
                "route": r.route,
                "route_kind": r.route_kind,
                "outcome": r.outcome,
                "submit_error": r.submit_error,
            }
            for r in result.requests
        ],
        "auto_approved": sum(1 for r in result.requests if r.route_kind == "auto"),
        "needs_approval": sum(1 for r in result.requests if r.route_kind == "approval"),
        "blocked": sum(1 for r in result.requests if r.route_kind == "blocked"),
        "line_count": result.line_count,
        "combined": result.combined,
        "total_value": str(result.total_value),
        "skipped": reasons,
    }
