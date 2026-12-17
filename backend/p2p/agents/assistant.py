"""The assistant: answers questions about requests, quotations, orders and stock, from the data.

It is an agent in the sense of the runtime (a model chooses tools, tools return facts, the model writes the answer) but
every tool here only reads. Nothing the assistant says can change anything, and a figure in its answer has to be one the
tools returned: a number that is not in any tool result is not trusted, and the answer is replaced by the plain facts
(rule 2: a model never computes a number a person relies on).
"""

import json
import re
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from p2p.agents import assistant_reads, capabilities
from p2p.agents.assistant_reply import document_reply, facts_reply, stock_reply
from p2p.agents.assistant_stock import StockQuery, item_matches, question_params, stock_facts
from p2p.agents.decider import GatewayDecider
from p2p.agents.runtime import STEP_LIMIT_RESULT, AgentRuntime, Decider, Decision, Message
from p2p.agents.tools import Tool, ToolFn, ToolRegistry
from p2p.ai_steps import grounded_note
from p2p.ai_steps.adapters import ModelError
from p2p.ai_steps.evidence import numbers_in
from p2p.ai_steps.prompts import ModelOutput
from p2p.approvals import workflow as approvals
from p2p.formulas.calendar import IST, business_now, business_today
from p2p.formulas.deliveries import line_due, next_due
from p2p.formulas.money import format_qty
from p2p.invoices.track import Reader
from p2p.masters import prospects
from p2p.platform import audit, permissions, proposals
from p2p.platform.request_reads import MINE, RequestReader, decision_reason
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import Actor

SYSTEM = (
    "You are the procurement assistant of a company. Answer the user's question using only what the tools return. "
    "Call a tool to look things up; never answer from memory. Copy numbers, amounts and document numbers exactly as the "
    "tools give them. Never add up, subtract, average or estimate: if the user needs a total or a difference that the "
    "tools did not give, say that you cannot work it out and show the figures you have. If the tools find nothing, say so. "
    "Use compare_supplier_prices for the cheapest supplier or price difference, stock_status for stock, and get_order "
    "for a purchase order's due dates. Give the item name or code in the query, without the rest of the question. "
    "Use find_records to find a supplier by name or an RFQ by item. Include the exact record numbers and supplier "
    "names returned by the tools. The app adds the links, so write the names and numbers as plain text. "
    "Use invoice_blocks for invoice holds, payments_due for payable amounts (set this_week when asked about this week), "
    "msme_deadlines for small suppliers' "
    "legal deadlines, and production_readiness for shortages against production plans. Use automation_levels "
    "for automation and company_readiness for go-live checks. Respect any limits on the results shown. "
    "Use my_pending_work for approvals and quotes ready to compare, list_orders with awaiting_acceptance for "
    "orders awaiting the supplier's answer, deliveries for risks and this week's arrivals, and monthly_price_variance "
    "for this month's purchase price variance. "
    "For a price comparison, say which prices are from past orders and mention any location or minimum quantity shown. "
    "If a result says access is denied, respect that decision. "
    "For stock, pass the location name or code the user gave and set below_reorder for items below reorder point. "
    "Keep answers short and plain. Use a small table for lists and comparisons."
)
FALLBACK_INTRO = "I could only confirm the details below."
UNAVAILABLE = "I could not get an answer from the language model just now. The pages of the application show the same information."
SWITCH_SETTING = "assistant_enabled"
SWITCHED_OFF = "The assistant is switched off for this company."
MAX_ROWS = 15
MAX_STEPS = 6
NO_ORDER_ACCESS = "You do not have access to purchase orders. Ask your administrator for access."


class NoParams(ModelOutput):
    pass


class StatusFilter(ModelOutput):
    status: str | None = Field(
        default=None, description="draft, pending, approved, rejected, returned or closed; leave empty for all"
    )


class ByNumber(ModelOutput):
    no: str = Field(
        description="the document number, for example PR-VAD-2627-00001, RFQ-2627-00001 or PO-BLR-2627-00001"
    )


class OrderFilter(StatusFilter):
    awaiting_acceptance: bool = Field(default=False, description="Only sent orders awaiting the supplier's answer")


class ItemQuery(ModelOutput):
    query: str = Field(description="the item name or code, for example Copper winding wire or RM-08")


class PriceQuery(ItemQuery):
    location: str | None = Field(default=None, description="delivery location code, if given")


