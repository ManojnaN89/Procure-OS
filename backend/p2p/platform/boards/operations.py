"""The Operations board (planner, store and quality): will production run, what arrives today, what is held.

Production orders and their parts come from the plan tracker; shortages, holds and deliveries from their own services.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas import boards as rules
from p2p.formulas.words import count
from p2p.platform import plan_tracker
from p2p.platform.boards.common import SUPPLIER, Env, Row, day, inr, joined, kpi, rec, short_place
from p2p.platform.boards.supply import open_lines
from p2p.platform.rows import rows as _rows
from p2p.receiving import quality
from p2p.requests import replenishment, shortages

PLAN = "#/plan-tracker"
READINESS_WEEKS = 13
SERIES = [
    {"key": "in_stock", "label": "in stock", "color": "#1F7A44"},
    {"key": "on_way", "label": "ordered or in progress", "color": "#2F64A8"},
    {"key": "store", "label": "waiting for the store", "color": "#798B99"},
    {"key": "short", "label": "short", "color": "#B42318"},
    {"key": "unplanned", "label": "not planned (MRP not run)", "color": "#D9A441"},
]


@dataclass
class Plan(plan_tracker.ProductionCover):
    unplanned: int = 0

    @property
    def parts(self) -> int:
        return self.in_stock + self.on_way + self.store + self.short + self.unplanned


def bill_parts(env: Env, product: str) -> int:
    """The component lines of a product's bill of materials, every level, for an order the MRP has not planned yet."""
    found = _rows(
        env.db,
        """
        with recursive tree(item, depth) as (
            select cast(:p as text), 0
            union all
            select l.component_item_code, t.depth + 1 from tree t
            join bom b on b.parent_item_code = t.item and b.status = 'active'
            join bom_line l on l.bom_id = b.id
            where t.depth < 8
        )
        select count(*) - 1 as n from tree
        """,
        p=product,
    )
    return max(int(found[0]["n"]), 0) if found else 0


def plans(env: Env) -> list[Plan]:
    out = []
    _, coverage = plan_tracker.lines_and_cover(env.db, env.today)
    for cover in coverage:
        plan = Plan(**vars(cover))
        if not plan.planned:
            plan.unplanned = bill_parts(env, plan.product_code)
        out.append(plan)
    return out


def place_names(env: Env) -> dict[str, str]:
    return {r["code"]: short_place(str(r["name"])) for r in _rows(env.db, "select code, name from location")}


# ---- the key figures ------------------------------------------------------------------------------------------------


def at_risk_figure(env: Env, all_plans: list[Plan]) -> dict[str, str]:
    horizon = env.today + timedelta(days=rules.RISK_HORIZON_DAYS)
    risky = [p for p in all_plans if p.at_risk(env.today)]
    tone = rules.worst(*(rules.build_tone(p.need_by, env.today, env.calendar) for p in risky))
    if risky:
        first = min(risky, key=lambda p: p.need_by)
        sub = f"first starts {day(first.need_by, env.today)} · {first.no}"
    else:
        later = min((p.need_by for p in all_plans if p.need_by > horizon), default=None)
        sub = "no uncovered orders due within 14 days" + (f" · next {day(later, env.today)}" if later else "")
    return kpi("production-risk", "Production orders at risk", str(len(risky)), sub, tone, f"{PLAN}?filter=risk")


def shortage_rows(env: Env) -> list[dict[str, Any]]:
    """Confirmed short lines nobody is buying yet (no request, not covered by supply)."""
    rows = [r for r in shortages.listing(env.db) if not r["request_no"] and not r["covered"]]
    leads = {
        r["code"]: r["default_lead_days"]
        for r in _rows(env.db, "select code, default_lead_days from item where code = any(:c)",
                       c=sorted({r["item_code"] for r in rows}))
    }  # fmt: skip
    for r in rows:
        lead = leads.get(r["item_code"])
        r["tone"] = rules.RED if lead is not None and (r["need_by"] - env.today).days < lead else rules.AMBER
    return rows


def shortage_figure(env: Env, rows: list[dict[str, Any]], all_plans: list[Plan]) -> dict[str, str]:
    unplanned = sorted({p.location for p in all_plans if not p.planned})
    if rows:
        sub = f"first needed {day(min(r['need_by'] for r in rows), env.today)} · raise the requests"
    elif unplanned:
        sub = f"{joined([place_names(env).get(c, c) for c in unplanned])} not checked: MRP has not run"
    else:
        sub = "every confirmed shortage has a request"
    tone = rules.worst(*(r["tone"] for r in rows))
    return kpi("shortages", "Shortages nobody is buying", str(len(rows)), sub, tone,
               "#/material-planning/shortages?filter=waiting")  # fmt: skip


