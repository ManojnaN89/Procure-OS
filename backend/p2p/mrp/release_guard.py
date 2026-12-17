"""The deterministic checks for releasing a completed MRP run."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.quantities import Policy
from p2p.formulas.replenishment import purchase_quantity
from p2p.formulas.sourcing import pick_contract_price
from p2p.formulas.words import count, unit_words
from p2p.mrp.quantities import release_pegs
from p2p.platform import input_policy, tenants
from p2p.requests import drafts, estimates, replenishment
from p2p.sourcing.service import contract_options

RULE = "MRP guard v1"
ACTION = "mrp.release.guard"
AUTO = "mrp_auto_release"
ITEMS = "mrp_guard_items"
USAGE = "mrp_guard_usage_multiple"
DEMAND = "mrp_guard_demand_changes"
VALUE = "mrp_guard_buy_limit"
LEAD = "mrp_guard_lead_time"

# Same registry rows serve the admin controls and the run's decision.
POLICIES: dict[str, tuple[str, str, str, str, str, int | Decimal | None, int | Decimal | None, tuple[str, ...]]] = {
    AUTO: (
        "app",
        "bool",
        "Release clean MRP runs automatically",
        "Send clean buy shortages to Stores.",
        "false",
        None,
        None,
        (),
    ),
    ITEMS: (
        "app",
        "bool",
        "Check items and bills of materials",
        "Hold for missing or inactive items and BOM errors.",
        "true",
        None,
        None,
        (),
    ),
    USAGE: (
        "app",
        "decimal",
        "Maximum multiple of monthly use",
        "Use six months of stock issues. Enter 0 to skip this check.",
        "3",
        0,
        1000,
        (),
    ),
    DEMAND: (
        "app",
        "bool",
        "Check production order changes",
        "Hold for changed or duplicate orders since the previous run.",
        "true",
        None,
        None,
        (),
    ),
    VALUE: (
        "app",
        "decimal",
        "Planned buy value limit (₹)",
        "Hold if the estimated buy value before tax exceeds this limit.",
        "500000",
        0,
        999999999999,
        (),
    ),
    LEAD: (
        "app",
        "bool",
        "Check supplier lead time",
        "Hold when a buy shortage needs attention from a buyer.",
        "true",
        None,
        None,
        (),
    ),
}


def default(db: Session, key: str) -> str:
    if key == AUTO:
        slug = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
        return "true" if slug in {"apex", "narmada"} else "false"
    return POLICIES[key][4]


def settings_in_force(db: Session) -> dict[str, str]:
    saved: dict[str, str] = dict(
        db.execute(text("select key, value from app_setting where key = any(:keys)"), {"keys": list(POLICIES)})
        .tuples()
        .all()
    )
    return {key: saved.get(key, default(db, key)) for key in POLICIES}


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str


def held(reason: str) -> Decision:
    return Decision("held", f"Held for Operations: {reason}")


def _money(value: Decimal) -> str:
    return "Rs " + format_inr(value, symbol=False).removesuffix(".00")


def _six_months_before(day: date) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 - 6, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def _demand_problem(db: Session, run_id: int, plan: str | None, location: str, refs: list[str]) -> str | None:
    previous = db.execute(
        text("""
        select run_at, parameters from mrp_run
        where id < :id and parameters->>'location' = :loc
          and (plan_no is null or plan_no = :plan)
        order by id desc limit 1
        """),
        {"id": run_id, "loc": location, "plan": plan},
    ).first()
    params = previous.parameters if previous else {}
    orders = refs if plan is not None else sorted(set(refs) | {row["order_no"] for row in params.get("orders", [])})
    since = previous.run_at if previous else None
    changed = db.execute(
        text("""
        select doc_no from (
            select doc_no from demand_change
            where kind in ('production_order', 'production_order_line') and doc_no = any(:orders)
              and case when cast(:last_change as bigint) is null then applied_at > :since else id > :last_change end
            union all
            select entity_id as doc_no from audit_event
            where entity = 'production_order' and action = 'erp.plan_change' and entity_id = any(:orders) and at > :since
        ) changes order by doc_no limit 1
        """),
        {"orders": orders, "since": since, "last_change": params.get("last_demand_change")},
    ).scalar()
    if changed:
        return f"production order {changed} changed since the previous run."
    repeated = db.execute(
        text("""
        select d.no from demand_import i
        join audit_event a on a.entity = 'demand_import' and a.entity_id = i.id::text and a.action = 'demand.import'
        cross join lateral jsonb_array_elements_text(
            coalesce(i.files->'production_order'->'duplicate_orders', '[]'::jsonb) ||
            coalesce(i.files->'production_order_line'->'duplicate_orders', '[]'::jsonb)
        ) as d(no)
        join production_order p on p.order_no = d.no
        where d.no = any(:orders) and case
            when cast(:last_import as bigint) is not null then i.id > :last_import
            when cast(:since as timestamptz) is not null then a.at > :since
            else i.id >= p.import_id end
        order by i.id, d.no limit 1
        """),
        {"orders": orders, "since": since, "last_import": params.get("last_demand_import")},
    ).scalar()
    return f"production order {repeated} has a duplicate in the demand import." if repeated else None


def _items(db: Session, codes: list[str], location: str) -> dict[str, dict[str, Any]]:
    return {
        row["code"]: dict(row)
        for row in db.execute(
            text("""
            select i.code, i.active, i.standard_price, i.purchase_uom, coalesce(i.base_uom, 'NOS') as base_uom,
                   i.pack_size, i.moq, i.attributes, u.factor,
                   coalesce(il.lead_days_override, i.default_lead_days) as lead_days
            from item i
            left join item_location il on il.item_code = i.code and il.location_code = :loc
            left join uom_conversion u on u.item_code = i.code and u.from_uom = i.purchase_uom and u.to_uom = i.base_uom
            where i.code = any(:codes)
            """),
            {"codes": codes, "loc": location},
        ).mappings()
    }


def items(db: Session, codes: list[str], location: str) -> dict[str, dict[str, Any]]:
    """The item facts the purchase sizing reads (unit, conversion, pack, minimum order, lead time at the place)."""
    return _items(db, codes, location)


def purchase_groups(
    line: dict[str, Any], item: dict[str, Any], inputs: Policy, whole: bool
) -> tuple[str, list[tuple[Decimal, Any]]] | None:
    """The purchases the store check will make for one MRP buy line: one per project, in the item's purchase unit and
    sized to its pack and minimum order, each with its earliest need. None when the unit has no valid conversion."""
    unit, factor = drafts.purchase_unit(item)
    if factor <= 0:
        return None
    groups: dict[str | None, tuple[Decimal, Any]] = {}
    for _, peg, qty in release_pegs(line["pegs"], whole):
        project, need = peg["project_code"], peg.get("need_on", line["need_on"])
        group_qty, group_need = groups.get(project, (Decimal(0), need))
        groups[project] = (group_qty + qty, min(group_need, need))
    sized = [
        (
            purchase_quantity(
                group_qty,
                base_per_purchase_unit=factor,
                moq=Decimal(item["moq"] or 0),
                whole=inputs.whole(item["base_uom"], item["attributes"]),
                whole_purchase=inputs.whole(unit),
            ),
            need,
        )
        for group_qty, need in groups.values()
    ]
    return unit, sized


def _buy_checks(
    db: Session,
    buys: list[dict[str, Any]],
    items: dict[str, dict[str, Any]],
    snapshot: dict[str, Any],
    limit: Decimal,
    lead_check: bool,
) -> tuple[Decimal, str | None]:
    day, location = snapshot["business_date"], snapshot["location"]
    calendar = BusinessCalendar(
        frozenset(snapshot["calendar"]["holidays"]),
        frozenset(set(range(7)) - set(snapshot["calendar"]["working_weekdays"])),
    )
    total = Decimal("0.00")
    timing = None
    inputs = input_policy.load(db)
    whole_items = {item["code"] for item in snapshot["items"] if item["whole_numbers_only"]}
    for line in buys:
        code = line["item_code"]
        item = items[code]
        sized = purchase_groups(line, item, inputs, code in whole_items)
        if sized is None:
            return total, f"{code} needs a valid purchase unit conversion."
        unit, groups = sized
        for quantity, need in groups:
            estimate = estimates.for_item(db, code, unit, quantity, day, item["standard_price"], location)
            if estimate is None:
                return total, f"{code} has no price to check against the buy limit."
            total += round_money(quantity * estimate.price)
            if lead_check and timing is None:
                contract = pick_contract_price(contract_options(db, code, unit, day, location), quantity)
                lead = contract.lead_days if contract and contract.lead_days is not None else item["lead_days"]
                available = working_days_between(day, need, calendar)
                if lead is None:
                    timing = f"supplier lead time is missing for {code}."
                elif available < lead or need < day:
                    timing = f"{code} needed in {count(available, 'working day')}, supplier lead time {lead}."
    if total > limit:
        return total, f"total {_money(total)} is above the {_money(limit)} limit."
    return total, timing


def check(
    db: Session,
    run_id: int,
    plan: str | None,
    snapshot: dict[str, Any],
    lines: list[dict[str, Any]],
    controls: dict[str, str],
) -> Decision:
    location = snapshot["location"]
    codes = sorted({row["code"] for row in snapshot["items"]} | {line["item_code"] for line in lines})
    items = _items(db, codes, location)
    for code in codes:
        if code not in items:
            return held(f"item {code} is missing.")
        if controls[ITEMS] == "true" and not items[code]["active"]:
            return held(f"item {code} is inactive.")
    multiplier = Decimal(controls[USAGE])
    planned = [line for line in lines if line["planned_qty"] > 0]
    without_history = set()
    if multiplier:
        day = snapshot["business_date"]
        usage = replenishment.recent_usage(db, day, {location}, start=_six_months_before(day))
        for line in planned:
            code = line["item_code"]
            used = usage.get((code, location))
            if used is None:
                without_history.add(code)
            elif line["planned_qty"] * 6 > multiplier * used:
                return held(
                    f"{code} planned quantity {format_qty(line['planned_qty'])} {unit_words(line['uom'])} exceeds "
                    f"{format_qty(multiplier)}× its average monthly use of {format_qty(round(used / 6, 4))} {unit_words(line['uom'])}."
                )
    skipped = (
        f" Quantity check skipped for {count(len(without_history), 'item')} with no usage history."
        if without_history
        else ""
    )
    if controls[DEMAND] == "true":
        if problem := _demand_problem(db, run_id, plan, location, [row["ref"] for row in snapshot["demands"]]):
            return held(problem + skipped)
    buys = [line for line in planned if line["make_or_buy"] == "buy"]
    if not buys:
        return Decision("covered", "No buy shortages to release." + skipped)
    lead_check = controls[LEAD] == "true"
    total, problem = _buy_checks(db, buys, items, snapshot, Decimal(controls[VALUE]), lead_check)
    if problem:
        return held(problem + skipped)
    if any(line["disposition"] == "held_by_fence" for line in buys):
        return held("the planning time fence holds some buy shortages." + skipped)
    checks = 1 + sum((controls[ITEMS] == "true", bool(multiplier), controls[DEMAND] == "true", lead_check))
    summary = f"Released automatically: {count(len(buys), 'buy line')}, {_money(total)}."
    if without_history:
        summary += skipped + f" All other checks passed ({RULE})."
    else:
        summary += f" All {count(checks, 'check')} passed ({RULE})."
    return Decision("released", summary)