def _s(value: Any) -> Any:
    """JSON-safe, keeping money and quantities exact as text."""
    if isinstance(value, dict):
        return {k: _s(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_s(v) for v in value]
    if isinstance(value, Decimal):
        return format_qty(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _clean(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: _s(v) for k, v in r.items()} for r in rows]


def enabled(db: Session) -> bool:
    setting = db.execute(text("select value from app_setting where key = :key"), {"key": SWITCH_SETTING}).scalar()
    return setting in (None, "true") and capabilities.is_on(db, "assistant")


def _require_enabled(db: Session) -> None:
    if not enabled(db):
        raise capabilities.AIError(409, "disabled", SWITCHED_OFF)


def _checked_read(
    fn: ToolFn,
    check: Callable[[Session, int], None],
    user_id: int,
    db: Session,
    params: Any,
    actor: Actor,
    *,
    refusal: str | None = None,
) -> dict[str, Any]:
    try:
        check(db, user_id)
    except permissions.Refused as exc:
        return {"refusal": refusal or exc.detail}
    return fn(db, params, actor)


def build_registry(db: Session, user_id: int, tenant: str = "") -> ToolRegistry:
    """The read-only tools, for one signed-in person."""
    from p2p.sourcing import price_view  # noqa: PLC0415

    registry = ToolRegistry()

    def can_read(db: Session, screen: str) -> bool:
        return permissions.can_any(db, user_id, *permissions.SCREENS[screen])

    def my_pending_work(db: Session, p: NoParams, actor: Actor) -> dict[str, Any]:
        me = approvals.org_code_of(db, user_id)
        out: dict[str, Any] = {"person": me or "not linked to a person in the organisation"}
        if me and can_read(db, "requests"):
            out["requests_waiting_for_my_approval"] = _clean(
                _rows(
                    db,
                    "select r.no, r.total_value as amount, r.justification as title from approval_step s join request r "
                    "on r.no = s.request_no and r.approval_round = s.round where s.status = 'pending' "
                    "and (s.approver = :me or s.delegate = :me) and r.status = 'submitted' order by r.no limit :n",
                    me=me,
                    n=MAX_ROWS,
                )
            )
        if me and can_read(db, "orders_read"):
            out["orders_waiting_for_my_approval"] = _clean(
                _rows(
                    db,
                    "select p.no, p.total as amount, p.supplier_code from po_approval_step s join po p "
                    "on p.no = s.po_no and p.approval_round = s.round where s.status = 'pending' "
                    "and (s.approver = :me or s.delegate = :me) and p.status = 'submitted' order by p.no limit :n",
                    me=me,
                    n=MAX_ROWS,
                )
            )
        if permissions.can_anywhere(db, user_id, "rfq.create"):
            out["quotation_requests_with_quotes_to_award"] = _clean(
                _rows(
                    db,
                    "select r.no, count(distinct q.supplier_code) as quotes from rfq r join quote q on q.rfq_no = r.no "
                    "where r.status = 'sent' group by r.no order by r.no limit :n",
                    n=MAX_ROWS,
                )
            )
            out["supplier_replies_to_review"] = db.execute(
                text("select count(*) from quote_draft where status = 'pending'")
            ).scalar_one()
        return out

    def find_requests(db: Session, p: StatusFilter, actor: Actor) -> dict[str, Any]:
        reader = RequestReader(db, user_id)
        wanted = {"pending": "submitted"}.get((p.status or "").lower(), (p.status or "").lower() or None)
        rows = _rows(
            db,
            "select no, status, total_value as amount, priority, justification as title, "  # noqa: S608
            f"ship_to_location, department_code, {MINE} as mine, count(*) over () as total from request r "
            f"where (not :only_mine or {MINE}) and (cast(:s as text) is null or status = :s) "
            "order by created_at desc, no desc limit :n",
            s=wanted,
            me=reader.me,
            only_mine=reader.only_mine,
            n=None if reader.only_mine else MAX_ROWS,
        )
        rows = [r for r in rows if reader.allows(r)]
        total = len(rows) if reader.only_mine else (rows[0]["total"] if rows else 0)
        shown = _clean([{k: r[k] for k in ("no", "status", "amount", "priority", "title")} for r in rows[:MAX_ROWS]])
        return {"count_matching": total, "shown": len(shown), "requests": shown}

    def get_request(db: Session, p: ByNumber, actor: Actor) -> dict[str, Any]:
        reader = RequestReader(db, user_id)
        head = _rows(
            db,
            "select no, status, total_value as amount, priority, ship_to_location, rule_code, decision_reason, "  # noqa: S608
            f"department_code, requester, owner_code, budget_check, {MINE} as mine from request r where no = :n",
            n=p.no,
            me=reader.me,
        )
        if not head or not reader.allows(head[0]):
            return {"error": f"no request called {p.no}"}
        row = head[0]
        record = {k: _s(row[k]) for k in ("no", "status", "amount", "priority", "ship_to_location", "rule_code")}
        record["decision_reason"] = decision_reason(row, reader.may_view_allocations(row))
        lines = _clean(
            _rows(
                db,
                "select rl.line_no, coalesce(i.name, rl.free_text) as item, rl.qty, rl.uom, rl.est_price, rl.status, d.method as sourced_by, "
                "d.rfq_no, d.contract_code from request_line rl left join item i on i.code = rl.item_code "
                "left join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no "
                "where rl.request_no = :n order by rl.line_no limit :m",
                n=p.no,
                m=MAX_ROWS,
            )
        )
        record["lines"] = lines
        if can_read(db, "orders_read"):
            orders = Reader(db, user_id)
            record["orders"] = _clean(
                [
                    o
                    for o in _rows(
                        db,
                        "select po.no, po.status, po.total from po join po_request pr on pr.po_no = po.no "
                        "where pr.request_no = :n order by po.no",
                        n=p.no,
                    )
                    if orders.has("po", o["no"], *permissions.SCREENS["orders_read"])
                ]
            )
        return record

    def get_rfq(db: Session, p: ByNumber, actor: Actor) -> dict[str, Any]:
        head = _rows(
            db,
            "select no, status, request_no, due_date, min_quotes, min_quotes_rule, delivery_location from rfq where no = :n",
            n=p.no,
        )
        if not head or not Reader(db, user_id).has("rfq", p.no, *permissions.SCREENS["quotations"]):
            return {"error": f"no quotation request called {p.no}"}
        suppliers = _clean(
            _rows(
                db,
                "select s.supplier_code, coalesce(v.trade_name, v.legal_name) as name, s.invited_at is not null as invited, "
                "s.responded_at is not null as replied, s.declined from rfq_supplier s join supplier v on v.code = s.supplier_code "
                "where s.rfq_no = :n order by s.supplier_code",
                n=p.no,
            )
        )
        for s in suppliers:  # the same counting rule as the screen and the API (D-03 R12)
            s["counts"], s["why_not"] = prospects.counts_as_checked(db, str(s["supplier_code"]))
        offers = _clean(
            _rows(
                db,
                "select l.description as item, q.supplier_code, ql.unit_price, ql.discount_pct, ql.gst_rate, ql.delivery_days "
                "from quote_line ql join quote q on q.no = ql.quote_no join rfq_line l on l.rfq_no = q.rfq_no and l.line_no = ql.rfq_line_no "
                "where q.rfq_no = :n and q.revision = (select max(revision) from quote x where x.rfq_no = q.rfq_no "
                "and x.supplier_code = q.supplier_code) order by l.line_no, ql.unit_price limit :m",
                n=p.no,
                m=40,
            )
        )
        awards = _clean(
            _rows(
                db,
                "select rfq_line_no, supplier_code, price, conditional, lapsed_at is not null as lapsed from award "
                "where rfq_no = :n and status in ('final', 'approved') order by rfq_line_no",
                n=p.no,
            )
        )
        return {**_clean(head)[0], "suppliers": suppliers, "quotes": offers, "awards": awards}

    def list_orders(db: Session, p: OrderFilter, actor: Actor) -> dict[str, Any]:
        wanted = {"pending": "submitted"}.get((p.status or "").lower(), (p.status or "").lower() or None)
        if p.awaiting_acceptance:
            from p2p.orders.dispatch import waiting_ack  # noqa: PLC0415

            records = _rows(
                db,
                "select p.no, p.status, p.version, p.acknowledged_version, p.supplier_code, "
                "coalesce(s.trade_name, s.legal_name) as supplier, p.total, p.request_no from po p "
                "join supplier s on s.code = p.supplier_code where p.status = 'sent' order by p.created_at desc, p.no",
            )
            reader = Reader(db, user_id)
            waiting = [
                {k: r[k] for k in ("no", "status", "supplier_code", "supplier", "total", "request_no")}
                for r in records
                if waiting_ack(r) and reader.has("po", r["no"], *permissions.SCREENS["orders_read"])
            ]
            return {
                "count_matching": len(waiting),
                "shown": min(MAX_ROWS, len(waiting)),
                "orders": _clean(waiting[:MAX_ROWS]),
            }
        reader = Reader(db, user_id)
        readable = [  # every matching order is checked before counting, so the count says nothing of other areas
            r
            for r in _rows(
                db,
                "select no, status, supplier_code, total, request_no from po where (cast(:s as text) is null or status = cast(:s as text)) "
                "order by created_at desc, no desc",
                s=wanted,
            )
            if reader.has("po", r["no"], *permissions.SCREENS["orders_read"])
        ]
        rows = _clean(readable[:MAX_ROWS])
        return {"count_matching": len(readable), "shown": len(rows), "orders": rows}

    def get_order(db: Session, p: ByNumber, actor: Actor) -> dict[str, Any]:
        head = _rows(
            db,
            "select p.no, p.status, p.supplier_code, coalesce(s.trade_name, s.legal_name) as supplier, p.taxable, p.cgst, p.sgst, p.igst, "
            "p.total, p.request_no, p.rfq_no, p.contract_code, p.hold_reason, p.decision_reason from po p "
            "join supplier s on s.code = p.supplier_code where p.no = :n",
            n=p.no,
        )
        if not head or not Reader(db, user_id).has("po", p.no, *permissions.SCREENS["orders_read"]):
            return {"error": f"no purchase order called {p.no}"}
        lines = _rows(
            db,
            "select line_no, description as item, qty, uom, unit_price, gst_rate, taxable, "
            "need_by, promised_date, received_qty, short_closed_qty, status from po_line where po_no = :n order by line_no",
            n=p.no,
        )
        for line in lines:
            line["due"], line["due_source"] = line_due(line["promised_date"], line["need_by"])
        requests = _clean(
            _rows(
                db,
                "select request_no, request_line_no as line_no, po_line_no, qty, received_qty as received "
                "from po_line_source where po_no = :n and status <> 'cancelled' "
                "order by po_line_no, need_by nulls last, request_no, request_line_no limit :m",
                n=p.no,
                m=MAX_ROWS,
            )
        )
        tax = head[0]["cgst"] + head[0]["sgst"] + head[0]["igst"]  # worked out here so the model never has to add
        return {
            **_clean(head)[0],
            "next_delivery_date": _s(next_due(lines)),
            "total_tax": format_qty(tax),
            "lines": _clean(lines[:MAX_ROWS]),
            "requests": requests,
        }

    def stock_status(db: Session, p: StockQuery, actor: Actor) -> dict[str, Any]:
        return stock_facts(db, p, MAX_ROWS)

    def get_supplier(db: Session, p: ByNumber, actor: Actor) -> dict[str, Any]:
        from p2p.platform.ui_api import read_vendor  # noqa: PLC0415 - the supplier page uses this same reader

        code = p.no.strip().upper()
        try:
            supplier = read_vendor(db, user_id, code)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return {"error": f"No supplier called {code}. Check the supplier code."}
        return {k: supplier[k] for k in ("id", "name", "email", "category", "status", "total_spend")}

    def compare_supplier_prices(db: Session, p: PriceQuery, actor: Actor) -> dict[str, Any]:
        matches = item_matches(db, p.query, MAX_ROWS)
        if not matches:
            return {"error": "No item matches that name or code. Check the item name or give its code."}
        if len(matches) > 1:
            return {
                "error": "More than one item matches. Which item code do you mean?",
                "items": [{k: item[k] for k in ("code", "name")} for item in matches],
            }
        item = matches[0]
        result = price_view.supplier_comparison(db, item["code"], item["uom"], p.location, business_today())
        if not result["prices"]:
            result["error"] = "No comparable prices are on file for this item and unit."
        result["prices"] = result["prices"][:MAX_ROWS]
        return {
            "item": item["name"],
            "code": item["code"],
            "unit": item["uom"],
            "location": p.location or "all locations",
            **_clean([result])[0],
        }

    for name, description, params, fn, screen in (
        (
            "my_pending_work",
            "What is waiting for the person asking: requests and orders to approve, quotes to award, supplier replies to review",
            NoParams,
            my_pending_work,
            None,  # like the decision inbox, the assigned work is checked inside the tool
        ),
        (
            "find_requests",
            "List purchase requests, newest first, optionally only those with a given status",
            StatusFilter,
            find_requests,
            "requests",
        ),
        (
            "get_request",
            "Everything about one purchase request: its status, lines, how each line is sourced, and its orders",
            ByNumber,
            get_request,
            "requests",
        ),
        (
            "get_rfq",
            "One quotation request: the suppliers asked, who replied, the quotes received and any award",
            ByNumber,
            get_rfq,
            "quotations",
        ),
        (
            "list_orders",
            "List purchase orders, newest first, by status or waiting for the supplier to accept",
            OrderFilter,
            list_orders,
            "orders_read",
        ),
        (
            "get_order",
            "One purchase order with its supplier, lines, need-by and due dates, GST split and total",
            ByNumber,
            get_order,
            "orders_read",
        ),
        (
            "stock_status",
            "Usable stock by item name or code and location. Can list all items below reorder point at that location.",
            StockQuery,
            stock_status,
            "stock_read",
        ),
        (
            "get_supplier",
            "Supplier details by supplier code, for example SUP-003",
            ByNumber,
            get_supplier,
            "suppliers",
        ),
    ):
        registered: ToolFn = fn
        if screen:
            registered = partial(
                _checked_read,
                fn,
                partial(permissions.need_screen, screen=screen),
                user_id,
                refusal=NO_ORDER_ACCESS if screen == "orders_read" else None,
            )
        registry.register(Tool(name, description, params, registered))
    registry.register(
        Tool(
            "compare_supplier_prices",
            "Find the cheapest supplier for an item by name or code and the price difference to the next supplier. "
            "Compares unit prices from current price records, contracts and the last price paid per supplier.",
            PriceQuery,
            partial(
                _checked_read,
                compare_supplier_prices,
                lambda db, uid: permissions.need_any(db, uid, price_view.VIEW_PERMISSION),
                user_id,
            ),
        )
    )
    assistant_reads.register(registry, TenantContext(tenant, user_id, ""), MAX_ROWS, _s)
    return registry


# ---- the answer, checked ----------------------------------------------------------------------

_DATEISH = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b")


def ungrounded_numbers(answer: str, tool_text: str) -> list[Decimal]:
    """Numbers in the answer that no tool result contains. Small numbers (under 10, such as 'two suppliers') and years pass."""
    known = numbers_in(tool_text)
    cleaned = _DATEISH.sub(" ", answer)
    bad = []
    for n in sorted(numbers_in(cleaned)):
        if n < 10 or Decimal(2000) <= n <= Decimal(2100) or n in known:
            continue
        bad.append(n)
    return bad


def _render(value: Any, indent: int = 0) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        out: list[str] = []
        for key, item in value.items():
            label = str(key).replace("_", " ")
            if isinstance(item, (dict, list)):
                out.append(f"{pad}{label}:")
                out.extend(_render(item, indent + 1))
            elif item is not None:
                out.append(f"{pad}{label}: {item}")
        return out
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, dict):
                out.append(
                    pad + "- " + ", ".join(f"{str(k).replace('_', ' ')} {v}" for k, v in item.items() if v is not None)
                )
            else:
                out.append(f"{pad}- {item}")
        return out
    return [f"{pad}{value}"]


