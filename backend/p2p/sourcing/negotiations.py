"""Buyer-initiated counter-offers. Each response belongs to one supplier and one quote revision."""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.orders import net_unit_price
from p2p.orders import quotes
from p2p.platform import audit, emails, permissions, public_url, signing
from p2p.platform.sod import Actor
from p2p.sourcing import notes

LINK = signing.Signer("rfq-counter-offer")
ROUND_SUBJECT = re.compile(r"\[Counter-offer round ([1-9][0-9]{0,7})\]", re.IGNORECASE)


class NegotiationError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class CounterOffer(BaseModel):
    suppliers: list[str] = Field(min_length=1, max_length=50)
    targets: dict[int, Decimal] = Field(default_factory=dict, max_length=500)
    percentage: Decimal | None = None
    reply_by: date
    note: str = Field(default="", max_length=2000)
    final_round: bool = False
    expected_round: int | None = Field(default=None, ge=1)
    join_open_round: bool = False  # the Negotiation tab: a supplier not yet asked this round joins it
    message: str | None = Field(default=None, max_length=2000)  # the buyer's own words, in place of the standard lines


class Answer(BaseModel):
    action: str
    prices: dict[int, Decimal] = Field(default_factory=dict, max_length=500)


def _price(value: Decimal) -> Decimal:
    if not value.is_finite() or not Decimal("0.01") <= value <= Decimal("99999999999999.99"):
        raise NegotiationError("Enter a positive unit price in rupees for each selected item.", 422)
    return round_money(value)


def _rfq(db: Session, no: str) -> dict[str, Any]:
    row = db.execute(text("select * from rfq where no = :n for update"), {"n": no}).mappings().first()
    if row is None:
        raise NegotiationError("RFQ not found.", 404)
    if row["status"] != "sent":
        raise NegotiationError("This RFQ has stopped collecting offers.")
    return dict(row)


def _base_quote(db: Session, no: str, supplier: str) -> dict[str, Any]:
    row = (
        db.execute(
            text("select * from quote where rfq_no = :n and supplier_code = :s order by revision desc limit 1"),
            {"n": no, "s": supplier},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NegotiationError("A supplier needs a submitted quote before receiving a counter-offer.")
    return dict(row)


def _lines(db: Session, quote_no: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            text(
                "select l.*, i.description as name, i.uom from quote_line l join quote q on q.no = l.quote_no "
                "join rfq_line i on i.rfq_no = q.rfq_no and i.line_no = l.rfq_line_no "
                "where l.quote_no = :q order by l.rfq_line_no"
            ),
            {"q": quote_no},
        ).mappings()
    ]


def round_limit(db: Session) -> int:
    value = db.execute(text("select value from org_setting where key = 'rfq_negotiation_rounds'")).scalar()
    return int(value or "2")


def pending(db: Session, no: str, today: date) -> bool:
    return (
        db.execute(
            text(
                "select exists(select 1 from rfq_counter_offer where rfq_no = :n and response is null and reply_by >= :d)"
            ),
            {"n": no, "d": today},
        ).scalar_one()
        is True
    )


def open_round(db: Session, no: str, latest: int, final: bool, suppliers: list[str]) -> bool:
    """The latest round still takes another supplier: no one has answered it, it is not the final round and none of
    these suppliers has been asked in it (one counter-offer a supplier a round)."""
    if latest < 1 or final:
        return False
    return (
        db.execute(
            text(
                "select not exists(select 1 from rfq_counter_offer where rfq_no = :n and round = :r "
                "and (response is not null or supplier_code = any(:s)))"
            ),
            {"n": no, "r": latest, "s": list(suppliers)},
        ).scalar_one()
        is True
    )


def started(db: Session, no: str) -> bool:
    return (
        db.execute(text("select exists(select 1 from rfq_counter_offer where rfq_no = :n)"), {"n": no}).scalar_one()
        is True
    )


def mark_viewed(db: Session, no: str, supplier: str, actor: Actor, now: datetime) -> None:
    changed = db.execute(
        text(
            "update rfq_supplier set viewed_at = :at where rfq_no = :n and supplier_code = :s "
            "and invited_at is not null and viewed_at is null returning supplier_code"
        ),
        {"n": no, "s": supplier, "at": now},
    ).scalar()
    if changed:
        audit.record(db, actor, "rfq.view", "rfq", no, after={"supplier": supplier})


def history(db: Session, no: str, today: date, *, supplier: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "id": row["id"], "supplier": row["supplier_code"], "round": row["round"],
            "sent_at": row["sent_at"], "reply_by": row["reply_by"], "final_round": row["final_round"],
            "note": row["note"], "targets": row["targets"], "responded_at": row["responded_at"],
            "status": row["response"] or ("expired" if row["reply_by"] < today else "pending"),
            "base_prices": row["base_prices"], "response_quote_no": row["response_quote_no"],
            "response_prices": row["response_prices"] or {},
        }
        for row in db.execute(
            text(
                "select c.*, (select jsonb_object_agg(l.rfq_line_no, "
                "round(l.unit_price * (1 - l.discount_pct / 100), 2)::text) from quote_line l "
                "where l.quote_no = c.base_quote_no and c.targets ? l.rfq_line_no::text) as base_prices, "
                "(select jsonb_object_agg(l.rfq_line_no, round(l.unit_price * (1 - l.discount_pct / 100), 2)::text) "
                "from quote_line l where l.quote_no = c.response_quote_no and c.targets ? l.rfq_line_no::text) "
                "as response_prices from rfq_counter_offer c "
                "where c.rfq_no = :n and (cast(:s as text) is null or c.supplier_code = :s) "
                "order by c.round, c.supplier_code"
            ),
            {"n": no, "s": supplier},
        ).mappings()
    ]  # fmt: skip


