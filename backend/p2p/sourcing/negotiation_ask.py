"""The Draft negotiation panel and its Send (owner, 12 and 14 Dec): one message to one supplier, every item ticked for it.

`panel` drafts the message and shows the buyer's plan; `send` checks it once more and sends it as a counter-offer
(sourcing/negotiations.py: the round, the signed link, the audit row, the mail). The buyer's Send is the approval
(N-c). The items of a message, and what each asks for, are sourcing/negotiation_picks.py: round 1 asks the last price
paid, the final round the target (a message about one item is the one of ai_steps/negotiation_message.py, about several
or with no figure the one of negotiation_round_message.py). When an item's best offer is above the buyer's order band,
the buyer first asks for the Manager's approval of its target and walk-away: a proposal (`rfq.negotiation_plan`) that
only records the approval; Send refuses until every such item is approved for these very figures. The walk-away is never
sent, the target only where the message asks for it; a message is refused if it holds a figure kept back, another
supplier's price or another supplier's name (negotiation_secrets.py).
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import negotiation_message as words
from p2p.ai_steps import negotiation_round_message as round_words
from p2p.approvals import rules as approval_rules
from p2p.approvals.workflow import org_code_of
from p2p.formulas import negotiation as figures
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_inr
from p2p.platform import audit, notifications, permissions, proposals, reference
from p2p.platform.sod import Actor
from p2p.sourcing import award_approval, negotiation_map, negotiations
from p2p.sourcing import negotiation_picks as picks_of
from p2p.sourcing.negotiation_picks import AskError as AskError  # noqa: PLC0414 - the screens import it from here
from p2p.sourcing.negotiation_picks import Pick
from p2p.sourcing.negotiation_secrets import message_secrets

ACTION = "rfq.negotiation_plan"
PERMISSION = "po.approve"
KIND_WORDS = {"last_paid": "the last price paid", "target": "the target", "best_final": "the best and final price"}


class AskRequest(BaseModel):
    line: int = Field(ge=1)  # the item the buyer opened the panel from
    lines: list[int] = Field(
        default_factory=list, max_length=200
    )  # the items ticked; none: the supplier's default ticks
    supplier: str = Field(min_length=1, max_length=40)
    freight: Literal["included", "extra"] = "extra"  # asks are net prices: freight and packing stay as quoted
    reply_by: date | None = None
    final: bool = False
    price: Decimal | None = None  # the price of `line`, when the buyer sets one lower than the round's ask
    prices: dict[int, Decimal] = Field(default_factory=dict, max_length=200)  # the same, per item


class AskSend(AskRequest):
    reply_by: date
    message: str = Field(min_length=1, max_length=2000)
    round: int | None = Field(default=None, ge=1)


def _prices(req: AskRequest) -> dict[int, Decimal]:
    return {**({req.line: req.price} if req.price is not None else {}), **req.prices}


def _items(db: Session, no: str, today: date) -> list[dict[str, Any]]:
    return negotiation_map.build(db, no, today, can_send=True)["items"]  # type: ignore[no-any-return]


def _find(db: Session, no: str, line: int, supplier: str, today: date) -> tuple[dict[str, Any], dict[str, Any]]:
    items = _items(db, no, today)
    item = next((i for i in items if i["line"] == line), None)
    if item is None:
        raise AskError("This item is not on the RFQ.", 422)
    why = picks_of.refusal(item, supplier)
    if why:
        raise AskError(why, 422)
    lane = picks_of.lane_of(item, supplier)
    assert lane is not None
    item["_all"] = items  # every item's figures stay secret in a message about this one
    return item, lane


def _lines_of(items: list[dict[str, Any]], req: AskRequest) -> list[int]:
    """The items of the message: the ticked ones, else the supplier's default ticks. An opener that cannot be asked about
    is refused by its reason when nothing else is left."""
    if req.lines:
        return req.lines
    found = picks_of.default_lines(items, req.supplier, req.line)
    if not found:
        opener = next((i for i in items if i["line"] == req.line), None)
        why = picks_of.refusal(opener, req.supplier) if opener else "This item is not on the RFQ."
        raise AskError(why or "Tick at least one item to ask this supplier about.", 422)
    return found


def _picks(
    db: Session, no: str, req: AskRequest, today: date
) -> tuple[list[dict[str, Any]], dict[str, Any], bool, list[Pick]]:
    items = _items(db, no, today)
    slot = negotiation_slot(db, no, req.supplier, today)
    final = req.final or slot["last"]  # the last round asks for the target, in best-and-final words
    return items, slot, final, picks_of.resolve(items, req.supplier, _lines_of(items, req), final, _prices(req))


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
    if item["plan"] is None:  # no target and walk-away to approve: the ask carries no figure
        return {"needed": False, "state": "none", "proposal_id": None}
    value = _band_value(item)
    needed = needs_manager(db, value, today)
    found = _plan_proposal(db, no, item["line"], item["plan"]) if needed else None
    return {
        "needed": needed,
        "state": found["status"] if found else "none",
        "proposal_id": found["id"] if found else None,
    }


def _single_facts(db: Session, no: str, pick: Pick, req: AskRequest, reply_by: date, buyer: str, final: bool,
                  items: list[dict[str, Any]]) -> words.Facts:  # fmt: skip
    """The message about one item with a figure (the wording of ai_steps/negotiation_message.py)."""
    item, lane = pick.item, pick.lane
    assert pick.price is not None
    quote_date, location = db.execute(
        text(
            "select q.received_on, coalesce(l.name, '') from quote q join rfq r on r.no = q.rfq_no "
            "left join location l on l.code = r.delivery_location where q.no = :q"
        ),
        {"q": lane["quote_no"]},
    ).one()
    return words.Facts(
        supplier_name=lane["name"], item_name=item["name"], qty=Decimal(item["qty"]),
        uom=item["uom"], location=location or "our plant", quote_date=quote_date, ask=pick.price, reply_by=reply_by,
        freight=req.freight, final=final or pick.ask.kind == "best_final", buyer=buyer,
        company=notifications.company_name(db), secrets=message_secrets(db, no, req.supplier, [pick], items),
    )  # fmt: skip


def _facts(db: Session, no: str, item: dict[str, Any], lane: dict[str, Any], req: AskRequest, price: Decimal,
           reply_by: date, buyer: str, final: bool) -> words.Facts:  # fmt: skip
    """The facts of a message about one item at one price (the figures the item map `_find` returned)."""
    pick = Pick(item, lane, picks_of.round_ask(item, final), price)
    return _single_facts(db, no, pick, req, reply_by, buyer, final, item["_all"])


def _round_facts(db: Session, no: str, picks: list[Pick], req: AskRequest, reply_by: date, buyer: str, final: bool,
                 items: list[dict[str, Any]]) -> round_words.RoundFacts:  # fmt: skip
    location = db.execute(
        text(
            "select coalesce(l.name, '') from rfq r left join location l on l.code = r.delivery_location where r.no = :n"
        ),
        {"n": no},
    ).scalar()
    return round_words.RoundFacts(
        supplier_name=picks[0].lane["name"], location=location or "our plant", reply_by=reply_by,
        asks=[round_words.Ask(p.item["name"], Decimal(p.item["qty"]), p.item["uom"], p.price, p.ask.kind == "best_final",
                        p.ask.kind != "last_paid")
              for p in picks],
        freight=req.freight, final=final, buyer=buyer, company=notifications.company_name(db),
        secrets=message_secrets(db, no, req.supplier, picks, items),
    )  # fmt: skip


def _buyer_name(db: Session, user_id: int) -> str:
    return str(
        db.execute(text("select display_name from user_profile where user_id = :u"), {"u": user_id}).scalar() or ""
    )


def _default_reply_by(db: Session, today: date, location: str | None) -> date:
    days = int(negotiation_map.setting(db, "default_rfq_response_days") or 5)
    return reference.calendar_for_location(db, location).add_working_days(today, days)


def _approvals(db: Session, no: str, picks: list[Pick], today: date) -> dict[str, Any]:
    """The Manager's approval over every item of the message: needed if any item needs it, approved when all are."""
    states = [approval_state(db, no, p.item, today) for p in picks if p.price is not None]
    needing = [x for x in states if x["needed"]]
    if not needing:
        return {"needed": False, "state": "none", "proposal_id": None}
    pending = next((x for x in needing if x["state"] == "pending"), None)
    state = "none" if any(x["state"] == "none" for x in needing) else "pending" if pending else "approved"
    shown = pending or needing[0]
    return {"needed": True, "state": state, "proposal_id": shown["proposal_id"]}