def _plain_facts(tool_results: list[tuple[str, Any]]) -> str:
    """What the tools returned, as plain lines a person can read."""
    lines: list[str] = []
    for _, result in tool_results:
        lines.extend(_render(result))
    return "\n".join(lines)


@dataclass
class Answer:
    text: str
    grounded: bool
    run_id: int | None
    tools_used: list[str]


def _stock_decision(messages: list[Message], _: list[dict[str, Any]], *, params: StockQuery) -> Decision:
    last = messages[-1]
    if last["role"] == "tool":
        return Decision(final=stock_reply(json.loads(last["content"])))
    return Decision(tool="stock_status", args=params.model_dump())


def ask(db: Session, tenant: str, user_id: int, question: str, gateway: Any) -> Answer:
    """Answer one question. Never raises for a model problem: the person gets a plain message instead (also when the
    assistant capability is switched off)."""
    if not enabled(db):
        return Answer(SWITCHED_OFF, True, None, [])
    params = question_params(question)
    decide: Decider = GatewayDecider(gateway, "agent", db, max_wait=20.0)
    if params:
        decide = partial(_stock_decision, params=params)
    registry = build_registry(db, user_id, tenant)
    runtime = AgentRuntime(
        tenant,
        db,
        registry,
        decide,
        agent="assistant",
        max_steps=MAX_STEPS,
        system=SYSTEM,
        capability="assistant",
        user_id=user_id,
        started_by=f"user:{user_id}",
    )
    try:
        outcome = runtime.start(question.strip()[:2000], thread_id=f"assistant-{uuid.uuid4().hex}")
    except ModelError:
        db.rollback()
        return Answer(UNAVAILABLE, True, None, [])
    steps = _tool_steps(db, outcome.run_id)
    used = [name for name, _ in steps]
    answer = (outcome.result or "").strip()
    refusals = list(dict.fromkeys(r["refusal"] for _, r in steps if isinstance(r, dict) and "refusal" in r))
    if answer == STEP_LIMIT_RESULT:
        facts = facts_reply(steps)
        missing = "I could not confirm the rest of your question. Try asking for one detail at a time."
        if facts:
            reply = "\n".join([facts, "", *refusals, missing])
            return Answer(reply, True, outcome.run_id, used)
        if not refusals:
            return Answer(
                "I did not find any details. Try giving the item code or document number.", True, outcome.run_id, used
            )
    if refusals:
        # Use the permission check's words if the model rephrases a refusal or fails to finish.
        return Answer("\n".join(refusals), True, outcome.run_id, used)
    if outcome.status == "failed":  # the model could not be reached, or kept giving unusable replies
        return Answer(UNAVAILABLE, True, outcome.run_id, used)
    if outcome.status != "done" or not answer:
        return Answer(
            "I could not work that out. Try asking about a request, quotation, order or item by name or number.",
            True,
            outcome.run_id,
            used,
        )
    if params:
        return Answer(answer, True, outcome.run_id, used)
    if steps and all(name == "stock_status" for name, _ in steps):
        return Answer(facts_reply(steps) or answer, True, outcome.run_id, used)
    facts = _plain_facts(steps)
    bad = grounded_note.invented([answer], facts)
    if bad:
        audit.record(
            db,
            Actor("agent", "assistant"),
            "assistant.ungrounded",
            "agent_run",
            outcome.run_id,
            after={
                "numbers": [str(n) for n in ungrounded_numbers(answer, facts)],
                "ungrounded": bad,
                "answer": answer[:500],
            },
        )
        db.commit()
        reply = facts_reply(steps)
        return Answer(f"{FALLBACK_INTRO}\n\n{reply}" if reply else UNAVAILABLE, False, outcome.run_id, used)
    return Answer(answer, True, outcome.run_id, used)