def summary(
    db: Session,
    comparison: quotes.Comparison,
    status: str,
    today: date,
    *,
    can_send: bool,
) -> dict[str, Any]:
    no = comparison.rfq_no
    rounds = history(db, no, today)
    limit = round_limit(db)
    number = max((row["round"] for row in rounds), default=0)
    available = (
        status == "sent"
        and can_send
        and number < limit
        and not any(row["final_round"] or row["status"] == "pending" for row in rounds)
    )
    targets = []
    if status == "sent" and can_send:
        for line in comparison.lines:
            figures = notes.negotiation_figures(db, no, line, today)
            if figures:
                targets.append(figures)
    return {"rounds": rounds, "next_round": number + 1, "limit": limit, "can_send": available, "targets": targets}


def _targets(draft: CounterOffer, lines: list[dict[str, Any]], awarded: set[int]) -> dict[str, str]:
    offered = {line["rfq_line_no"]: line for line in lines if line["rfq_line_no"] not in awarded}
    if draft.percentage is not None:
        return {
            str(no): str(
                _price(net_unit_price(line["unit_price"], line["discount_pct"]) * (1 - draft.percentage / 100))
            )
            for no, line in offered.items()
        }
    return {str(no): str(_price(price)) for no, price in draft.targets.items() if no in offered}


def send(db: Session, tenant: str, no: str, draft: CounterOffer, actor: Actor, now: datetime) -> int:
    if actor.kind != "user":
        raise NegotiationError("A buyer must send every counter-offer.", 403)
    today = now.astimezone(IST).date()
    rfq = _rfq(db, no)
    permissions.need(db, int(actor.id), "rfq.send", location=rfq["delivery_location"])
    previous = db.execute(
        text("select coalesce(max(round), 0), bool_or(final_round) from rfq_counter_offer where rfq_no = :n"),
        {"n": no},
    ).one()
    number = int(previous[0]) + 1
    joining = draft.join_open_round and open_round(db, no, int(previous[0]), bool(previous[1]), draft.suppliers)
    if joining:
        number = int(previous[0])
    if draft.expected_round is not None and draft.expected_round != number:
        raise NegotiationError("This round was already sent. Reload the RFQ to see its replies.")
    if not joining and (previous[0] >= round_limit(db) or previous[1]):
        raise NegotiationError("The RFQ has reached its final negotiation round.")
    if not joining and pending(db, no, today):
        raise NegotiationError("Wait for this round's replies or for its deadline before starting another round.")
    if draft.reply_by < today:
        raise NegotiationError("Choose today or a later reply-by date.", 422)
    if draft.percentage is not None:
        if draft.targets or not draft.percentage.is_finite() or not 0 < draft.percentage < 100:
            raise NegotiationError("Use either item prices or a discount percentage above 0 and below 100.", 422)
    elif not draft.targets:
        raise NegotiationError("Enter at least one counter-offer price.", 422)
    awarded = set(
        db.execute(
            text(
                "select rfq_line_no from award where rfq_no = :n and status in ('final', 'approved') and lapsed_at is null"
            ),
            {"n": no},
        ).scalars()
    )
    used: set[int] = set()
    for supplier in dict.fromkeys(draft.suppliers):
        invite = db.execute(
            text(
                "select i.email from rfq_supplier i join supplier s on s.code = i.supplier_code "
                "where i.rfq_no = :n and i.supplier_code = :s and i.invited_at is not null and not i.declined "
                "and s.status in ('active', 'prospect') and exists (select 1 from supplier_contact c "
                "where c.supplier_code = i.supplier_code and lower(trim(c.email)) = lower(trim(i.email)))"
            ),
            {"n": no, "s": supplier},
        ).scalar()
        if not invite:
            raise NegotiationError("Select suppliers with an active invitation and an email address.", 422)
        if not quotes.quoted_on_time(db, no, supplier, rfq["due_date"]):
            raise NegotiationError("Each selected supplier must have quoted before the RFQ closed.", 422)
        base = _base_quote(db, no, supplier)
        if base["valid_until"] and base["valid_until"] < draft.reply_by:
            raise NegotiationError("The reply deadline must be within each selected quote's validity.", 422)
        lines = _lines(db, base["no"])
        targets = _targets(draft, lines, awarded)
        if not targets:
            raise NegotiationError("Each selected supplier needs a counter-offer on at least one quoted item.", 422)
        used.update(int(line) for line in targets)
        record = {
            "n": no,
            "s": supplier,
            "r": number,
            "q": base["no"],
            "targets": json.dumps(targets),
            "by": actor.id,
            "at": now,
            "due": draft.reply_by,
            "final": draft.final_round,
            "note": (draft.message or draft.note).strip(),
        }
        offer_id = db.execute(
            text(
                "insert into rfq_counter_offer (rfq_no, supplier_code, round, base_quote_no, targets, sent_by, "
                "sent_at, reply_by, final_round, note) values (:n, :s, :r, :q, cast(:targets as jsonb), :by, "
                ":at, :due, :final, :note) returning id"
            ),
            record,
        ).scalar_one()
        _mail(db, tenant, no, supplier, str(invite), offer_id, number, draft, targets, lines)
        audit.record(
            db, actor, "rfq.counter_offer.send", "rfq", no, after={**record, "targets": targets, "id": offer_id}
        )
    if set(draft.targets) - used:
        raise NegotiationError("Some prices do not match an unawarded item quoted by the selected suppliers.", 422)
    return number