def _sends(slot: dict[str, Any], picks: list[Pick]) -> str:
    kinds = list(dict.fromkeys(p.ask.kind for p in picks))
    what = " and ".join(KIND_WORDS[k] for k in kinds)
    only = picks[0].price if len(picks) == 1 else None
    return f"Round {slot['round']} asks for {what}" + (f", {words.rupees(only)}." if only is not None else ".")


def _item_view(db: Session, no: str, pick: Pick, ticked: bool, today: date) -> dict[str, Any]:
    item, plan = pick.item, pick.item["plan"]
    qty = Decimal(item["qty"])
    saves = None
    if plan and pick.price is not None:
        base = figures.Plan(Decimal(plan["ask"]) if plan["ask"] else None, Decimal(plan["target"]),
                            Decimal(plan["walk_away"]), Decimal(plan["best"]))  # fmt: skip
        saves = str(figures.saving_at_ask(replace(base, ask=pick.price), qty))
    return {
        "line": item["line"], "name": item["name"], "qty": item["qty"], "uom": item["uom"], "ticked": ticked,
        "kind": pick.ask.kind, "price": None if pick.price is None else str(pick.price), "saves": saves,
        "most": None if pick.ask.price is None else str(pick.ask.price),
        "plan": {"last_paid": plan["ask"], "target": plan["target"], "walk_away": plan["walk_away"],
                 "their_quote": pick.lane["now"]} if plan else {"their_quote": pick.lane["now"]},
        "last_paid": item["last_paid"],
        "approval": approval_state(db, no, item, today) if pick.price is not None else {"needed": False, "state": "none", "proposal_id": None},
    }  # fmt: skip