def _tool_steps(db: Session, run_id: int) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for name, detail in db.execute(
        text("select name, detail from agent_step where run_id = :r and kind = 'tool' order by id"), {"r": run_id}
    ):
        result = (detail or {}).get("result") if isinstance(detail, dict) else None
        out.append((str(name), result))
    return out


_ai_confirmation: ContextVar[datetime | None] = ContextVar("ai_confirmation", default=None)

# Only this intent may create a proposal through the Step 10 assistant.
_DRAFT = re.compile(r"^(?:buy|purchase|request|order)\s+(\d+(?:\.\d+)?)\s+(.+?)\s*[.!]?$", re.IGNORECASE)
_STATUS = re.compile(r"\b((?:(?:PO|REQ|RFQ)-[A-Z0-9-]+|PR-[A-Z0-9]+-\d{4}-\d+))\b", re.IGNORECASE)
DRAFT_ACTION = "request.draft"


def _draft_basis(db: Session, user_id: int, code: str, location: str, qty: Decimal, day: date) -> dict[str, Any]:
    from p2p.agents import intake  # noqa: PLC0415
    from p2p.requests import drafts, estimates  # noqa: PLC0415

    person = intake._person(db, user_id)
    item = drafts.item_info(db, [code]).get(code)
    if not person or not item or not item["active"] or person["location_code"] != location:
        raise capabilities.AIError(409, "stale", "The item or requester location changed")
    permissions.need(db, user_id, "request.create", location=location, department=person["department_code"])
    unit, factor = drafts.purchase_unit(item)
    estimate = estimates.for_item(db, code, unit, qty, day, item["standard_price"], location)
    return {
        "owner": person["code"],
        "department": person["department_code"],
        "unit": unit,
        "factor": str(factor),
        "name": item["name"],
        "category": item["category_code"],
        "gl": item["gl"],
        "unit_price": str(estimate.price) if estimate else "0",
        "estimate_source": estimate.source if estimate else None,
        "cost_centre": drafts.cost_centre(db, person["department_code"], location),
    }


