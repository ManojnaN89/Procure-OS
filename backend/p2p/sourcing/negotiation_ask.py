"""The Draft negotiation panel and its Send (owner, 12 Dec): one item, one supplier, one ask.

`panel` drafts the message and shows the buyer's plan; `send` checks it once more and sends it as a counter-offer
(sourcing/negotiations.py: the round, the signed link, the audit row, the mail). The buyer's Send is the approval
(N-c). When the item's best offer is above the buyer's order band, the buyer first asks for the Manager's approval of
the target and the walk-away: a proposal (`rfq.negotiation_plan`) that only records the approval; Send refuses until it
is approved for these very figures. The ask is the last price paid, or less: the target and the walk-away are never
sent, and the message is refused if it holds them, another supplier's price or another supplier's name.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import negotiation_message as words
from p2p.approvals import rules as approval_rules
from p2p.formulas import negotiation as figures
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.orders import net_unit_price
from p2p.platform import audit, notifications, permissions, proposals, reference
from p2p.platform.sod import Actor
from p2p.sourcing import negotiation_map, negotiations

ACTION = "rfq.negotiation_plan"
PERMISSION = "po.approve"


class AskError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class AskRequest(BaseModel):
    line: int = Field(ge=1)
    supplier: str = Field(min_length=1, max_length=40)
    freight: Literal["included", "extra"] = "included"
    reply_by: date | None = None
    final: bool = False
    price: Decimal | None = None


class AskSend(AskRequest):
    price: Decimal
    reply_by: date  # type: ignore[assignment]
    message: str = Field(min_length=1, max_length=2000)
    round: int | None = Field(default=None, ge=1)


def _find(db: Session, no: str, line: int, supplier: str, today: date) -> tuple[dict[str, Any], dict[str, Any]]:
    data = negotiation_map.build(db, no, today, can_send=True)
    item = next((i for i in data["items"] if i["line"] == line), None)
    if item is None or not item["plan"]:
        raise AskError("This item has no last price paid to negotiate from.", 422)
    lane = next((x for x in item["lanes"] if x["supplier"] == supplier and x["eligible"]), None)
    if lane is None:
        raise AskError("That supplier has no quote that can be awarded for this item.", 422)
    if not item["suggested"]:
        raise AskError("This item is not one the company negotiates.", 422)
    if not item["open"]:
        raise AskError("The best offer is already inside the target.", 422)
    return item, lane


def needs_manager(db: Session, value: Decimal, today: date) -> bool:
    """The item's best offer is above the buyer's order band."""
    try:
        return not approval_rules.find_rule(db, "po", value, today).is_automatic
    except approval_rules.ApprovalRuleError:
        return True


def _plan_proposal(db: Session, no: str, line: int, plan: dict[str, Any]) -> dict[str, Any] | None:
    """The newest proposal for these very figures: pending, approved or (a rejected one is not shown) None."""
    row = db.execute(
        text(
            "select id, status, decided_by from proposal where action = :a and payload->>'rfq_no' = :n "
            "and (payload->>'line')::int = :l and payload->>'target' = :t and payload->>'walk_away' = :w "
            "and status in ('pending', 'approved') order by id desc limit 1"
        ),
        {"a": ACTION, "n": no, "l": line, "t": plan["target"], "w": plan["walk_away"]},
    ).mappings().first()  # fmt: skip
    return dict(row) if row else None


def approval_state(db: Session, no: str, item: dict[str, Any], today: date) -> dict[str, Any]:
    value = Decimal(item["plan"]["walk_away"]) * Decimal(item["qty"])
    needed = needs_manager(db, value, today)
    found = _plan_proposal(db, no, item["line"], item["plan"]) if needed else None
    return {
        "needed": needed,
        "state": found["status"] if found else "none",
        "proposal_id": found["id"] if found else None,
    }


def _secrets(db: Session, no: str, line: int, supplier: str, item: dict[str, Any]) -> tuple[set[Decimal], list[str]]:
    secret = {Decimal(item["plan"]["target"]), Decimal(item["plan"]["walk_away"])}
    for lane in item["lanes"]:
        if lane["supplier"] != supplier:
            secret |= {Decimal(lane[k]) for k in ("now", "first") if lane[k]}
    for price, discount in db.execute(
        text(
            "select ql.unit_price, ql.discount_pct from quote_line ql join quote q on q.no = ql.quote_no "
            "where q.rfq_no = :n and ql.rfq_line_no = :l and q.supplier_code <> :s"
        ),
        {"n": no, "l": line, "s": supplier},
    ):
        secret |= {Decimal(price), round_money(net_unit_price(price, discount))}
    names = [
        str(n)
        for row in db.execute(
            text(
                "select s.legal_name, s.trade_name from rfq_supplier i join supplier s on s.code = i.supplier_code "
                "where i.rfq_no = :n and i.supplier_code <> :s"
            ),
            {"n": no, "s": supplier},
        )
        for n in row
        if n and len(str(n).strip()) >= 4
    ]
    return secret, names


def _facts(db: Session, no: str, item: dict[str, Any], lane: dict[str, Any], req: AskRequest, price: Decimal,
           reply_by: date, buyer: str) -> words.Facts:  # fmt: skip
    quote_date, location = db.execute(
        text(
            "select q.received_on, coalesce(l.name, '') from quote q join rfq r on r.no = q.rfq_no "
            "left join location l on l.code = r.delivery_location where q.no = :q"
        ),
        {"q": lane["quote_no"]},
    ).one()
    secret, names = _secrets(db, no, item["line"], req.supplier, item)
    return words.Facts(
        supplier_name=lane["name"], item_name=item["name"], qty=Decimal(item["qty"]),
        uom=item["uom"], location=location or "our plant", quote_date=quote_date, ask=price, reply_by=reply_by,
        freight=req.freight, final=req.final, buyer=buyer, company=notifications.company_name(db),
        secret_amounts=secret, other_names=names,
    )  # fmt: skip


def _buyer_name(db: Session, user_id: int) -> str:
    return str(
        db.execute(text("select display_name from user_profile where user_id = :u"), {"u": user_id}).scalar() or ""
    )


def _default_reply_by(db: Session, today: date, location: str | None) -> date:
    days = int(negotiation_map.setting(db, "default_rfq_response_days") or 5)
    return reference.calendar_for_location(db, location).add_working_days(today, days)


def panel(
    db: Session, no: str, req: AskRequest, user_id: int, today: date, gateway: Any | None = None
) -> dict[str, Any]:
    item, lane = _find(db, no, req.line, req.supplier, today)
    plan = item["plan"]
    price = Decimal(plan["ask"])
    if req.price is not None:
        if req.price <= 0 or req.price > price:
            raise AskError(f"Ask for {format_inr(price)} or less: the last price paid is the most to ask.", 422)
        price = round_money(req.price)
    reply_by = req.reply_by or _default_reply_by(db, today, _location(db, no))
    facts = _facts(db, no, item, lane, req, price, reply_by, _buyer_name(db, user_id))
    message, source = words.draft(db, no, facts, gateway)
    slot = negotiation_slot(db, no, req.supplier, today)
    email = db.execute(
        text("select email from rfq_supplier where rfq_no = :n and supplier_code = :s"), {"n": no, "s": req.supplier}
    ).scalar()
    approval = approval_state(db, no, item, today)
    qty = Decimal(item["qty"])
    others = [
        {"supplier": x["supplier"], "name": x["name"]}
        for x in item["lanes"] if x["eligible"] and x["supplier"] != req.supplier
    ]  # fmt: skip
    return {
        "rfq": no, "line": req.line, "round": slot["round"], "last_round": slot["last"], "blocked": slot["blocked"],
        "supplier": {"code": req.supplier, "name": lane["name"], "email": email, "others": others},
        "item": {"name": item["name"], "qty": item["qty"], "uom": item["uom"]},
        "plan": {"last_paid": plan["ask"], "target": plan["target"], "walk_away": plan["walk_away"], "their_quote": lane["now"]},
        "ask": {
            "price": str(price), "freight": req.freight, "reply_by": reply_by.isoformat(), "final": req.final,
            "saves": str(figures.saving_at_ask(figures.Plan(price, Decimal(plan["target"]), Decimal(plan["walk_away"])), qty)),
        },
        "subject": f"[Counter-offer round {slot['round']}] {no}",
        "message": message, "drafted_by": source, "approval": approval,
    }  # fmt: skip


def negotiation_slot(db: Session, no: str, supplier: str, today: date) -> dict[str, Any]:
    """The round the next counter-offer to this supplier takes, or why none can be sent yet."""
    latest, final = db.execute(
        text(
            "select coalesce(max(round), 0), coalesce(bool_or(final_round), false) from rfq_counter_offer where rfq_no = :n"
        ),
        {"n": no},
    ).one()
    limit = negotiations.round_limit(db)
    if negotiations.open_round(db, no, int(latest), bool(final), [supplier]):
        return {"round": int(latest), "last": int(latest) >= limit, "blocked": None}
    blocked = None
    if final or latest >= limit:
        blocked = "The last round has been sent."
    elif negotiations.pending(db, no, today):
        blocked = "Wait for this round's replies or for its deadline."
    return {"round": int(latest) + 1, "last": int(latest) + 1 >= limit, "blocked": blocked}


def ask_approval(db: Session, tenant: str, no: str, req: AskRequest, actor: Actor, today: date) -> dict[str, Any]:
    """The buyer asks the Manager to approve the target and the walk-away of this item."""
    permissions.need(db, int(actor.id), "rfq.send", location=_location(db, no))
    item, _ = _find(db, no, req.line, req.supplier, today)
    state = approval_state(db, no, item, today)
    if not state["needed"]:
        raise AskError("The buyer's own band covers this item; no approval is needed.")
    if state["state"] != "none":
        return state
    plan = item["plan"]
    value = Decimal(plan["walk_away"]) * Decimal(item["qty"])
    pid = proposals.propose(
        db, actor, action=ACTION, required_permission=PERMISSION, document="po", value=value, commit=False,
        summary=(
            f"Approve the negotiation plan for {item['name']} on {no}: target {format_inr(Decimal(plan['target']))}, "
            f"walk-away {format_inr(Decimal(plan['walk_away']))} a unit"
        ),
        payload={"rfq_no": no, "line": item["line"], "target": plan["target"], "walk_away": plan["walk_away"],
                 "ask": plan["ask"], "buyer": actor.id, "tenant": tenant},
    )  # fmt: skip
    db.commit()
    return {"needed": True, "state": "pending", "proposal_id": pid}


@proposals.executor(ACTION)
def _approved(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """Approving only records that the Manager accepts these two figures; Send checks for it."""
    audit.record(db, actor, "rfq.negotiation_plan.approve", "rfq", payload["rfq_no"], after=payload)
    return {"approved": True, "line": payload["line"]}


def _location(db: Session, no: str) -> str | None:
    return db.execute(text("select delivery_location from rfq where no = :n"), {"n": no}).scalar()


def send(db: Session, tenant: str, no: str, req: AskSend, actor: Actor, now: datetime) -> dict[str, Any]:
    if actor.kind != "user":
        raise AskError("A buyer must send every counter-offer.", 403)
    today = now.astimezone(IST).date()
    permissions.need(db, int(actor.id), "rfq.send", location=_location(db, no))
    item, lane = _find(db, no, req.line, req.supplier, today)
    plan = item["plan"]
    if req.price <= 0 or req.price > Decimal(plan["ask"]):
        raise AskError(
            f"Ask for {format_inr(Decimal(plan['ask']))} or less: the last price paid is the most to ask.", 422
        )
    price = round_money(req.price)
    facts = _facts(db, no, item, lane, req, price, req.reply_by, "")
    refused = words.problems(req.message, facts)
    if refused:
        db.rollback()
        raise AskError("The message cannot go: it holds " + "; ".join(dict.fromkeys(refused)) + ".", 422)
    approval = approval_state(db, no, item, today)
    if approval["needed"] and approval["state"] != "approved":
        raise AskError("The Manager has to approve the target and the walk-away before this is sent.")
    slot = negotiation_slot(db, no, req.supplier, today)
    if slot["blocked"]:
        raise AskError(slot["blocked"])
    draft = negotiations.CounterOffer(
        suppliers=[req.supplier], targets={req.line: price}, reply_by=req.reply_by, final_round=req.final,
        expected_round=req.round or slot["round"], join_open_round=True, message=req.message,
    )  # fmt: skip
    try:
        number = negotiations.send(db, tenant, no, draft, actor, now)
    except negotiations.NegotiationError as exc:
        db.rollback()
        raise AskError(str(exc), exc.status) from None
    audit.record(
        db, actor, "rfq.negotiation.ask", "rfq", no,
        after={"line": req.line, "supplier": req.supplier, "ask": str(price), "freight": req.freight, "round": number,
               "final": req.final, "plan_approval": approval["proposal_id"]},
    )  # fmt: skip
    return {"round": number, "supplier": req.supplier}