def _mail(
    db: Session,
    tenant: str,
    no: str,
    supplier: str,
    address: str,
    offer_id: int,
    number: int,
    draft: CounterOffer,
    targets: dict[str, str],
    lines: list[dict[str, Any]],
) -> None:
    token = LINK.sign([tenant, supplier, no, offer_id, draft.reply_by.isoformat()])
    url = public_url.url(f"/api/supplier-portal/counter-offer/{token}")
    prices = "\n".join(
        f"{line['rfq_line_no']}. {line['name']} — {format_inr(Decimal(targets[str(line['rfq_line_no'])]))} per unit before GST"
        for line in lines
        if str(line["rfq_line_no"]) in targets
    )
    heading = "Best and final offer requested" if draft.final_round else "Counter-offer"
    example = ", ".join(f"{line}={price}" for line, price in targets.items())
    opening = (
        f"{draft.message.strip()}\n\n"
        if draft.message and draft.message.strip()
        else f"{heading} for {no}. Please respond by {draft.reply_by:%d %b %Y}.\n\n{prices}\n\n{draft.note.strip()}\n\n"
    )
    body = (
        f"{opening}Open your counter-offer or reply from your registered email address. Keep the subject "
        f"line and start your reply with Accept, Decline or Revise followed by your prices, for example: Revise {example}.\n\n"
    )
    emails.send_linked_email(
        db, address, f"[Counter-offer round {number}] {no}", body, secret=url, record=body + "(the link in the email)",
        linked_type="rfq", linked_ref=no, supplier_code=supplier, button_label="Open counter-offer",
    )  # fmt: skip


def email_answer(body: str) -> Answer:
    first = next((line.strip() for line in body.splitlines() if line.strip()), "")
    verb, _, details = first.partition(" ")
    if verb.lower() in ("accept", "decline") and not details:
        return Answer(action=verb.lower())
    if verb.lower() == "revise" and re.fullmatch(r"\d+=\d+(?:\.\d{1,2})?(?:\s*,\s*\d+=\d+(?:\.\d{1,2})?)*", details):
        parts = [pair.strip().split("=") for pair in details.split(",")]
        prices = {int(line): Decimal(price) for line, price in parts}
        if len(prices) == len(parts):
            return Answer(action="revise", prices=prices)
    raise NegotiationError("Reply with Accept, Decline or Revise and a price for every counter-offer item.", 422)