def ask_ai(db: Session, ctx: TenantContext, question: str, *, now: datetime) -> dict[str, Any]:
    from p2p.agents import ai_feed, ai_insights, intake  # noqa: PLC0415
    from p2p.ai_steps import item_matching  # noqa: PLC0415
    from p2p.platform import proposals, workflows  # noqa: PLC0415

    _require_enabled(db)
    day = now.astimezone(IST).date()
    parsed = _DRAFT.fullmatch(question.strip())
    policy = (
        capabilities.require_policy(db, "assistant.act", day, lock=True)
        if parsed
        else capabilities.policy_at(db, "assistant.act", day)
    )
    proposal = None
    facts: list[dict[str, Any]] = []
    status = "clarify"
    trace_id = None
    answer = "Give the number of a request, order or quotation, or an item and quantity to draft."
    if parsed:
        person = intake._person(db, ctx.user_id)
        if not person or not person["location_code"]:
            raise permissions.refused("request.create")
        location = person["location_code"]
        permissions.need(db, ctx.user_id, "request.create", location=location, department=person["department_code"])
        qty = Decimal(parsed[1])
        scale = capabilities.int_param(policy["parameters"], "quantity_scale", minimum=0)
        allowed_scale = qty.normalize().as_tuple().exponent
        if qty <= 0 or not isinstance(allowed_scale, int) or allowed_scale < -scale:
            raise capabilities.AIError(422, "validation", "Enter a positive quantity at the configured precision")
        phrase = parsed[2].casefold().strip()
        matching = [
            item
            for item in item_matching.catalogue(db)
            if phrase == item["code"].casefold()
            or phrase.rstrip("s") == item["name"].casefold().rstrip("s")
            or phrase.replace("boxes", "box") == item["name"].casefold()
        ]
        if len(matching) == 1:
            item = matching[0]
            basis = _draft_basis(db, ctx.user_id, item["code"], location, qty, day)
            subject = {"type": "item", "ref": item["code"], "version": None}
            facts = ai_insights.evidence(
                subject, {"item_code": item["code"], "qty": parsed[1], "uom": basis["unit"], "location": location}
            )
            payload = {
                "requester": ctx.user_id,
                "item_code": item["code"],
                "qty": parsed[1],
                "location": location,
                "tenant": ctx.slug,
                "basis": workflows.hash_of(basis),
                "revision": policy["revision"],
            }
            expires = now + timedelta(minutes=capabilities.int_param(policy["parameters"], "proposal_minutes"))
            pid = proposals.propose(
                db,
                Actor("service", "assistant"),
                action=DRAFT_ACTION,
                payload=payload,
                summary="Confirm the assistant's request draft",
                required_permission="request.create",
                expires_at=expires,
            )
            proposal = {
                "id": pid,
                "revision": policy["revision"],
                "action": DRAFT_ACTION,
                "item_code": item["code"],
                "qty": parsed[1],
                "uom": basis["unit"],
                "location": location,
            }
            status, answer = "confirm", f"Draft a request for {parsed[1]} {basis['unit']} of {basis['name']}?"
        else:
            answer = "Give the exact item code so I can identify what to request."
    elif stock := question_params(question):
        permissions.need_screen(db, ctx.user_id, "stock_read")
        result = stock_facts(db, stock, MAX_ROWS)
        for line in result.get("stock", []):
            ref = f"{line['code']}@{line['location']}"
            facts.extend(ai_insights.evidence({"type": "stock_item", "ref": ref}, line, prefix=f"{ref}."))
        status, answer = ("clarify" if "error" in result else "answered"), stock_reply(result)
    elif match := _STATUS.search(question):
        ref = match[1].upper()
        kind = {"PO": "po", "REQ": "request", "PR": "request", "RFQ": "rfq"}[ref.split("-", 1)[0]]
        subject = {"type": kind, "ref": ref, "version": None}
        if not ai_feed.can_read(db, ctx.user_id, subject):
            raise capabilities.AIError(404, "not_found", "Document not found")
        if kind == "po":
            values = _rows(
                db,
                """
                select p.status, min(l.promised_date) filter (where l.received_qty < l.qty and l.status <> 'cancelled')
                    as next_promised, p.sent_at
                from po p left join po_line l on l.po_no = p.no where p.no = :n group by p.no
                """,
                n=ref,
            )[0]
            lines = _rows(
                db,
                "select status, qty, received_qty, short_closed_qty, promised_date, need_by from po_line where po_no = :n",
                n=ref,
            )
            due = next_due(lines)
            values["next_delivery_date"] = due
            values["late"] = bool(due and due < day)
        elif kind == "request":
            values = _rows(db, "select status from request where no = :n", n=ref)[0]
        else:
            values = _rows(db, "select status, due_date from rfq where no = :n", n=ref)[0]
        facts = ai_insights.evidence(subject, values)
        options = [{"id": "status", "wording_key": "document_status", "evidence_ids": [f["id"] for f in facts]}]
        _, trace_id = ai_insights.select_advice(db, ctx, "assistant.act", policy, facts, options, now=now)
        status, answer = "answered", document_reply(ref, _clean([values])[0])
    if trace_id is None:
        trace_id = ai_insights.record_trace(
            db, "assistant.act", Actor("user", str(ctx.user_id)), policy, facts, status, now
        )
    return {"status": status, "answer": answer, "facts": facts, "trace_id": trace_id, "proposal": proposal}


