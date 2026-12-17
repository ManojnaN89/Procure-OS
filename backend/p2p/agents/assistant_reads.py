"""Read the same facts the corresponding work screens show."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any, Literal

from pydantic import Field
from sqlalchemy.orm import Session

from p2p.agents.tools import Tool, ToolFn, ToolRegistry
from p2p.ai_steps.prompts import ModelOutput
from p2p.formulas.calendar import business_today
from p2p.invoices.track import Reader
from p2p.platform import input_policy, permissions
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.platform.sod import Actor


class NoParams(ModelOutput):
    pass


class Days(ModelOutput):
    days: int | None = Field(
        default=None,
        ge=0,
        le=input_policy.DUE_VIEW_WINDOW_MAX,
        description="Calendar days from the business date. Omit to use the screen's default window.",
    )


class PaymentWindow(Days):
    this_week: bool = Field(default=False, description="Use the rest of this business week instead of a day count")


class RecordQuery(ModelOutput):
    kind: Literal["supplier", "rfq"]
    query: str = Field(
        min_length=1, max_length=120, description="Supplier name or RFQ item name/code, without other words"
    )


class ProductionWindow(ModelOutput):
    week: Literal["this", "next"] | None = Field(
        default=None, description="Which week to show, or all plans if omitted"
    )


class DeliveryQuery(ModelOutput):
    kind: Literal["risk", "arrivals"]


def _limited(key: str, records: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    return {"count": len(records), "shown": min(len(records), limit), key: records[:limit]}


@dataclass
class Reads:
    ctx: TenantContext
    limit: int

    def invoice_blocks(self, db: Session, p: NoParams, actor: Actor) -> dict[str, Any]:
        from p2p.platform import invoice_api  # noqa: PLC0415

        reader = Reader(db, self.ctx.user_id)
        blocked = [
            {
                "id": r["id"],
                "supplier": r["supplier"],
                "supplier_code": r["supplier_code"],
                "cause": r["block_why"]["cause"],
                "reason": r["reason"],
                "next_action": r["next_action"],
            }
            for r in invoice_api.list_invoices(db, self.ctx, status="blocked")
            if reader.has("invoice", r["id"], *permissions.INVOICES)
        ]
        return _limited("blocked_invoices", blocked, self.limit)

    def payments_due(self, db: Session, p: PaymentWindow, actor: Actor) -> dict[str, Any]:
        from p2p.platform import payment_api  # noqa: PLC0415

        day = business_today()
        days = 6 - day.weekday() if p.this_week else p.days
        result = payment_api.due(db, self.ctx, on=day.isoformat(), window=str(days) if days is not None else None)
        keys = ("invoice", "po_no", "supplier", "supplier_code", "pay_by", "discount_until", "net")
        reader = Reader(db, self.ctx.user_id)
        actions = ("payment.view", "payment.approve")
        due = [
            {k: r.get(k) for k in keys}
            for r in result["due"]
            if reader.has("invoice" if r["invoice"] else "po", r["invoice"] or r["po_no"], *actions)
        ]
        held = [r for r in result["held"] if reader.has("invoice", r["item"], *actions)]
        return {
            "as_of": day,
            "through": day + timedelta(days=days) if days is not None else None,
            **_limited("payments_due", due, self.limit),
            "held": held[: self.limit],
        }

    def msme_deadlines(self, db: Session, p: Days, actor: Actor) -> dict[str, Any]:
        from p2p.platform import reconciliation_api  # noqa: PLC0415

        result = reconciliation_api.msme(db, self.ctx, within=p.days)
        reader = Reader(db, self.ctx.user_id)
        visible = [r for r in result["invoices"] if reader.has("invoice", r["invoice"], *reconciliation_api.BOOKS)]
        return {
            "as_of": result["as_of"],
            "within": result["within"],
            **_limited("msme_invoices", visible, self.limit),
        }

    def production_readiness(self, db: Session, p: ProductionWindow, actor: Actor) -> dict[str, Any]:
        from p2p.platform import demand_api  # noqa: PLC0415

        permissions.need_screen(db, self.ctx.user_id, "plan")
        result = demand_api.plan_readiness(db, self.ctx)
        plans = sorted(
            (row for row in result["rows"] if row["kind"] == "production_order"),
            key=lambda row: (row["need_by"], row["plan_no"]),
        )
        window = {}
        if p.week:
            today = business_today()
            start = today - timedelta(days=today.weekday()) + timedelta(weeks=int(p.week == "next"))
            end = start + timedelta(days=6)
            window = {"from": start.isoformat(), "through": end.isoformat()}
            plans = [row for row in plans if window["from"] <= row["need_by"] <= window["through"]]
        return {"as_of": result["as_of"], **window, **_limited("production_plans", plans, self.limit)}

    def automation_levels(self, db: Session, p: NoParams, actor: Actor) -> dict[str, Any]:
        from p2p.platform import setup_api  # noqa: PLC0415

        permissions.need_any(db, self.ctx.user_id, "admin.settings")
        result = setup_api.list_automation(db, self.ctx)
        keys = ("label", "level", "locked", "value_cap")
        return {
            "emergency_stop": result["kill_switch"],
            "automation_levels": [{k: row[k] for k in keys} for row in result["decisions"]],
        }

    def find_records(self, db: Session, p: RecordQuery, actor: Actor) -> dict[str, Any]:
        from p2p.platform import ui_api  # noqa: PLC0415

        query = p.query.strip()
        if not query:
            return {"error": "Give a supplier name or the item on the RFQ."}
        if p.kind == "supplier":
            permissions.need_screen(db, self.ctx.user_id, "suppliers")
            found = [r for r in ui_api.search(db, self.ctx, query) if r["type"] == "vendor"]
            return {"matching_suppliers": [{"code": r["id"], "supplier": r["label"]} for r in found]}
        permissions.need_screen(db, self.ctx.user_id, "quotations")
        reader = Reader(db, self.ctx.user_id)
        # Use a literal substring so a search term cannot act as a wildcard.
        found = rows(
            db,
            "select distinct q.no, q.status, l.description as item from rfq q join rfq_line l on l.rfq_no = q.no "
            "where strpos(lower(l.description), lower(:q)) > 0 or lower(l.item_code) = lower(:q) order by q.no, l.description",
            q=query,
        )
        visible = [r for r in found if reader.has("rfq", r["no"], *permissions.SCREENS["quotations"])]
        return _limited("matching_rfqs", visible, self.limit)

    def company_readiness(self, db: Session, p: NoParams, actor: Actor) -> dict[str, Any]:
        from p2p.platform import company_api  # noqa: PLC0415

        result = company_api.get_readiness(db, self.ctx)
        return {k: v for k, v in result.items() if k != "checks"} | {"checks": result["checks"][: self.limit]}

    def deliveries(self, db: Session, p: DeliveryQuery, actor: Actor) -> dict[str, Any]:
        from p2p.platform import observation_api, ui_api, workspace_api  # noqa: PLC0415

        uid = self.ctx.user_id
        if p.kind == "risk":
            permissions.need_screen(db, uid, "orders_read")
            permissions.need_any(db, uid, "reports.view", "po.approve")
            return _limited("delivery_risks", workspace_api.workspace_delivery_risks(db, self.ctx), self.limit)
        today = business_today()
        start, end = today.isoformat(), (today + timedelta(days=6 - today.weekday())).isoformat()
        if permissions.can_anywhere(db, uid, "plant_operations.view"):
            arrivals = observation_api.read_plant_inbound(db, self.ctx)
        else:
            permissions.need_screen(db, uid, "receiving")
            reader = Reader(db, uid)
            arrivals = [
                {
                    "no": order["id"],
                    "supplier": order["supplier"],
                    "item": line["name"],
                    "plant": order["ship_to"],
                    "due": line["due"],
                    "remaining": line["still_due"],
                    "unit": line["uom"],
                }
                for order in ui_api.goods_waiting(db, self.ctx)
                if reader.has("po", order["id"], *permissions.SCREENS["receiving"])
                for line in order["lines"]
            ]
        due = [row for row in arrivals if row["due"] and start <= row["due"] <= end]
        return {"from": start, "through": end, **_limited("arrivals", due, self.limit)}

    def monthly_price_variance(self, db: Session, p: NoParams, actor: Actor) -> dict[str, Any]:
        from p2p.platform import workspace_api  # noqa: PLC0415

        permissions.need_any(db, self.ctx.user_id, "price.view")
        return workspace_api.workspace_price_variance(db, self.ctx)


def _under_permissions(
    fn: ToolFn, clean: Callable[[Any], Any], db: Session, params: ModelOutput, actor: Actor
) -> dict[str, Any]:
    try:
        result: dict[str, Any] = clean(fn(db, params, actor))
        return result
    except permissions.Refused as exc:
        return {"refusal": exc.detail}


def register(registry: ToolRegistry, ctx: TenantContext, limit: int, clean: Callable[[Any], Any]) -> None:
    read = Reads(ctx, limit)
    for name, description, params, fn in (
        (
            "invoice_blocks",
            "Blocked invoices with the cause, detail and next action from the invoice register.",
            NoParams,
            read.invoice_blocks,
        ),
        (
            "payments_due",
            "Payments due in N calendar days or this week, with net payable amounts and held items.",
            PaymentWindow,
            read.payments_due,
        ),
        (
            "msme_deadlines",
            "Unpaid invoices for micro and small suppliers near or past their legal deadline.",
            Days,
            read.msme_deadlines,
        ),
        (
            "production_readiness",
            "Production plans by place and need-by date, with ready, ordered and short counts.",
            ProductionWindow,
            read.production_readiness,
        ),
        (
            "automation_levels",
            "Automation levels, limits and emergency stop in force.",
            NoParams,
            read.automation_levels,
        ),
        (
            "find_records",
            "Find suppliers by name or RFQs by item. Give the exact supplier name or RFQ number in the answer.",
            RecordQuery,
            read.find_records,
        ),
        (
            "company_readiness",
            "Company setup and cutover checks for whether it is ready to go live.",
            NoParams,
            read.company_readiness,
        ),
        (
            "deliveries",
            "Orders at delivery risk, or goods due between today and the end of this week.",
            DeliveryQuery,
            read.deliveries,
        ),
        (
            "monthly_price_variance",
            "This month's accounting purchase price variance calculated from the books.",
            NoParams,
            read.monthly_price_variance,
        ),
    ):
        registry.register(Tool(name, description, params, partial(_under_permissions, fn, clean)))
