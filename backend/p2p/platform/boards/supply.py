"""Open order lines still to arrive, read once for the boards that watch deliveries (Operations, Buyer, Manager)."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas import boards as rules
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.platform.boards.common import SUPPLIER, Env, kpi
from p2p.platform.permissions import can
from p2p.platform.rows import rows as _rows
from p2p.receiving import goods, kinds

RISKS = "#/purchase-orders?tab=late"
RISK_READ = ("po.create", "po.send", "po.approve", "price.view")


def open_lines(env: Env, *, receiving_only: bool = False) -> list[dict[str, Any]]:
    """Open order lines with their due date (promised, else needed), what is left at the order price, and whether they
    feed a production order. Receiving counts only goods that have yet to arrive at the store."""
    receiving = ""
    if receiving_only:
        pending = goods.pending_receipt_sql("l.po_no", "l.line_no")
        receiving = f"and ({kinds.IS_SERVICE}) is not true and l.received_qty + ({pending}) < l.qty"
    return _rows(
        env.db,
        f"""
        select l.po_no, l.line_no, l.item_code, l.description, l.need_by, l.promised_date,
               coalesce(l.promised_date, l.need_by) as due, p.supplier_code,
               {SUPPLIER} as supplier, p.ship_to_location, buyer.name as owner,
               round((l.qty - l.received_qty) * l.unit_price, 2) as value,
               b.need_by as build_need_by, b.need_by is not null as feeds_build
        from po_line l join po p on p.no = l.po_no join supplier s on s.code = p.supplier_code
        {kinds.SERVICE_JOINS if receiving_only else ""}
        left join org_user buyer on buyer.code = p.buyer
        left join lateral (
            select min(m.need_by) as need_by from material_request_buy mb
            join material_request_line ml on ml.id = mb.mr_line_id
            join material_request m on m.no = ml.mr_no
            where mb.request_no = l.request_no and mb.request_line_no = l.request_line_no and mb.qty > 0
        ) b on true
        where l.status = any(:line_states) and l.received_qty < l.qty
          and p.status = any(:order_states)
          {receiving}
        order by coalesce(l.promised_date, l.need_by) nulls last, l.po_no, l.line_no
        """,  # noqa: S608 - a fixed fragment
        line_states=list(rules.DELIVERY_LINE_STATES),
        order_states=list(rules.DELIVERY_ORDER_STATES),
    )


def at_risk(env: Env, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in lines if rules.delivery_at_risk(r["due"], r["promised_date"], r["need_by"], env.today)]


def visible_risks(env: Env, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        r
        for r in at_risk(env, lines)
        if any(can(env.db, env.uid, right, location=r["ship_to_location"]) for right in RISK_READ)
    ]


def feeds_build_soon(env: Env, line: dict[str, Any]) -> bool:
    soon = env.today + timedelta(days=rules.PRODUCTION_SOON_DAYS)
    return bool(line["build_need_by"] and line["build_need_by"] <= soon)


def risk_figure(
    env: Env, lines: list[dict[str, Any]], *, label: str, by_value: bool = False, with_value: bool = True
) -> dict[str, str]:
    """Open lines overdue or promised after their need-by, as count and value; red when one feeds a build within 10
    days (for the buyer, amber otherwise)."""
    risky = visible_risks(env, lines)
    value = sum((r["value"] or Decimal(0) for r in risky), Decimal(0))
    shown = f"{len(risky)} · {format_inr(value)}" if risky and with_value else str(len(risky))
    soon = any(feeds_build_soon(env, r) for r in risky)
    tone = rules.RED if soon else ("" if by_value else rules.AMBER) if risky else ""
    if risky:
        overdue = sum(1 for r in risky if r["due"] and r["due"] < env.today)
        sub = f"{overdue} overdue, {len(risky) - overdue} promised late"
        if with_value:
            sub = f"{count(len(risky), 'line')}: {sub} · outstanding value before GST"
    else:
        sub = "nothing overdue or promised late"
    return kpi("delivery-risk", label, shown, sub, tone, RISKS)