def _unticked(items: list[dict[str, Any]], supplier: str, final: bool, ticked: set[int]) -> list[Pick]:
    """Items this supplier could also be asked about, offered as unticked boxes."""
    out = []
    for item in items:
        if int(item["line"]) in ticked or picks_of.refusal(item, supplier):
            continue
        lane = picks_of.lane_of(item, supplier)
        assert lane is not None
        got = picks_of.round_ask(item, final)
        out.append(Pick(item, lane, got, got.price))
    return out


def panel(
    db: Session, no: str, req: AskRequest, user_id: int, today: date, gateway: Any | None = None
) -> dict[str, Any]:
    permissions.need(db, user_id, "rfq.send", location=_location(db, no))
    items, slot, final, picks = _picks(db, no, req, today)
    reply_by = req.reply_by or _default_reply_by(db, today, _location(db, no))
    buyer = _buyer_name(db, user_id)
    if len(picks) == 1 and picks[0].price is not None:
        facts = _single_facts(db, no, picks[0], req, reply_by, buyer, final, items)
        message, source = words.draft(db, no, facts, gateway)
    else:  # several items, or none with a figure: written from the template, never by a model
        message, source = (
            round_words.template(_round_facts(db, no, picks, req, reply_by, buyer, final, items)),
            "template",
        )
    email = db.execute(
        text("select email from rfq_supplier where rfq_no = :n and supplier_code = :s"), {"n": no, "s": req.supplier}
    ).scalar()
    first = picks[0]
    plan = first.item["plan"]
    ticked = {int(p.item["line"]) for p in picks}
    others = [
        {"supplier": x["supplier"], "name": x["name"]}
        for x in first.item["lanes"] if x["eligible"] and x["supplier"] != req.supplier
    ]  # fmt: skip
    views = [_item_view(db, no, p, True, today) for p in picks]
    views += [_item_view(db, no, p, False, today) for p in _unticked(items, req.supplier, final, ticked)]
    views.sort(key=lambda v: v["line"])
    return {
        "rfq": no, "line": first.item["line"], "round": slot["round"], "last_round": slot["last"],
        "blocked": slot["blocked"],
        "supplier": {"code": req.supplier, "name": first.lane["name"], "email": email, "others": others},
        "item": {"name": first.item["name"], "qty": first.item["qty"], "uom": first.item["uom"]},
        "plan": {"last_paid": plan["ask"], "target": plan["target"], "walk_away": plan["walk_away"], "their_quote": first.lane["now"]}
        if plan else {"last_paid": None, "target": None, "walk_away": None, "their_quote": first.lane["now"]},
        "items": views,
        "ask": {
            "price": None if first.price is None else str(first.price), "freight": req.freight,
            "reply_by": reply_by.isoformat(), "final": req.final, "sends": _sends(slot, picks),
            "saves": str(sum((Decimal(v["saves"]) for v in views if v["ticked"] and v["saves"]), Decimal("0.00"))),
        },
        "subject": f"[Counter-offer round {slot['round']}] {no}",
        "message": message, "drafted_by": source, "approval": _approvals(db, no, picks, today),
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


def _propose(db: Session, tenant: str, no: str, item: dict[str, Any], actor: Actor, today: date) -> int:
    plan = item["plan"]
    value = _band_value(item)
    try:  # the person the `po` rows name for this value, never the buyer (as for an award)
        _, step = award_approval.approver_for(db, value, today, org_code_of(db, int(actor.id)))
    except approval_rules.ApprovalRuleError as exc:
        raise AskError(f"No one is set up to approve this plan: {exc}") from None
    return proposals.propose(
        db, actor, action=ACTION, required_permission=PERMISSION, value=value, commit=False,
        summary=(
            f"Approve the negotiation plan for {item['name']} on {no}: target {format_inr(Decimal(plan['target']))}, "
            f"walk-away {format_inr(Decimal(plan['walk_away']))} a unit"
        ),
        payload={"rfq_no": no, "line": item["line"], "target": plan["target"], "walk_away": plan["walk_away"],
                 "ask": plan["ask"], "buyer": actor.id, "tenant": tenant, "approver": step.approver,
                 "delegate": step.delegate},
    )  # fmt: skip


def ask_approval(db: Session, tenant: str, no: str, req: AskRequest, actor: Actor, today: date) -> dict[str, Any]:
    """The buyer asks the Manager to approve the target and the walk-away of each item of the message that needs it."""
    permissions.need(db, int(actor.id), "rfq.send", location=_location(db, no))
    if close_stale(db, no, today):  # a plan on old figures closes before the buyer asks for the new ones
        db.commit()
    _, _, _, picks = _picks(db, no, req, today)
    states = [(p, approval_state(db, no, p.item, today)) for p in picks if p.price is not None]
    if not any(state["needed"] for _, state in states):
        raise AskError("The buyer's own band covers this item; no approval is needed.")
    for pick, state in states:
        if state["needed"] and state["state"] == "none":
            _propose(db, tenant, no, pick.item, actor, today)
    db.commit()
    return _approvals(db, no, picks, today)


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


def _unapproved(db: Session, no: str, picks: list[Pick], today: date) -> list[str]:
    return [
        p.item["name"] for p in picks
        if p.price is not None and (state := approval_state(db, no, p.item, today))["needed"] and state["state"] != "approved"
    ]  # fmt: skip


def send(db: Session, tenant: str, no: str, req: AskSend, actor: Actor, now: datetime) -> dict[str, Any]:
    if actor.kind != "user":
        raise AskError("A buyer must send every counter-offer.", 403)
    today = now.astimezone(IST).date()
    permissions.need(db, int(actor.id), "rfq.send", location=_location(db, no))
    items, slot, final, picks = _picks(db, no, req, today)
    if len(picks) == 1 and picks[0].price is not None:
        refused = words.problems(req.message, _single_facts(db, no, picks[0], req, req.reply_by, "", final, items))
    else:
        refused = round_words.problems(req.message, _round_facts(db, no, picks, req, req.reply_by, "", final, items))
    if refused:
        db.rollback()
        raise AskError("The message cannot go: it holds " + "; ".join(dict.fromkeys(refused)) + ".", 422)
    waiting = _unapproved(db, no, picks, today)
    if waiting:
        raise AskError(
            f"The Manager has to approve the target and the walk-away of {', '.join(waiting)} before this is sent."
        )
    if slot["blocked"]:
        raise AskError(slot["blocked"])
    targets = {int(p.item["line"]): p.price for p in picks}
    draft = negotiations.CounterOffer(
        suppliers=[req.supplier], targets=targets, reply_by=req.reply_by, final_round=req.final,
        expected_round=req.round or slot["round"], join_open_round=True, message=req.message,
    )  # fmt: skip
    try:
        number = negotiations.send(db, tenant, no, draft, actor, now)
    except negotiations.NegotiationError as exc:
        db.rollback()
        raise AskError(str(exc), exc.status) from None
    first = picks[0]
    audit.record(
        db, actor, "rfq.negotiation.ask", "rfq", no,
        after={"line": first.item["line"], "supplier": req.supplier,
               "ask": None if first.price is None else str(first.price),
               "lines": {str(p.item["line"]): {"ask": None if p.price is None else str(p.price), "kind": p.ask.kind}
                         for p in picks},
               "freight": req.freight, "round": number, "final": req.final,
               "plan_approval": _approvals(db, no, picks, today)["proposal_id"]},
    )  # fmt: skip
    return {"round": number, "supplier": req.supplier, "lines": [int(p.item["line"]) for p in picks]}