def respond(
    db: Session,
    no: str,
    supplier: str,
    offer_id: int,
    answer: Answer,
    actor: Actor,
    now: datetime,
    *,
    address: str,
    contact: int,
    email_id: int | None = None,
    auth: dict[str, Any] | None = None,
    received_on: date | None = None,
) -> str | None:
    offer = (
        db.execute(
            text("select * from rfq_counter_offer where id = :i and rfq_no = :n and supplier_code = :s"),
            {"i": offer_id, "n": no, "s": supplier},
        )
        .mappings()
        .first()
    )
    if offer is None:
        raise NegotiationError("Counter-offer not found.", 404)
    rfq = _rfq(db, no)
    # Read again under the RFQ lock so two replies cannot create two revisions.
    offer = db.execute(text("select * from rfq_counter_offer where id = :i"), {"i": offer_id}).mappings().one()
    today = received_on or now.astimezone(IST).date()
    if offer["response"] is not None:
        if email_id is not None and offer["response_email_id"] == email_id:
            return str(offer["response_quote_no"]) if offer["response_quote_no"] else None
        raise NegotiationError("This counter-offer already has a response.")
    if today > offer["reply_by"] or not quotes.quoted_on_time(db, no, supplier, rfq["due_date"]):
        raise NegotiationError("This counter-offer has expired. Ask the buyer to open another round.")
    if db.execute(
        text("select 1 from rfq_counter_offer where rfq_no = :n and round > :r limit 1"),
        {"n": no, "r": offer["round"]},
    ).first():
        raise NegotiationError("A newer negotiation round has superseded this counter-offer.")
    if answer.action not in ("accept", "revise", "decline") or (answer.prices and answer.action != "revise"):
        raise NegotiationError("Choose Accept, Revise or Decline.", 422)
    base = _base_quote(db, no, supplier)
    if base["no"] != offer["base_quote_no"]:
        raise NegotiationError("The supplier has a newer quote. Ask the buyer for a fresh counter-offer.")
    prices = {int(line): Decimal(price) for line, price in offer["targets"].items()}
    if answer.action == "revise":
        if prices.keys() != answer.prices.keys():
            raise NegotiationError("Enter a revised price for every counter-offer item.", 422)
        prices = {line: _price(price) for line, price in answer.prices.items()}
    quote_no = None
    if answer.action != "decline":
        quote_no = _revise(db, no, base, prices, actor, now, today, address, contact, email_id, auth)
    db.execute(
        text(
            "update rfq_counter_offer set response = :a, responded_at = :at, response_quote_no = :q, "
            "response_email_id = :email where id = :i"
        ),
        {"i": offer_id, "a": answer.action, "at": now, "q": quote_no, "email": email_id},
    )
    audit.record(
        db,
        actor,
        f"rfq.counter_offer.{answer.action}",
        "rfq",
        no,
        after={"id": offer_id, "round": offer["round"], "supplier": supplier, "quote": quote_no, "email": email_id},
    )
    return quote_no


def _revise(
    db: Session,
    no: str,
    base: dict[str, Any],
    prices: dict[int, Decimal],
    actor: Actor,
    now: datetime,
    today: date,
    address: str,
    contact: int,
    email_id: int | None,
    auth: dict[str, Any] | None,
) -> str:
    lines = []
    for row in _lines(db, base["no"]):
        line_no = row["rfq_line_no"]
        lines.append(
            quotes.QuoteLineInput(
                line_no,
                prices.get(line_no, row["unit_price"]),
                row["gst_rate"],
                Decimal(0) if line_no in prices else row["discount_pct"],
                row["delivery_days"],
                row["offered_brand"],
                row["moq"],
                row["deviation"],
                row["qty"],
            )
        )
    header = {
        key: base[key]
        for key in (
            "valid_until",
            "payment_terms_code",
            "delivery_terms",
            "packing_forwarding",
            "freight",
            "insurance",
            "one_off_charge",
            "one_off_label",
            "freight_included",
            "price_basis",
            "price_metal",
            "price_base_rate",
            "price_base_uom",
            "warranty_months",
            "deviations",
            "remarks",
        )
    }
    data = quotes.QuoteInput(
        base["supplier_code"],
        lines,
        **header,
        channel="email" if email_id else "portal",
        email_id=email_id,
        contact_id=contact,
        sender_address=address,
        sender_auth=auth,
        received_on=today,
    )
    return quotes.enter_counter_quote(db, no, data, actor, now=now)


def award_saving(
    db: Session,
    quote_no: str,
    supplier: str,
    no: str,
    line_no: int,
    unit_price: Decimal,
    qty: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    first = db.execute(
        text(
            "select l.unit_price, l.discount_pct from quote_line l join quote q on q.no = l.quote_no "
            "where q.rfq_no = :n and q.supplier_code = :s and l.rfq_line_no = :l and exists ("
            "select 1 from rfq_counter_offer c join quote revised on revised.no = c.response_quote_no "
            "join quote awarded on awarded.no = :q "
            "where c.rfq_no = q.rfq_no and c.supplier_code = q.supplier_code "
            "and revised.revision <= awarded.revision and c.targets ? cast(:l as text)) "
            "order by q.revision limit 1"
        ),
        {"n": no, "s": supplier, "l": line_no, "q": quote_no},
    ).first()
    if first is None:
        return None, None
    original = round_money(net_unit_price(first[0], first[1]))
    return original, round_money((original - unit_price) * qty)