def deliveries_figure(env: Env, lines: list[dict[str, Any]]) -> dict[str, str]:
    late = [r for r in lines if r["due"] and r["due"] < env.today]
    today = [r for r in lines if r["due"] == env.today]
    tone = rules.RED if any(r["feeds_build"] for r in late) else rules.AMBER if late else ""
    if late:
        sub = f"oldest due {day(min(r['due'] for r in late), env.today)} · {late[0]['supplier']}"
    elif lines:
        nxt = lines[0]
        when = f"due {day(nxt['due'], env.today)}" if nxt["due"] else "date not promised yet"
        sub = f"next: {nxt['supplier']}, {when}"
    else:
        sub = "no open deliveries"
    return kpi("deliveries", "Deliveries late or due today", f"{len(late)} late · {len(today)} today", sub, tone,
               "#/goods-receipt/inbound")  # fmt: skip


def held(env: Env) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Open holds with their value at standard price, and held batches expiring within 30 days."""
    holds = [h for h in quality.holds(env.db) if h["left_qty"] > 0]
    prices = {
        r["code"]: r["standard_price"]
        for r in _rows(env.db, "select code, standard_price from item where code = any(:c)",
                       c=sorted({h["item_code"] for h in holds}))
    }  # fmt: skip
    for h in holds:
        price = prices.get(h["item_code"])
        h["value"] = h["left_qty"] * price if price else None
        h["age"] = (env.today - h["held_at"].date()).days
    expiring = _rows(
        env.db,
        """
        select l.id, l.item_code, i.name as item_name, l.batch_no, l.expiry_date, l.location_code from stock_lot l
        join item i on i.code = l.item_code
        where l.status in ('quarantine', 'blocked') and l.expiry_date between :t and :e
        order by l.expiry_date
        """,
        t=env.today,
        e=env.today + timedelta(days=rules.EXPIRY_DAYS),
    )
    return holds, expiring


def held_figure(env: Env, holds: list[dict[str, Any]], expiring: list[dict[str, Any]]) -> dict[str, str]:
    oldest = max((h["age"] for h in holds), default=0)
    tone = rules.worst(
        rules.age_tone(oldest, rules.HOLD_AMBER_DAYS, rules.HOLD_RED_DAYS), rules.AMBER if expiring else ""
    )
    values = [h["value"] for h in holds]
    value = f" · {inr(sum(values, Decimal(0)))}" if holds and all(v is not None for v in values) else ""
    shown = count(len(holds), "lot") + value if holds else "0"
    if expiring:
        sub = f"{expiring[0]['item_name']} batch expires {day(expiring[0]['expiry_date'], env.today)}"
    elif holds:
        sub = f"oldest on hold {count(oldest, 'day')}"
    else:
        sub = "nothing in quarantine or blocked"
    return kpi("held", "Stock on hold", shown, sub, tone, "#/inventory/held")


# ---- the queue ------------------------------------------------------------------------------------------------------


def own_rows(env: Env, all_plans: list[Plan], short: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[Row]:
    out: list[Row] = []
    names = place_names(env)
    if env.can("mrp.run"):
        by_place: dict[str, list[Plan]] = defaultdict(list)
        for p in all_plans:
            if not p.planned:
                by_place[p.location].append(p)
        for place, group in sorted(by_place.items()):
            first = min(p.need_by for p in group)
            out.append(Row(
                title=f"Run and release the {names.get(place, place)} MRP",
                detail=f"{count(len(group), 'production order')} loaded from the ERP",
                links=[{"no": p.no, "href": f"{PLAN}?plan={p.no}"} for p in group],
                reason="Not planned", tone=rules.AMBER, when=day(first, env.today), note="first need-by",
                action="Run MRP", icon="sitemap", href="#/material-planning/runs", since=None,
            ))  # fmt: skip
    if env.can("material.manage"):
        build_for_check = {
            check: p.need_by
            for p in sorted(all_plans, key=lambda p: p.need_by, reverse=True)
            if p.at_risk(env.today)
            for check in p.store_checks
        }
        for r in _rows(
            env.db,
            "select c.no, m.no as mr_no, m.order_no, m.need_by, c.created_at, "
            "(select count(*) from stock_check_line l where l.check_id = c.id) as parts, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.from_stock > 0) as set_aside, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short "
            "from stock_check c join material_request m on m.no = c.mr_no where c.status = 'proposed' order by m.need_by",
        ):
            build = build_for_check.get(r["no"])
            tone = rules.build_tone(build, env.today, env.calendar) if build is not None else ""
            out.append(Row(
                title=f"Store check: {r['mr_no']}", record=r["no"], href=f"#/store-check/{r['no']}",
                detail=f"{r['order_no']} · {count(int(r['parts']), 'part')}, {r['set_aside']} from stock"
                + (f", {r['short']} provisionally short" if r["short"] else ""),
                reason="Store check", tone=tone, priority_date=build, when=day(r["need_by"], env.today),
                note="issue from", action="Confirm",
                icon="clipboard-check", since=r["created_at"].date(),
            ))  # fmt: skip
    if env.can("grn.create"):
        for r in lines:
            if r["due"] and r["due"] <= env.today:
                late = r["due"] < env.today
                out.append(Row(
                    title=f"{'Late' if late else 'Due today'}: {r['description'] or r['item_code']}",
                    record=r["po_no"], href=f"#/goods-receipt/inbound?po={r['po_no']}", detail=r["supplier"],
                    reason="Late delivery" if late else "Receive today", tone=rules.RED if late else "",
                    when=day(r["due"], env.today), note="due", action="Receive", icon="truck-delivery", since=r["due"],
                ))  # fmt: skip
    if env.can("grn.inspect"):
        for r in _rows(
            env.db,
            f"select g.no, g.po_no, g.created_at, {SUPPLIER} as supplier from goods_receipt g "  # noqa: S608 - a fixed fragment
            "join po p on p.no = g.po_no join supplier s on s.code = p.supplier_code "
            "where g.status = 'posted' and g.inspection_status = 'pending' order by g.created_at",
        ):
            age = (env.today - r["created_at"].date()).days
            out.append(Row(
                title=f"Inspect goods from {r['supplier']}", record=r["no"],
                href=f"#/quality-inspection/pending/{r['no']}", detail=f"for {r['po_no']}", reason="Inspection",
                tone=rules.age_tone(age, 2), when=count(age, "day"), note="waiting", action="Inspect",
                icon="shield-check", since=r["created_at"].date(),
            ))  # fmt: skip
    if env.can("stock.view", "material.manage"):
        for r in short:
            out.append(Row(
                title=f"Short: {r['item_name']}", record=r["mr_no"],
                href=f"#/material-planning/shortages?filter=waiting&search={r['mr_no']}",
                detail=f"{r['short_qty']} {r['uom']} for {r['order_no']}", reason="No request yet", tone=r["tone"],
                when=day(r["need_by"], env.today), note="need-by", action="Raise request", icon="alert-triangle",
                since=r["need_by"],
            ))  # fmt: skip
    return out


# ---- recommendations and the chart -------------------------------------------------------------------------------


def recommendations(env: Env, all_plans: list[Plan], holds: list[dict[str, Any]],
                    expiring: list[dict[str, Any]]) -> list[dict[str, str]]:  # fmt: skip
    out = []
    week = [p for p in all_plans if p.at_risk(env.today)]
    if week:
        short = sum(p.short for p in week)
        on_way = sum(p.on_way - p.on_order for p in week)
        store = sum(p.store for p in week)
        unplanned = sum(not p.planned for p in week)
        reasons = [f"{count(n, noun)} {stage}" for n, noun, stage in (
            (store, "part", "waiting for the store"), (short, "part", "short"),
            (on_way, "part", "still being bought"), (unplanned, "order", "not planned"),
        ) if n]  # fmt: skip
        out.append(rec("Production cover", f"{count(len(week), 'production order')} not covered",
                       f"{joined([p.no for p in week])}: {', '.join(reasons)}.",
                       "Open Plan tracker", f"{PLAN}?filter=risk"))  # fmt: skip
    if env.can("stock.view", "replenishment.run"):
        drafts, _ = replenishment.plan(env.db, env.today)
        lines = [line for d in drafts for line in d.lines]
        if lines:
            value = sum((line.value for line in lines), Decimal(0))
            out.append(rec("Reorder plan", f"{count(len({line.item_code for line in lines}), 'item')} · {inr(value)}",
                           "At or below their reorder point, with no request open for them.", "Review the list",
                           "#/inventory/reorder"))  # fmt: skip
    if expiring:
        lot = expiring[0]
        days = (lot["expiry_date"] - env.today).days
        out.append(rec("Held or expiring", f"Expires in {count(days, 'day')}",
                       f"{lot['item_name']}, batch {lot['batch_no']}, is on hold.", "Open held stock",
                       "#/inventory/held"))  # fmt: skip
    elif holds:
        oldest = max(holds, key=lambda h: h["age"])
        out.append(rec("Held stock", f"{count(len(holds), 'lot')} on hold",
                       f"Oldest: {oldest['item_name']}, {count(oldest['age'], 'day')}. Decide: release, return or scrap.",
                       "Open held stock", "#/inventory/held"))  # fmt: skip
    return out[:4]


def readiness_chart(env: Env, all_plans: list[Plan]) -> dict[str, Any]:
    weeks = rules.weeks_from(env.today, READINESS_WEEKS)
    last = weeks[-1] + timedelta(days=6)
    names = place_names(env)
    bars: list[dict[str, Any]] = [
        {
            "week": rules.week_start(p.need_by).isoformat(), "label": p.no,
            "caption": f"{names.get(p.location, p.location)} · {p.parts or 'no bill of materials'}",
            "values": {s["key"]: getattr(p, s["key"]) for s in SERIES},
        }
        for p in sorted(all_plans, key=lambda p: (p.need_by, p.no)) if env.today <= p.need_by <= last
    ]  # fmt: skip
    used = {key for bar in bars for key, value in bar["values"].items() if value}
    return {
        "key": "readiness", "kind": "weeks", "title": "Material readiness by need-by week",
        "sub": f"parts per production order, next {READINESS_WEEKS} weeks", "unit": "parts",
        "weeks": [w.isoformat() for w in weeks], "series": [s for s in SERIES if s["key"] in used], "bars": bars,
        "empty": "" if bars else "No production order is due in the next 13 weeks.",
    }  # fmt: skip


def headline(env: Env, all_plans: list[Plan], figures: list[dict[str, str]]) -> str:
    if not env.may_read("plan"):
        return "Production plan is not visible to your role."
    names = place_names(env)
    risky = int(figures[0]["value"])
    unplanned: dict[str, int] = defaultdict(int)
    for p in all_plans:
        if not p.planned:
            unplanned[names.get(p.location, p.location)] += 1
    planned_at = sorted({names.get(p.location, p.location) for p in all_plans if p.planned})
    parts = []
    if risky:
        parts.append(
            f"{count(risky, 'production order')} in the next 14 days {'is' if risky == 1 else 'are'} not covered."
        )
    for place in planned_at:
        mine = [p for p in all_plans if p.planned and names.get(p.location, p.location) == place]
        buying = sum(p.on_way - p.on_order + p.short for p in mine)
        store = sum(p.store for p in mine)
        stages = [f"{count(n, 'part')} {stage}" for n, stage in (
            (store, "waiting for the store"), (buying, "still being bought"),
        ) if n]  # fmt: skip
        parts.append(
            f"{place}'s planned builds have {', '.join(stages)}."
            if stages
            else f"{place}'s planned builds are covered."
        )
    for place, n in sorted(unplanned.items()):
        parts.append(f"{place}'s {count(n, 'production order')} {'has' if n == 1 else 'have'} no plan yet.")
    if not parts:
        parts.append("No production order is open." if not all_plans else "Every production order is covered.")
    return " ".join(parts)


def board(env: Env) -> dict[str, Any]:
    may_read_plan = env.may_read("plan")
    all_plans = plans(env) if may_read_plan else []
    short = shortage_rows(env) if env.can("stock.view", "material.manage") else []
    lines = open_lines(env)
    holds, expiring = held(env) if env.can("stock.view") else ([], [])
    figures = [
        at_risk_figure(env, all_plans),
        shortage_figure(env, short, all_plans),
        deliveries_figure(env, lines),
        held_figure(env, holds, expiring),
    ]
    return {
        "headline": headline(env, all_plans, figures),
        "action": {"label": "Open Plan tracker", "href": PLAN} if may_read_plan else None,
        "kpis": figures if may_read_plan else figures[1:],
        "rows": own_rows(env, all_plans, short, lines),
        "recommendations": recommendations(env, all_plans, holds, expiring),
        "charts": [readiness_chart(env, all_plans)] if may_read_plan else [],
    }