def _check_draft(db: Session, payload: dict[str, Any], actor: Actor, now: datetime) -> dict[str, Any]:
    from p2p.platform import workflows  # noqa: PLC0415

    if actor.kind != "user" or str(payload["requester"]) != actor.id:
        raise capabilities.AIError(403, "forbidden", "Only the requesting person may confirm")
    _require_enabled(db)
    day = now.astimezone(IST).date()
    policy = capabilities.require_policy(db, "assistant.act", day, lock=True)
    qty = Decimal(payload["qty"])
    basis = _draft_basis(db, int(actor.id), payload["item_code"], payload["location"], qty, day)
    if policy["revision"] != payload["revision"] or workflows.hash_of(basis) != payload["basis"]:
        raise capabilities.AIError(409, "stale", "The draft inputs have changed")
    return basis


@proposals.guard(DRAFT_ACTION)
def _guard_draft(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    # The executor repeats this check because legacy proposal approval commits before execution.
    if _ai_confirmation.get() is None:
        raise permissions.PermissionDenied("Use the assistant's explicit confirmation endpoint")
    _check_draft(db, payload, actor, _ai_confirmation.get() or business_now())


@proposals.executor(DRAFT_ACTION)
def _write_draft(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    from p2p.formulas.money import round_money  # noqa: PLC0415
    from p2p.requests import drafts  # noqa: PLC0415

    now = _ai_confirmation.get() or business_now()
    basis = _check_draft(db, payload, actor, now)
    qty, price = Decimal(payload["qty"]), Decimal(basis["unit_price"])
    line = drafts.DraftLine(
        payload["item_code"],
        basis["name"],
        qty,
        basis["unit"],
        qty * Decimal(basis["factor"]),
        price,
        round_money(qty * price),
        now.astimezone(IST).date(),
        basis["gl"],
        "Confirmed assistant draft",
        category_code=basis["category"],
        est_source=basis["estimate_source"],
        cost_centre_code=basis["cost_centre"],
    )
    draft = drafts.DraftRequest(
        payload["location"],
        basis["category"],
        "normal",
        [line],
        department=basis["department"],
        owner_code=basis["owner"],
    )
    running = proposals.RUNNING.get()
    no = drafts.write(
        db,
        actor,
        draft,
        as_of=now.astimezone(IST).date(),
        source_ref=f"assistant:{running[0] if running else ''}",
        justification="Confirmed assistant draft",
        audit_extra={"basis": payload["basis"], "policy_revision": payload["revision"]},
    )
    return {"request_no": no}


def confirm_ai(
    db: Session, ctx: TenantContext, id_: int, *, revision: int, accept: bool, now: datetime
) -> dict[str, Any]:
    found = _rows(db, "select * from proposal where id = :id and action = :a for update", id=id_, a=DRAFT_ACTION)
    if not found or found[0]["payload"].get("requester") != ctx.user_id:
        raise capabilities.AIError(404, "not_found", "Assistant proposal not found")
    row = found[0]
    if row["status"] != "pending" or row["payload"]["revision"] != revision or now >= row["expires_at"]:
        raise capabilities.AIError(409, "stale", "The proposal changed or expired")
    _check_draft(db, row["payload"], Actor("user", str(ctx.user_id)), now)
    if not accept:
        proposals.reject(db, id_, ctx.user_id, "Requester declined the draft", now=now)
        return {"status": "declined", "request_no": None}
    confirmation = _ai_confirmation.set(now)
    try:
        proposals.approve(db, id_, ctx.user_id, now=now)
    finally:
        _ai_confirmation.reset(confirmation)
    outcome = _rows(db, "select execution, result from proposal where id = :id", id=id_)[0]
    if outcome["execution"] != "ok":
        raise capabilities.AIError(409, "conflict", "The draft could not be created")
    return {"status": "drafted", "request_no": outcome["result"]["request_no"]}


def check_replay(db: Session, ctx: TenantContext, question: str) -> None:
    from p2p.agents import ai_feed, intake  # noqa: PLC0415

    _require_enabled(db)
    if _DRAFT.fullmatch(question.strip()):
        capabilities.require_policy(db, "assistant.act", business_today(), lock=True)
        person = intake._person(db, ctx.user_id)
        if not person:
            raise permissions.refused("request.create")
        permissions.need(
            db, ctx.user_id, "request.create", location=person["location_code"], department=person["department_code"]
        )
    elif question_params(question):
        permissions.need_screen(db, ctx.user_id, "stock_read")
    elif match := _STATUS.search(question):
        ref = match[1].upper()
        kind = {"PO": "po", "REQ": "request", "PR": "request", "RFQ": "rfq"}[ref.split("-", 1)[0]]
        if not ai_feed.can_read(db, ctx.user_id, {"type": kind, "ref": ref, "version": None}):
            raise capabilities.AIError(404, "not_found", "Document not found")


def recheck_confirmation_scope(db: Session, ctx: TenantContext, id_: int) -> None:
    from p2p.agents import intake  # noqa: PLC0415

    _require_enabled(db)
    found = _rows(db, "select payload from proposal where id = :id and action = :a", id=id_, a=DRAFT_ACTION)
    person = intake._person(db, ctx.user_id)
    if not found or not person or found[0]["payload"]["requester"] != ctx.user_id:
        raise capabilities.AIError(404, "not_found", "Assistant proposal not found")
    permissions.need(
        db,
        ctx.user_id,
        "request.create",
        location=found[0]["payload"]["location"],
        department=person["department_code"],
    )
