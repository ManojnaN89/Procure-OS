"""Where each open production order stands, part by part: the Plan tracker's cards, its list and one order's page.

Read only. For every open production order: the bought parts its released MRP run claimed for it (or the ERP's own
component lines), each part's stage from the records the path keeps (material request line, purchase request line, RFQ
line, PO line, goods receipt), the order's status (not planned, late, at risk, on track) and the next step with who does
it. One order adds the trail (order loaded to ready to build) and its parts. A fixed handful of queries for any number
of orders, never one per order or per part.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.formulas.words import count, place_words
from p2p.mrp.buy_preview import short_name
from p2p.mrp.run_page import day
from p2p.platform import plan_order
from p2p.receiving import quality_steps

ZERO = Decimal(0)
DONE_GROUPS = ("received", "in_stock")
# The groups of the parts table, in the order a person reads them; the bar folds received and in stock together.
GROUPS: tuple[tuple[str, str, str], ...] = (
    ("ordered", "Ordered", "PO made; waiting for the supplier and the goods"),
    ("quoting", "Waiting for quotes", "RFQs out; the buyer awards when the quotes are in"),
    ("not_started", "Not started", "not with a supplier yet"),
    ("received", "Received", "in the store"),
    ("in_stock", "In stock", "set aside for this order, nothing to do"),
)
STATUS = {
    "on_track": "On track",
    "not_planned": "Not planned",
    "at_risk": "At risk",
    "late": "Late",
}
APPROVED = {"approved", "closed", "ordered", "sourced"}
ROLE_WORDS = {"planner": "Planner", "store": "Store", "buyer": "Buyer"}  # who acts when nobody holds the role by name
WAITING_REQUEST = {"submitted", "pending"}


def plant_short(name: str | None, code: str) -> str:
    """'Vadodara fabrication plant and stores' is 'Vadodara'; 'Plant, Chakan (Pune)' is 'Chakan'."""
    return short_name(place_words(name or "").removesuffix(" plant"), code)


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass
class Part:
    """One bought part of one production order, with the records that move it."""

    item_code: str
    item_name: str
    uom: str
    need: Decimal
    to_buy: Decimal | None
    need_by: date | None
    order_by: date | None = None
    from_claim: bool = False
    mr: dict[str, Any] | None = None
    buys: list[dict[str, Any]] = field(default_factory=list)
    rfq: dict[str, Any] | None = None
    pos: list[dict[str, Any]] = field(default_factory=list)
    group: str = "not_started"
    stage: str = ""
    tone: str = "neutral"
    doc: dict[str, str] | None = None
    suppliers: str = ""
    expected: str | None = None
    late: bool = False
    overdue: bool = False

    @property
    def request(self) -> dict[str, Any] | None:
        return self.buys[0] if self.buys else None

    def as_json(self) -> dict[str, Any]:
        return {
            "item_code": self.item_code,
            "item_name": self.item_name,
            "uom": self.uom,
            "need": format_qty(self.need),
            "to_buy": format_qty(self.to_buy) if self.to_buy is not None else None,
            "need_by": _iso(self.need_by),
            "order_by": _iso(self.order_by),
            "group": self.group,
            "stage": self.stage,
            "tone": self.tone,
            "doc": self.doc,
            "suppliers": self.suppliers,
            "expected": self.expected,
            "late": self.late,
            "overdue": self.overdue,
        }


class _Progress:
    """The open production orders (or one) with their parts, loaded in a fixed number of queries."""

    def __init__(self, db: Session, plan_no: str | None, today: date) -> None:
        self.db = db
        self.today = today
        self._people: dict[tuple[str, str], str | None] = {}
        self.orders = self._orders(plan_no)
        self.released, self.drafts = self._runs([str(o["order_no"]) for o in self.orders])
        self.parts: dict[str, list[Part]] = {str(o["order_no"]): [] for o in self.orders}
        self._load_parts()

    # ---- loading ---------------------------------------------------------------------------------

    def _orders(self, plan_no: str | None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            text(
                "select p.id, p.order_no, p.product_code, coalesce(i.name, p.product_code) as item_name, "
                "coalesce(i.base_uom, 'nos') as uom, p.qty, p.need_by, p.location_code, "
                "coalesce(l.name, p.location_code) as plant, d.source, coalesce(d.imported_at, p.created_at) as loaded_at "
                "from production_order p left join item i on i.code = p.product_code "
                "left join location l on l.code = p.location_code left join demand_import d on d.id = p.import_id "
                "where p.status = 'open' and (cast(:plan as text) is null or p.order_no = :plan) "
                "order by p.need_by, p.order_no"
            ),
            {"plan": plan_no},
        ).mappings()
        return [dict(r) for r in rows]

    def _runs(self, order_nos: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """Per order: the latest released run that planned it, and a newer run not released yet."""
        released: dict[str, dict[str, Any]] = {}
        drafts: dict[str, dict[str, Any]] = {}
        if not order_nos:
            return released, drafts
        rows = self.db.execute(
            text("""
            select distinct x.order_no, r.id, r.no, r.status, r.run_at, r.released_at
            from mrp_run r join mrp_line l on l.run_id = r.id
            cross join lateral (
                select l.pegged_order_no as order_no
                union
                select c.entry->>'demand_ref' from jsonb_array_elements(
                    case when jsonb_typeof(l.planning_result->'claims') = 'array'
                    then l.planning_result->'claims' else '[]'::jsonb end) c(entry)
            ) x
            where x.order_no = any(:orders)
            order by x.order_no, r.run_at desc, r.id desc
            """),
            {"orders": order_nos},
        ).mappings()
        by_order: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_order.setdefault(str(row["order_no"]), []).append(dict(row))
        for no, runs in by_order.items():
            done = [r for r in runs if r["status"] == "released"] or [r for r in runs if r["status"] == "superseded"]
            if done:
                released[no] = done[0]
            newer = [
                r
                for r in runs
                if r["status"] not in {"released", "superseded", "cancelled"}
                and (not done or (r["run_at"], r["id"]) > (done[0]["run_at"], done[0]["id"]))
            ]
            if newer:
                drafts[no] = newer[0]
        return released, drafts

    def _load_parts(self) -> None:
        by_id = {int(o["id"]): str(o["order_no"]) for o in self.orders}
        run_of = {no: int(run["id"]) for no, run in self.released.items()}
        lines = self._claims(run_of)
        by_item = {(no, part.item_code): part for (no, _line), part in lines.items()}
        for req in self._requirements(list(by_id), list(set(run_of.values())), list(self.parts)):
            if req["production_order_id"] is not None:
                no = by_id.get(int(req["production_order_id"]))
                claim = None
                planned = by_item.get((no or "", str(req["item_code"])))  # the run's order-by date for an ERP line
            else:
                no = str(req["mrp_demand_ref"])
                if run_of.get(no) != req["mrp_run_id"]:
                    continue  # an older run's line: the order's released run decides
                claim = planned = lines.get((no, int(req["mrp_line_no"] or 0)))
            if no is None:
                continue
            net = req["basis"] == "net" or claim is not None
            self.parts[no].append(
                Part(
                    item_code=str(req["item_code"]),
                    item_name=str(req["item_name"]),
                    uom=str(req["unit"]),
                    need=claim.need if claim else Decimal(req["qty"]),
                    to_buy=Decimal(req["qty"]) if net else None,
                    need_by=claim.need_by if claim else req["need_by"],
                    order_by=planned.order_by if planned else None,
                    mr=req if req["mr_line_id"] is not None else None,
                )
            )
        # parts the run covered from stock (no requirement was released for them), or not released to the store
        for (no, _line), claim in lines.items():
            if claim.item_code not in {p.item_code for p in self.parts[no]}:
                self.parts[no].append(claim)
        self._attach_buys()
        for parts in self.parts.values():
            parts.sort(key=lambda p: (p.order_by or p.need_by or date.max, p.item_code))
            for part in parts:
                self._judge(part)

    def _claims(self, run_of: dict[str, int]) -> dict[tuple[str, int], Part]:
        """The bought lines of each order's released run: what the order needs and what was left to buy for it."""
        if not run_of:
            return {}
        orders_of: dict[int, list[str]] = {}
        for no, run_id in run_of.items():
            orders_of.setdefault(run_id, []).append(no)
        rows = self.db.execute(
            text(
                "select l.run_id, l.line_no, l.item_code, coalesce(l.item_name, i.name, l.item_code) as item_name, "
                "l.uom, l.order_by, l.need_date, l.gross, l.planned_qty, l.pegged_order_no, "
                "l.planning_result->'claims' as claims, l.planning_result->'pegs' as pegs "
                "from mrp_line l left join item i on i.code = l.item_code "
                "where l.run_id = any(:runs) and l.level > 0 and l.make_or_buy = 'buy' order by l.run_id, l.line_no"
            ),
            {"runs": list(orders_of)},
        ).mappings()
        out: dict[tuple[str, int], Part] = {}
        for row in rows:
            for no in orders_of[int(row["run_id"])]:
                part = self._claim(dict(row), no)
                if part is not None:
                    out[(no, int(row["line_no"]))] = part
        return out

    @staticmethod
    def _claim(row: dict[str, Any], no: str) -> Part | None:
        claims, pegs = row["claims"], row["pegs"]
        if isinstance(claims, list):
            mine = [c for c in claims if c.get("demand_ref") == no]
            if not mine:
                return None
            need = sum((Decimal(str(c["qty"])) for c in mine), ZERO)
            dates = sorted(c["need_on"] for c in mine if c.get("need_on"))
            need_by = date.fromisoformat(dates[0]) if dates else row["need_date"]
            to_buy = sum(
                (Decimal(str(p["qty"])) for p in (pegs if isinstance(pegs, list) else []) if p.get("demand_ref") == no),
                ZERO,
            )
        elif row["pegged_order_no"] == no:
            need, need_by, to_buy = Decimal(row["gross"]), row["need_date"], Decimal(row["planned_qty"])
        else:
            return None
        return Part(
            item_code=str(row["item_code"]),
            item_name=str(row["item_name"]),
            uom=str(row["uom"]),
            need=need,
            to_buy=to_buy,
            need_by=need_by,
            order_by=row["order_by"],
            from_claim=True,
        )

    def _requirements(self, order_ids: list[int], run_ids: list[int], order_nos: list[str]) -> list[dict[str, Any]]:
        if not order_ids:
            return []
        rows = self.db.execute(
            text("""
            select q.id, q.production_order_id, q.mrp_run_id, q.mrp_line_no, q.mrp_demand_ref, q.item_code,
                   coalesce(i.name, q.item_code) as item_name, q.qty, q.unit, q.need_by, q.basis,
                   m.id as mr_line_id, m.mr_no, m.status as mr_status, m.need_qty, m.reserved_qty, m.issued_qty,
                   c.no as check_no, c.status as check_status, c.uncovered
            from material_requirement q
            left join item i on i.code = q.item_code
            left join material_request_line m on m.requirement_id = q.id and m.status <> 'cancelled'
            left join lateral (
                select sc.no, sc.status, sl.uncovered from stock_check_line sl
                join stock_check sc on sc.id = sl.check_id
                where sl.mr_line_id = m.id and sc.status <> 'superseded'
                order by sc.id desc limit 1
            ) c on true
            where q.status <> 'cancelled' and (q.production_order_id = any(:ids)
                or (q.mrp_run_id = any(:runs) and q.mrp_demand_ref = any(:nos)))
            order by q.need_by, q.item_code, q.id
            """),
            {"ids": order_ids, "runs": run_ids or [-1], "nos": order_nos},
        ).mappings()
        return [dict(r) for r in rows]

    def _attach_buys(self) -> None:
        """Purchase request lines, RFQs and orders of every part, in four queries."""
        parts = [p for ps in self.parts.values() for p in ps if p.mr]
        mr_lines = [int(p.mr["mr_line_id"]) for p in parts if p.mr]
        if not mr_lines:
            return
        buys: dict[int, list[dict[str, Any]]] = {}
        for row in self.db.execute(
            text(
                "select b.mr_line_id, b.request_no, b.request_line_no, b.qty, r.status, r.owner_code, r.requester "
                "from material_request_buy b join request r on r.no = b.request_no "
                "where b.mr_line_id = any(:ids) and b.qty > 0 order by b.id"
            ),
            {"ids": mr_lines},
        ).mappings():
            buys.setdefault(int(row["mr_line_id"]), []).append(dict(row))
        keys = {(str(b["request_no"]), int(b["request_line_no"])) for rows in buys.values() for b in rows}
        requests = sorted({k[0] for k in keys})
        rfqs = self._rfqs(requests) if requests else {}
        pos = self._pos(requests) if requests else {}
        for part in parts:
            assert part.mr is not None
            part.buys = buys.get(int(part.mr["mr_line_id"]), [])
            if part.to_buy is None and part.buys:
                part.to_buy = sum((Decimal(b["qty"]) for b in part.buys), ZERO)
            mine = [(str(b["request_no"]), int(b["request_line_no"])) for b in part.buys]
            part.pos = [po for key in mine for po in pos.get(key, [])]
            part.rfq = next((rfqs[key] for key in mine if key in rfqs), None)

    def _rfqs(self, requests: list[str]) -> dict[tuple[str, int], dict[str, Any]]:
        rows = self.db.execute(
            text("""
            select l.request_no, l.request_line_no, f.no, f.status, f.due_date, f.buyer,
                   (select count(*) from rfq_supplier s where s.rfq_no = f.no) as asked,
                   (select count(distinct q.supplier_code) from quote q where q.rfq_no = f.no) as quotes
            from rfq_line l join rfq f on f.no = l.rfq_no
            where l.request_no = any(:reqs) and f.status <> 'cancelled'
            order by f.created_at desc, f.no desc
            """),
            {"reqs": requests},
        ).mappings()
        out: dict[tuple[str, int], dict[str, Any]] = {}
        for row in rows:
            out.setdefault((str(row["request_no"]), int(row["request_line_no"])), dict(row))
        names: dict[str, list[str]] = {}
        for rfq_no, name, code in self.db.execute(
            text(
                "select s.rfq_no, coalesce(v.trade_name, v.legal_name), s.supplier_code from rfq_supplier s "
                "left join supplier v on v.code = s.supplier_code where s.rfq_no = any(:rfqs) order by s.supplier_code"
            ),
            {"rfqs": sorted({str(r["no"]) for r in out.values()})},
        ):
            names.setdefault(str(rfq_no), []).append(short_name(name, str(code)))
        for rfq in out.values():
            rfq["suppliers"] = ", ".join(names.get(str(rfq["no"]), []))
        return out

    def _pos(self, requests: list[str]) -> dict[tuple[str, int], list[dict[str, Any]]]:
        rows = self.db.execute(
            text("""
            select refs.request_no, refs.request_line_no, p.no, p.status, p.supplier_code,
                   coalesce(v.trade_name, v.legal_name) as supplier, p.sent_at, p.acknowledged_at,
                   p.buyer, p.created_at, pl.line_no as po_line_no, pl.qty, pl.uom, pl.status as line_status,
                   pl.received_qty, pl.promised_date, pl.need_by,
                   (select g.no from goods_receipt g where g.po_no = p.no and g.reversed_on is null
                    order by g.created_at desc limit 1) as grn
            from (
                select s.po_no, s.po_line_no, s.request_no, s.request_line_no from po_line_source s
                where s.status <> 'cancelled' and s.request_no = any(:reqs)
                union
                select l.po_no, l.line_no, l.request_no, l.request_line_no from po_line l
                where l.status <> 'cancelled' and l.request_no = any(:reqs)
            ) refs
            join po p on p.no = refs.po_no
            join po_line pl on pl.po_no = refs.po_no and pl.line_no = refs.po_line_no
            left join supplier v on v.code = p.supplier_code
            where p.status not in ('cancelled', 'rejected')
            order by p.no
            """),
            {"reqs": requests},
        ).mappings()
        out: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for row in rows:
            out.setdefault((str(row["request_no"]), int(row["request_line_no"])), []).append(dict(row))
        return out

    # ---- one part's stage --------------------------------------------------------------------------

    def _judge(self, part: Part) -> None:
        mr = part.mr
        if mr and mr["mr_status"] == "issued":
            self._set(part, "in_stock", "Issued", "success", _doc(mr["mr_no"], "material-requests"))
        elif part.pos:
            self._ordered(part)
        elif part.rfq:
            rfq = part.rfq
            status = str(rfq["status"])
            stage = (
                "RFQ not sent yet"
                if status in {"draft", "waiting_to_send"}
                else f"{rfq['quotes']} of {rfq['asked']} quotes"
                if status == "sent"
                else "Quotes in · to award"
            )
            self._set(part, "quoting", stage, "warning", _doc(rfq["no"], "rfqs"))
            part.suppliers = str(rfq["suppliers"])
        elif part.request:
            req = part.request
            status = str(req["status"])
            words = {
                "draft": ("Request draft", "warning"),
                "returned": ("Request sent back", "warning"),
                "submitted": ("Waiting for approval", "warning"),
                "pending": ("Waiting for approval", "warning"),
                "rejected": ("Request rejected", "danger"),
                "cancelled": ("Request cancelled", "danger"),
            }.get(status, ("Approved · to source", "info"))
            self._set(part, "not_started", words[0], words[1], _doc(req["request_no"], "requisitions"))
        elif (part.from_claim and not part.to_buy) or (
            mr
            and Decimal(mr["need_qty"] or 0) > 0
            and Decimal(mr["reserved_qty"] or 0) + Decimal(mr["issued_qty"] or 0) >= Decimal(mr["need_qty"])
        ):
            self._set(part, "in_stock", "In stock", "success", None)
        elif mr and mr["check_status"] in {"proposed", "confirming"}:
            self._set(part, "not_started", "Stock check to confirm", "warning", _doc(mr["check_no"], "store-check"))
        elif mr and mr["check_status"] in {"confirmed", "corrected"} and Decimal(mr["uncovered"] or 0) > 0:
            self._set(part, "not_started", "Short · no request yet", "warning", _doc(mr["mr_no"], "material-requests"))
        elif mr:
            self._set(
                part, "not_started", "Waiting for the stock check", "neutral", _doc(mr["mr_no"], "material-requests")
            )
        else:
            self._set(part, "not_started", "Not released to the store", "neutral", None)
        sent = any(po["sent_at"] is not None or po["acknowledged_at"] is not None for po in part.pos)
        part.overdue = bool(
            part.group not in DONE_GROUPS and not sent and part.order_by is not None and part.order_by < self.today
        )

    def _ordered(self, part: Part) -> None:
        pos = part.pos
        first = pos[0]
        part.suppliers = ", ".join(dict.fromkeys(short_name(po["supplier"], str(po["supplier_code"])) for po in pos))
        if all(Decimal(po["received_qty"] or 0) >= Decimal(po["qty"]) for po in pos):
            grn = next((po["grn"] for po in reversed(pos) if po["grn"]), None)
            self._set(
                part,
                "received",
                "Received",
                "success",
                _doc(grn, "receiving") if grn else _doc(first["no"], "purchase-orders"),
            )
            return
        promised = min((po["promised_date"] for po in pos if po["promised_date"]), default=None)
        status = str(first["status"])
        if any(Decimal(po["received_qty"] or 0) > 0 for po in pos):
            stage, tone = "Part received", "info"
        elif first["acknowledged_at"] is not None:
            stage, tone = ("Accepted · promised " + day(promised.isoformat()) if promised else "Accepted"), "success"
        elif first["sent_at"] is not None or status == "sent":
            stage, tone = "PO sent", "info"
        else:
            stage, tone = {
                "draft": ("PO draft", "warning"),
                "submitted": ("PO awaiting approval", "warning"),
                "approved": ("PO ready to send", "warning"),
            }.get(status, ("Ordered", "info"))
        self._set(part, "ordered", stage, tone, _doc(first["no"], "purchase-orders"))
        if promised:
            part.expected = promised.isoformat()
            part.late = part.need_by is not None and promised > part.need_by
        elif first["sent_at"] is not None:
            part.expected = "promise not given yet"

    @staticmethod
    def _set(part: Part, group: str, stage: str, tone: str, doc: dict[str, str] | None) -> None:
        part.group, part.stage, part.tone, part.doc = group, stage, tone, doc

    # ---- people ------------------------------------------------------------------------------------

    def person(self, role: str, location: str) -> str:
        """The person holding a role, the one at that place first (the same order the plan-to-RFQ chain uses)."""
        key = (role, location)
        if key not in self._people:
            self._people[key] = self.db.execute(
                text(
                    "select o.name from org_user_role r join org_user o on o.code = r.user_code "
                    "where lower(r.role) = lower(:role) and coalesce(o.active, true) "
                    "order by (o.location_code is not distinct from :loc) desc, o.code limit 1"
                ),
                {"role": role, "loc": location},
            ).scalar()
        return self._people[key] or ROLE_WORDS.get(role, role)

    def name(self, code: str | None) -> str | None:
        if not code:
            return None
        found = self.db.execute(
            text("select name from org_user where code = :c or lower(email) = lower(:c) limit 1"), {"c": code}
        ).scalar()
        return str(found) if found else None

    def request_approver(self, request_no: str) -> tuple[str, str | None]:
        """('pending' or 'approved', the approver's name) of a request's current round."""
        row = self.db.execute(
            text(
                "select s.status, coalesce(s.delegate, s.approver) from approval_step s "
                "join request r on r.no = s.request_no and s.round = r.approval_round "
                "where s.request_no = :n and s.status in ('pending', 'approved') "
                "order by (s.status = 'pending') desc, s.step desc limit 1"
            ),
            {"n": request_no},
        ).first()
        return (str(row[0]), self.name(str(row[1])) if row[1] else None) if row else ("", None)

    def po_approver(self, po_no: str) -> str | None:
        code = self.db.execute(
            text(
                "select coalesce(delegate, approver) from po_approval_step where po_no = :n and status = 'pending' "
                "order by step limit 1"
            ),
            {"n": po_no},
        ).scalar()
        return self.name(str(code)) if code else None

    # ---- the order ---------------------------------------------------------------------------------

    def planned(self, order: dict[str, Any]) -> bool:
        no = str(order["order_no"])
        return no in self.released or any(p.mr is not None for p in self.parts[no])

    def status(self, order: dict[str, Any]) -> tuple[str, str]:
        no = str(order["order_no"])
        parts = self.parts[no]
        if not self.planned(order):
            return "not_planned", "no released MRP run or imported requirements"
        late = [p for p in parts if p.late]
        if late:
            first = late[0]
            return "late", f"{first.item_name}: promised {day(first.expected)}, needed {day(_iso(first.need_by))}"
        if order["need_by"] and order["need_by"] < self.today and any(p.group not in DONE_GROUPS for p in parts):
            return "late", f"needed {day(order['need_by'].isoformat())} and parts are still to come"
        overdue = [p for p in parts if p.overdue]
        if overdue:
            first = overdue[0]
            return "at_risk", f"{first.item_name}: order by {day(_iso(first.order_by))} has passed"
        return "on_track", ""

    def next_step(self, order: dict[str, Any]) -> dict[str, Any]:
        no, location = str(order["order_no"]), str(order["location_code"])
        plant = plant_short(order["plant"], location)
        parts = self.parts[no]

        def step(role_name: str | None, action: str, href: str, detail: str = "") -> dict[str, Any]:
            who = role_name or "—"
            return {"who": who, "action": action, "detail": detail, "href": href}

        if not self.planned(order):
            draft = self.drafts.get(no)
            if draft:
                return step(self.person("planner", location), f"release the {plant} MRP run", f"#/mrp/{draft['no']}")
            return step(self.person("planner", location), f"run MRP for {plant}", "#/mrp")
        by_stage = {p.stage: p for p in reversed(parts)}
        if "Stock check to confirm" in by_stage:
            part = by_stage["Stock check to confirm"]
            return step(self.person("store", location), "confirm the stock check", _href(part.doc))
        if "Short · no request yet" in by_stage:
            return step(self.person("buyer", location), "price what is short", "#/shortages")
        for words in ("Request draft", "Request sent back"):
            if words in by_stage:
                req = by_stage[words].request or {}
                owner = self.name(req.get("owner_code")) or self.name(req.get("requester"))
                return step(owner or "Requester", f"submit {req.get('request_no')}", _href(by_stage[words].doc))
        if "Waiting for approval" in by_stage:
            req = by_stage["Waiting for approval"].request or {}
            _, approver = self.request_approver(str(req.get("request_no")))
            return step(
                approver or "Approver", f"approve {req.get('request_no')}", _href(by_stage["Waiting for approval"].doc)
            )
        if "Approved · to source" in by_stage:
            part = by_stage["Approved · to source"]
            return step(self.person("buyer", location), "send the RFQs", _href(part.doc))
        if "RFQ not sent yet" in by_stage:
            part = by_stage["RFQ not sent yet"]
            return step(self.person("buyer", location), "send the RFQs", _href(part.doc))
        quoting = [p for p in parts if p.group == "quoting"]
        if quoting:
            dates = sorted(p.order_by for p in quoting if p.order_by)
            rfqs = {str(p.rfq["no"]) for p in quoting if p.rfq}
            detail = f"{'first by' if len(dates) > 1 else 'by'} {day(dates[0].isoformat())}" if dates else ""
            href = _href(quoting[0].doc) if len(rfqs) == 1 else "#/rfqs"
            return step(self.person("buyer", location), "award the quotes", href, detail)
        ordered = [p for p in parts if p.group == "ordered"]
        for words in ("PO draft", "PO awaiting approval"):
            if words in by_stage:
                po = by_stage[words].pos[0]
                who = self.po_approver(str(po["no"])) or self.person("buyer", location)
                return step(who, f"approve {po['no']}", _href(by_stage[words].doc))
        if "PO ready to send" in by_stage:
            po = by_stage["PO ready to send"].pos[0]
            return step(self.person("buyer", location), f"send {po['no']}", _href(by_stage["PO ready to send"].doc))
        if "PO sent" in by_stage:
            po = by_stage["PO sent"].pos[0]
            supplier = short_name(po["supplier"], str(po["supplier_code"]))
            return step(supplier, f"accept {po['no']}", _href(by_stage["PO sent"].doc))
        if ordered:
            due = sorted(d for p in ordered for d in [p.expected] if d and d[:1].isdigit())
            detail = f"first due {day(due[0])}" if due else ""
            return step(self.person("store", location), "receive the goods", "#/receiving", detail)
        waiting = [p for p in parts if p.group == "not_started"]
        if waiting:
            if any(p.mr for p in waiting):
                return step(self.person("store", location), "run the stock check", "#/store-check")
            run = self.released.get(no)
            return step(
                self.person("planner", location), "release the MRP run", f"#/mrp/{run['no']}" if run else "#/mrp"
            )
        mr_no = next((p.mr["mr_no"] for p in parts if p.mr), None)
        return step(
            self.person("store", location),
            "issue the parts to production",
            f"#/material-requests/{mr_no}" if mr_no else "#/material-requests",
        )

    def bar(self, parts: list[Part]) -> dict[str, int]:
        return {
            "total": len(parts),
            "done": sum(p.group in DONE_GROUPS for p in parts),
            "ordered": sum(p.group == "ordered" for p in parts),
            "quoting": sum(p.group == "quoting" for p in parts),
            "not_started": sum(p.group == "not_started" for p in parts),
        }

    def trail(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        """Order loaded → MRP run → request approved → buying (RFQs, orders, the supplier accepts) → goods received →
        quality check → accepted into stock → ready to build."""
        no = str(order["order_no"])
        parts = self.parts[no]
        planned = self.planned(order)
        to_buy = [p for p in parts if p.group not in {"in_stock"}]
        ordered = [p for p in to_buy if p.group in {"ordered", "received"}]
        quoting = [p for p in to_buy if p.group == "quoting"]
        nothing = planned and not to_buy
        run, draft = self.released.get(no), self.drafts.get(no)
        steps: list[dict[str, Any]] = [
            _step(
                "loaded",
                "Order loaded",
                True,
                "#/demand",
                [str(order["source"] or "From the ERP")],
                at=_iso(order["loaded_at"]),
            )
        ]
        short = sum(1 for p in parts if p.to_buy)
        if run:
            steps.append(
                _step(
                    "mrp",
                    "MRP run",
                    True,
                    f"#/mrp/{run['no']}",
                    [str(run["no"]), f"{count(short, 'part')} short" if short else "nothing short"],
                    no=str(run["no"]),
                )
            )
        elif planned:
            steps.append(_step("mrp", "ERP components", True, "#/demand", ["imported material requirements"]))
        elif draft:
            steps.append(
                _step(
                    "mrp",
                    "MRP run",
                    False,
                    f"#/mrp/{draft['no']}",
                    [str(draft["no"]), "not released yet"],
                    no=str(draft["no"]),
                )
            )
        else:
            steps.append(_step("mrp", "MRP run", False, "#/mrp", ["not run yet"]))

        requests = list(dict.fromkeys(str(p.request["request_no"]) for p in parts if p.request))
        statuses = {str(p.request["status"]) for p in parts if p.request}
        if requests:
            approved = statuses <= APPROVED
            state, approver = self.request_approver(requests[0])
            words = (
                f"by {approver}"
                if approved and approver
                else "approved"
                if approved
                else f"waiting for {approver}"
                if state == "pending" and approver
                else ", ".join(sorted(s.replace("_", " ") for s in statuses))
            )
            more = f" and {count(len(requests) - 1, 'more', 'more')}" if len(requests) > 1 else ""
            steps.append(
                _step(
                    "request",
                    "Request approved",
                    approved,
                    f"#/requisitions/{requests[0]}",
                    [requests[0] + more, words],
                    no=requests[0],
                )
            )
        else:
            steps.append(
                _step(
                    "request",
                    "Request approved",
                    nothing,
                    "#/requisitions",
                    ["nothing to buy"] if nothing else ["raised after the stock check"],
                )
            )

        rfqs = list(dict.fromkeys(str(p.rfq["no"]) for p in quoting if p.rfq))
        quotes = sum(int(r["quotes"]) for r in {str(p.rfq["no"]): p.rfq for p in quoting if p.rfq}.values())
        pos = {str(po["no"]): po for p in ordered for po in p.pos}
        waiting = [po for po in pos.values() if po["acknowledged_at"] is None and po["sent_at"] is not None]
        all_ordered = bool(to_buy) and len(ordered) == len(to_buy)
        accepted = all_ordered and all(
            p.group == "received" or p.pos[0]["acknowledged_at"] is not None for p in ordered
        )
        first_po = next(iter(pos), None)
        supplier = (
            f"waiting for {short_name(waiting[0]['supplier'], str(waiting[0]['supplier_code']))} to accept"
            if waiting
            else "accepted by the supplier"
            if accepted
            else ""
        )
        buying_lines = (
            ["nothing to buy"]
            if nothing
            else [
                f"{len(ordered)} ordered" + (f" · {len(quoting)} in {count(len(rfqs), 'RFQ')}" if quoting else ""),
                (f"{count(quotes, 'quote')} back" if quotes else "no quotes back yet") if quoting else supplier,
            ]
        )
        # RFQs, orders and the supplier's acceptance are one step, so the trail keeps room for the quality check
        steps.append(
            _step(
                "buying",
                "Buying",
                nothing or accepted,
                f"#/rfqs/{rfqs[0]}"
                if quoting and len(rfqs) == 1
                else f"#/purchase-orders/{first_po}"
                if first_po
                else "#/rfqs",
                buying_lines,
                no=first_po,
            )
        )
        checked = quality_steps.steps(
            quality_steps.for_lines(self.db, {(str(po["no"]), int(po["po_line_no"])) for p in to_buy for po in p.pos})
        )
        grn = (checked["receipts"] or [None])[-1]
        for key, name in (
            ("received", "Goods received"),
            ("quality", "Quality check"),
            ("stock", "Accepted into stock"),
        ):
            got = checked[key]
            steps.append(
                _step(
                    key,
                    name,
                    nothing or (all_ordered and got["done"]),
                    f"#/receiving/{grn}" if grn else "#/receiving",
                    ["nothing to buy"] if nothing else got["lines"],
                    no=grn if key == "received" else None,
                )
            )
        ready = planned and all(p.group in DONE_GROUPS for p in parts)
        mr_no = next((str(p.mr["mr_no"]) for p in parts if p.mr), None)
        left = sum(p.group not in DONE_GROUPS for p in parts)
        steps.append(
            _step(
                "ready",
                "Ready to build",
                ready,
                f"#/material-requests/{mr_no}" if mr_no else "",
                ["all parts in the store"]
                if ready
                else [f"{count(left, 'part')} to come"]
                if planned
                else ["after MRP"],
            )
        )
        return steps

    def rows(self, *, detail: bool) -> list[dict[str, Any]]:
        out = []
        for order in self.orders:
            no = str(order["order_no"])
            parts = self.parts[no]
            status, reason = self.status(order)
            row: dict[str, Any] = {
                "plan_no": no,
                "product": str(order["item_name"]),
                "qty": format_qty(order["qty"]),
                "uom": str(order["uom"]),
                "need_by": _iso(order["need_by"]),
                "location_code": str(order["location_code"]),
                "plant": plant_short(order["plant"], str(order["location_code"])),
                "plant_name": str(order["plant"]),
                "status": status,
                "status_label": STATUS[status],
                "status_reason": reason,
                "bar": self.bar(parts),
                "next_step": self.next_step(order),
            }
            if detail:
                row["detail"] = plan_order.details(
                    self.db, order, parts, self.released.get(no) or self.drafts.get(no), self.today
                )
                row["trail"] = self.trail(order)
                row["groups"] = [
                    {"key": key, "label": label, "note": note, "parts": [p.as_json() for p in parts if p.group == key]}
                    for key, label, note in GROUPS
                ]
            out.append(row)
        return out


def _doc(no: Any, screen: str) -> dict[str, str] | None:
    return {"no": str(no), "href": f"#/{screen}/{no}"} if no else None


def _href(doc: dict[str, str] | None) -> str:
    return doc["href"] if doc else ""


def _step(
    key: str, name: str, done: bool, href: str, lines: list[str], *, no: str | None = None, at: str | None = None
) -> dict[str, Any]:
    lines = [x for x in lines if x]
    return {"key": key, "name": name, "done": bool(done), "href": href, "no": no, "lines": lines, "at": at}


def orders(db: Session, *, plan_no: str | None = None, today: date | None = None) -> list[dict[str, Any]]:
    """One row per open production order: plant, status, the bar of its bought parts and the next step. `plan_no` narrows
    it to one order and adds the trail and the parts grouped by stage."""
    return _Progress(db, plan_no, today or business_today()).rows(detail=plan_no is not None)


def cards(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The four figures above the list: open orders by plant, on track, not planned yet, late or at risk."""
    plants: dict[str, int] = {}
    for row in rows:
        plants[row["plant"]] = plants.get(row["plant"], 0) + 1
    on_track = [r for r in rows if r["status"] == "on_track"]
    unplanned = [r for r in rows if r["status"] == "not_planned"]
    risky = [r for r in rows if r.get("production_risk", r["status"] in {"late", "at_risk"})]
    late = sum(r["status"] == "late" for r in risky)
    risk = len(risky) - late
    where = list(dict.fromkeys(r["plant"] for r in unplanned))
    planning = "all open orders are planned" if rows else "no open orders"
    if where:
        planning = f"{', '.join(where)}: orders need planning"
    return {
        "open": {"value": len(rows), "sub": " · ".join(f"{n} {plant}" for plant, n in plants.items())},
        "on_track": {
            "value": len(on_track),
            "sub": "every part ordered or quoted in time" if on_track else "none yet",
        },
        "not_planned": {
            "value": len(unplanned),
            "sub": planning,
        },
        "late_or_risk": {
            "value": len(risky),
            "sub": " · ".join(x for x in (f"{late} late" if late else "", f"{risk} at risk" if risk else "") if x)
            or "no uncovered orders due within 14 days",
        },
    }
