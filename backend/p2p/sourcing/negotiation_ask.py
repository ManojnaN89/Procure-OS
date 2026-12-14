"""The Draft negotiation panel and its Send (owner, 12 Dec): one item, one supplier, one ask.

`panel` drafts the message and shows the buyer's plan; `send` checks it once more and sends it as a counter-offer
(sourcing/negotiations.py: the round, the signed link, the audit row, the mail). The buyer's Send is the approval
(N-c). When the item's best offer is above the buyer's order band, the buyer first asks for the Manager's approval of
the target and the walk-away: a proposal (`rfq.negotiation_plan`) that only records the approval; Send refuses until it
is approved for these very figures. Round 1 asks for the last price paid, or less; the final round (the last one the
company allows, or the one marked best and final) asks for the target, or less (manager, 14 Dec). The walk-away is never
sent, and the target only in the final round; a message is refused if it holds them, another supplier's price or
another supplier's name.
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import negotiation_message as words
from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import org_code_of
from p2p.formulas import message_leaks as leaks
from p2p.formulas import negotiation as figures
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.orders import net_unit_price
from p2p.platform import audit, notifications, permissions, proposals, reference
from p2p.platform.sod import Actor
from p2p.sourcing import award_approval, negotiation_map, negotiations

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
    reply_by: date
    message: str = Field(min_length=1, max_length=2000)
    round: int | None = Field(default=None, ge=1)


def _find(db: Session, no: str, line: int, supplier: str, today: date) -> tuple[dict[str, Any], dict[str, Any]]:
    data = negotiation_map.build(db, no, today, can_send=True)
    item = next((i for i in data["items"] if i["line"] == line), None)
    if item is None or not item["plan"]:
        raise AskError("This item has no target to negotiate to: no last price paid, market price or other quote.", 422)
    lane = next((x for x in item["lanes"] if x["supplier"] == supplier and x["eligible"]), None)
    if lane is None:
        raise AskError("That supplier has no quote that can be awarded for this item.", 422)
    if not item["suggested"]:
        raise AskError("This item is not one the company negotiates.", 422)
    if not item["open"]:
        raise AskError("The best offer is already inside the target.", 422)
    item["_all"] = data["items"]  # every item's figures stay secret in a message about this one
    return item, lane


def _plan_of(plan: dict[str, Any]) -> figures.Plan:
    """The figures of a plan as the map returned them."""
    ask = Decimal(plan["ask"]) if plan["ask"] else None
    return figures.Plan(ask, Decimal(plan["target"]), Decimal(plan["walk_away"]), Decimal(plan["best"]))


def _round_price(plan: dict[str, Any], final: bool) -> Decimal:
    """The price this round asks for, and the most the buyer may ask: the last price paid, in the final round the target."""
    price = figures.ask_for_round(_plan_of(plan), final)
    if price is None:
        raise AskError("This item has no last price paid, so there is no ask to send in round 1.", 422)
    return price


def _too_high(most: Decimal, final: bool) -> AskError:
    why = "the target is the most to ask in the last round" if final else "the last price paid is the most to ask"
    return AskError(f"Ask for {format_inr(most)} or less: {why}.", 422)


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


def _band_value(item: dict[str, Any]) -> Decimal:
    """The order value the plan is judged on: the best offer on the quantity, whatever walk-away the buyer set (a lower
    walk-away never brings a plan inside the buyer's own band)."""
    return Decimal(item["plan"]["best"]) * Decimal(item["qty"])


def approval_state(db: Session, no: str, item: dict[str, Any], today: date) -> dict[str, Any]:
    value = _band_value(item)
    needed = needs_manager(db, value, today)
    found = _plan_proposal(db, no, item["line"], item["plan"]) if needed else None
    return {
        "needed": needed,
        "state": found["status"] if found else "none",
        "proposal_id": found["id"] if found else None,
    }


def _numbers_in(value: Any) -> list[Decimal]:
    """Every price-like number in a stored reading of a supplier's reply (keys holding price, amount, total, rate)."""
    out: list[Decimal] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(inner, (int, float, str)) and any(
                w in str(key) for w in ("price", "amount", "total", "rate")
            ):
                try:
                    got = Decimal(str(inner))
                except ArithmeticError:
                    continue
                if got.is_finite() and got > 0:
                    out.append(got)
            else:
                out += _numbers_in(inner)
    elif isinstance(value, list):
        for inner in value:
            out += _numbers_in(inner)
    return out


def _with_totals(prices: set[Decimal], qty: Decimal) -> set[Decimal]:
    return {round_money(p) for p in prices} | {round_money(p * qty) for p in prices}


def _other_quotes(db: Session, no: str, supplier: str) -> set[Decimal]:
    """Every other supplier's quoted figures on every line, every revision: price, net price, line value, quote total,
    and the prices in replies still to check."""
    found: set[Decimal] = set()
    totals: dict[str, Decimal] = {}
    for quote_no, price, discount, qty, charges in db.execute(
        text(
            "select q.no, ql.unit_price, ql.discount_pct, coalesce(ql.qty, rl.qty), "
            "q.freight + q.packing_forwarding + q.insurance + q.one_off_charge "
            "from quote_line ql join quote q on q.no = ql.quote_no "
            "join rfq_line rl on rl.rfq_no = q.rfq_no and rl.line_no = ql.rfq_line_no "
            "where q.rfq_no = :n and q.supplier_code <> :s"
        ),
        {"n": no, "s": supplier},
    ):
        net = round_money(net_unit_price(price, discount))
        found |= {round_money(Decimal(price)), net, round_money(net * Decimal(qty))}
        totals[quote_no] = totals.get(quote_no, Decimal(charges or 0)) + round_money(net * Decimal(qty))
        found.add(round_money(totals[quote_no] - Decimal(charges or 0)))
    found |= {round_money(t) for t in totals.values()}
    for reading, proposal in db.execute(
        text(
            "select reading, proposal from quote_draft where rfq_no = :n and supplier_code is distinct from :s "
            "and status = any(:st)"
        ),
        {"n": no, "s": supplier, "st": list(negotiation_map.ASKING)},
    ):
        found |= {round_money(x) for x in _numbers_in(reading) + _numbers_in(proposal)}
    return found


def _secrets(
    db: Session, no: str, supplier: str, item: dict[str, Any], ask_price: Decimal, final: bool
) -> leaks.Secrets:
    """What a message to `supplier` about `item` must not give away (formulas/message_leaks.py): the walk-away always,
    the target in every round but the final one (and then only this item's), other suppliers' prices and names."""
    amounts: set[Decimal] = set()
    for each in item["_all"]:
        qty = Decimal(each["qty"])
        if each["plan"]:
            secret = {Decimal(each["plan"]["walk_away"])}
            if not (final and each["line"] == item["line"]):
                secret.add(Decimal(each["plan"]["target"]))
            amounts |= _with_totals(secret, qty)
        prices = {Decimal(lane[k]) for lane in each["lanes"] if lane["supplier"] != supplier for k in ("now", "first")
                  if lane.get(k)}  # fmt: skip
        amounts |= _with_totals(prices, qty)
        if each["plan"] and each["plan"]["target_basis"] == "market":  # the index behind a target gives it away
            amounts |= _with_totals({Decimal(each["plan"]["basis_ref"]["price"])}, qty)
    amounts |= _other_quotes(db, no, supplier)
    qty = Decimal(item["qty"])
    plan = item["plan"]
    target, walk = Decimal(plan["target"]), Decimal(plan["walk_away"])
    last = Decimal(plan["ask"] or plan["target"])  # no last price paid: the target stands in for it
    mine = next(Decimal(lane["now"]) for lane in item["lanes"] if lane["supplier"] == supplier)
    others = [Decimal(lane["now"]) for lane in item["lanes"] if lane["supplier"] != supplier and lane.get("now")]
    marks = [target, walk, *others]
    # differences that, beside the ask or the supplier's own quote, give a mark away
    derived = {abs(a - b) for a in (last, ask_price, mine) for b in marks} - {Decimal(0)}
    derived = _with_totals(derived, qty)
    percents: set[Decimal] = set()
    for a, b in [(target, last), (walk, target), (walk, last), *((m, ask_price) for m in marks),
                 *((mine, m) for m in marks)]:  # fmt: skip
        for base in (a, b):
            got = leaks.percent_of(abs(a - b), base)
            if got:
                percents.add(got)
    allowed_percents = {p for p in (leaks.percent_of(mine - ask_price, mine), leaks.percent_of(mine - ask_price, ask_price))
                        if p is not None}  # fmt: skip
    names: list[str] = []
    own: list[str] = []
    for code, legal, trade in db.execute(
        text(
            "select s.code, s.legal_name, s.trade_name from supplier s where s.code in "
            "(select supplier_code from rfq_supplier where rfq_no = :n union select supplier_code from quote where rfq_no = :n "
            "union select supplier_code from quote_draft where rfq_no = :n and supplier_code is not null)"
        ),
        {"n": no},
    ):
        values = [str(v) for v in (legal, trade) if v and str(v).strip()]
        if code == supplier:
            own += values
        else:
            names += values + ([str(code)] if len(str(code)) >= 4 else [])
    return leaks.Secrets(
        amounts=amounts, derived=derived, percents=percents, names=names, allowed_percents=allowed_percents,
        allowed_text=own,
    )  # fmt: skip


def _facts(db: Session, no: str, item: dict[str, Any], lane: dict[str, Any], req: AskRequest, price: Decimal,
           reply_by: date, buyer: str, final: bool) -> words.Facts:  # fmt: skip
    quote_date, location = db.execute(
        text(
            "select q.received_on, coalesce(l.name, '') from quote q join rfq r on r.no = q.rfq_no "
            "left join location l on l.code = r.delivery_location where q.no = :q"
        ),
        {"q": lane["quote_no"]},
    ).one()
    return words.Facts(
        supplier_name=lane["name"], item_name=item["name"], qty=Decimal(item["qty"]),
        uom=item["uom"], location=location or "our plant", quote_date=quote_date, ask=price, reply_by=reply_by,
        freight=req.freight, final=final, buyer=buyer, company=notifications.company_name(db),
        secrets=_secrets(db, no, req.supplier, item, price, final),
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
    permissions.need(db, user_id, "rfq.send", location=_location(db, no))
    item, lane = _find(db, no, req.line, req.supplier, today)
    plan = item["plan"]
    slot = negotiation_slot(db, no, req.supplier, today)
    final = req.final or slot["last"]  # the last round asks for the target, in best-and-final words
    most = _round_price(plan, final)
    price = most
    if req.price is not None:
        if req.price <= 0 or req.price > most:
            raise _too_high(most, final)
        price = round_money(req.price)
    reply_by = req.reply_by or _default_reply_by(db, today, _location(db, no))
    facts = _facts(db, no, item, lane, req, price, reply_by, _buyer_name(db, user_id), final)
    message, source = words.draft(db, no, facts, gateway)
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
            "saves": str(figures.saving_at_ask(replace(_plan_of(plan), ask=price), qty)),
            "sends": f"Round {slot['round']} asks for {'the target' if final else 'the last price paid'}, {words.rupees(most)}.",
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
    if close_stale(db, no, today):  # a plan on old figures closes before the buyer asks for the new ones
        db.commit()
    item, _ = _find(db, no, req.line, req.supplier, today)
    state = approval_state(db, no, item, today)
    if not state["needed"]:
        raise AskError("The buyer's own band covers this item; no approval is needed.")
    if state["state"] != "none":
        return state
    plan = item["plan"]
    value = _band_value(item)
    try:  # the person the `po` rows name for this value, never the buyer (as for an award)
        _, step = award_approval.approver_for(db, value, today, org_code_of(db, int(actor.id)))
    except approval_rules.ApprovalRuleError as exc:
        raise AskError(f"No one is set up to approve this plan: {exc}") from None
    pid = proposals.propose(
        db, actor, action=ACTION, required_permission=PERMISSION, value=value, commit=False,
        summary=(
            f"Approve the negotiation plan for {item['name']} on {no}: target {format_inr(Decimal(plan['target']))}, "
            f"walk-away {format_inr(Decimal(plan['walk_away']))} a unit"
        ),
        payload={"rfq_no": no, "line": item["line"], "target": plan["target"], "walk_away": plan["walk_away"],
                 "ask": plan["ask"], "buyer": actor.id, "tenant": tenant, "approver": step.approver,
                 "delegate": step.delegate},
    )  # fmt: skip
    db.commit()
    return {"needed": True, "state": "pending", "proposal_id": pid}


def may_approve(db: Session, payload: dict[str, Any], user_id: int) -> bool:
    """Only the approver the `po` rows named for the plan's value, or their deputy; never the buyer who asked."""
    if str(user_id) == str(payload.get("buyer")):
        return False
    return org_code_of(db, user_id) in {payload.get("approver"), payload.get("delegate")} - {None}


def _stale_reason(items: list[dict[str, Any]], payload: dict[str, Any]) -> str | None:
    """Why a plan proposal no longer matches its item's figures, or None while it still does."""
    item = next((i for i in items if i["line"] == int(payload["line"])), None)
    plan = item["plan"] if item else None
    if not plan:
        return "the item has no target any more"
    if (plan["target"], plan["walk_away"]) == (payload["target"], payload["walk_away"]):
        return None
    return (
        f"the target or the walk-away moved (now {format_inr(Decimal(plan['target']))} and "
        f"{format_inr(Decimal(plan['walk_away']))} a unit)"
    )


def is_current(db: Session, payload: dict[str, Any], today: date) -> bool:
    """The plan's figures still match its item's (read only: the Manager's inbox hides one that moved)."""
    items = negotiation_map.build(db, str(payload["rfq_no"]), today, can_send=True)["items"]
    return _stale_reason(items, payload) is None


def close_stale(db: Session, no: str, today: date) -> dict[int, str]:
    """Pending plan proposals of this RFQ whose target or walk-away moved are withdrawn with the reason: nobody
    approves old figures, and the buyer asks again for the new ones. The caller commits."""
    pending = db.execute(
        text(
            "select id, payload from proposal where action = :a and status = 'pending' and payload->>'rfq_no' = :n"
        ),
        {"a": ACTION, "n": no},
    ).all()  # fmt: skip
    if not pending:
        return {}
    items = negotiation_map.build(db, no, today, can_send=True)["items"]
    closed: dict[int, str] = {}
    for pid, payload in pending:
        why = _stale_reason(items, dict(payload))
        if why:
            proposals.withdraw(db, int(pid), None, f"closed: {why}", commit=False, stale=True)
            closed[int(pid)] = why
    return closed


def close_stale_everywhere(db: Session, today: date) -> dict[int, str]:
    """Every RFQ with a plan waiting for the Manager (a setting the figures follow changed). The caller commits."""
    closed: dict[int, str] = {}
    for (no,) in db.execute(
        text("select distinct payload->>'rfq_no' from proposal where action = :a and status = 'pending'"), {"a": ACTION}
    ).all():
        closed |= close_stale(db, str(no), today)
    return closed


@proposals.guard(ACTION)
def _guard(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    if actor.kind != "user" or not may_approve(db, payload, int(actor.id)):
        who = award_approval.person(db, payload.get("approver"))
        raise permissions.PermissionDenied(f"the negotiation plan of {payload['rfq_no']} waits for {who}")
    no, today = str(payload["rfq_no"]), business_today()
    why = _stale_reason(negotiation_map.build(db, no, today, can_send=True)["items"], payload)
    if why is None:
        return
    close_stale(db, no, today)  # this one and any other of the RFQ whose figures moved
    db.commit()
    raise proposals.StaleError(f"This plan is closed: {why}. The buyer asks again for the new figures.")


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
    slot = negotiation_slot(db, no, req.supplier, today)
    final = req.final or slot["last"]
    most = _round_price(item["plan"], final)
    if req.price <= 0 or req.price > most:
        raise _too_high(most, final)
    price = round_money(req.price)
    facts = _facts(db, no, item, lane, req, price, req.reply_by, "", final)
    refused = words.problems(req.message, facts)
    if refused:
        db.rollback()
        raise AskError("The message cannot go: it holds " + "; ".join(dict.fromkeys(refused)) + ".", 422)
    approval = approval_state(db, no, item, today)
    if approval["needed"] and approval["state"] != "approved":
        raise AskError("The Manager has to approve the target and the walk-away before this is sent.")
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
