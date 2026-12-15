"""Quotes: a buyer enters what a supplier offered, the offers are compared, and the buyer selects a supplier per line.

All deterministic (plan step 6). A quote that fails a must-have is dropped with its reasons: it delivers after the need-by
date, it has expired, the supplier is not active or not approved for the category, its GST details are missing or its
rate is not the item's, or the quantity is below its minimum order. The rest are compared on total cost (price times
quantity, freight and other charges, and GST only when the input credit cannot be claimed), or on a weighted score of
price, delivery, quality and payment terms when the company's versioned rule says so. Equal results go by the rule's
tie-break. One supplier is the default: a line is split only when no one quote covers it, or the split saves at least
the rule's percent of the best single award; an award never uses more suppliers than the rule allows. A person confirms
the recommendation with a click; anything else, or fewer qualifying quotes than the route asked for, needs a written
reason. A price far below the others or the last price paid is a question, never a bargain taken
on trust. Whether a recommendation may be selected without a person is the autonomy gate's decision ('rfq.award').

On a period RFQ (task 12.2) a selection is not final: after the same checks it becomes an award decision that the
band's approver decides (sourcing/award_approval.py), no order is ever made from it, and it is never automatic. Award
rows count once final (an operational RFQ) or approved (a period RFQ); proposed, rejected and withdrawn ones do not.
"""

import io
import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.approvals.rules import ApprovalRuleError
from p2p.formulas import buying_route, selection_explain
from p2p.formulas import comparison as rules
from p2p.formulas import quantities as input_rules
from p2p.formulas import scoring as scoring_rules
from p2p.formulas import selection as sel
from p2p.formulas import small_decisions as small_formulas
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.orders import current_gst_rate, net_unit_price, quote_tax
from p2p.formulas.scope import Scope
from p2p.formulas.scoring import NEUTRAL
from p2p.formulas.sourcing import is_late
from p2p.formulas.suppliers import LABELS as DOCUMENT_LABELS
from p2p.formulas.words import count
from p2p.invoices import tolerances
from p2p.masters import prospects, regions
from p2p.orders import award_plan, selection_rule, short_award, small_decisions
from p2p.platform import audit, input_policy, proposals, small_rules, task_lifecycle, tasks, worker
from p2p.platform.read_memo import remembered
from p2p.platform.sod import Actor
from p2p.sourcing import documents, line_scope, mrp_shares, price_history, price_review
from p2p.suppliers import scoring

AWARD_DECISION = "rfq.award"
LIVE = "status in ('final', 'approved')"  # the award rows that count (readers elsewhere use the same words)
SERVICE = Actor("service", "award")


class QuoteError(Exception):
    pass


class QuoteInputError(QuoteError):
    """A field on the quote needs correcting."""


PROSPECT_REFUSED = "a prospect needs its identity checked before an award"


@dataclass
class QuoteLineInput:
    rfq_line_no: int
    unit_price: Decimal
    gst_rate: Decimal
    discount_pct: Decimal = Decimal(0)
    delivery_days: int | None = None
    offered_brand: str | None = None
    moq: Decimal | None = None
    deviation: str | None = None
    qty: Decimal | None = None  # the most the supplier offers, when less than asked; None for the whole quantity


@dataclass
class QuoteInput:
    supplier_code: str
    lines: list[QuoteLineInput]
    valid_until: date | None = None
    payment_terms_code: str | None = None
    delivery_terms: str | None = None
    packing_forwarding: Decimal = Decimal(0)
    freight: Decimal = Decimal(0)
    insurance: Decimal = Decimal(0)
    one_off_charge: Decimal = Decimal(0)  # tooling, pattern: charged once, counted in full in the delivered cost
    one_off_label: str | None = None
    freight_included: bool | None = None  # True: the supplier pays the freight (it is in the price); None: not said
    price_basis: str = "firm"  # "firm", or "linked" to the price of a metal (price_metal, with its base rate per unit)
    price_metal: str | None = None
    price_base_rate: Decimal | None = None
    price_base_uom: str | None = None
    warranty_months: int | None = None
    deviations: str | None = None
    document_ref: str | None = None
    channel: str = "entered"  # 'entered' (a buyer typed it, under their login) or 'email' (a confirmed draft)
    email_id: int | None = None
    sender_address: str | None = None
    contact_id: int | None = None
    sender_auth: dict[str, Any] | None = None  # the mail's sender authentication; None for a typed quote
    received_on: date | None = None  # an emailed quote: the business date the mail was stored (OP-4)
    remarks: str | None = None
    # The supplier's conditions. Left unset (None), a revision keeps the previous revision's; give 0 or False to drop one.
    min_order_value: Decimal | None = None  # the least goods value, before GST, the supplier will supply
    all_or_none: bool | None = None  # every item it quoted, or none of them


def preview(db: Session, rfq_no: str, data: QuoteInput) -> dict[str, Any]:
    """What a quote being typed comes to, with the comparison's own arithmetic: the goods at the quantity offered, the
    charges shared over them and GST at the rate this supplier charges. Nothing is saved (the buyer's live totals)."""
    asked = {
        int(no): Decimal(qty)
        for no, qty in db.execute(text("select line_no, qty from rfq_line where rfq_no = :n"), {"n": rfq_no})
    }
    registration = db.execute(
        text("select gst_reg_type from supplier where code = :c"), {"c": data.supplier_code}
    ).scalar()
    priced = [line for line in data.lines if line.rfq_line_no in asked]
    nets = [net_unit_price(line.unit_price, line.discount_pct) for line in priced]
    values = [
        round_money(
            (line.qty if line.qty is not None and line.qty < asked[line.rfq_line_no] else asked[line.rfq_line_no]) * net
        )
        for line, net in zip(priced, nets, strict=True)
    ]
    charges = rules.delivered_charges(data.freight, data.packing_forwarding, data.insurance, data.one_off_charge)
    taxes = [
        rules.landed_cost(value, share, sel.charged_rate(line.gst_rate, registration)).tax
        for line, value, share in zip(priced, values, rules.allocate(charges, values), strict=True)
    ]
    goods, gst = sum(values, Decimal(0)), sum(taxes, Decimal(0))
    return {
        "lines": [
            {"rfq_line_no": line.rfq_line_no, "net_price": str(net), "value": str(value)}
            for line, net, value in zip(priced, nets, values, strict=True)
        ],
        "goods": str(goods),
        "charges": str(charges),
        "gst": str(gst),
        "total": str(goods + charges + gst),
    }


# ---- entering a quote -------------------------------------------------------------------------


def check_valid_until(value: date | None, on: date) -> None:
    if value is not None and value < on:
        raise QuoteInputError(f"Valid until must be {on:%d %b %Y} or later.")


def _check_price_basis(data: QuoteInput) -> None:
    if data.price_basis not in ("firm", "linked"):
        raise ValueError("The price basis is a firm price or a price linked to a metal.")
    if data.price_basis == "firm":
        if data.price_metal or data.price_base_rate is not None:
            raise ValueError("A firm price has no metal or base rate: choose linked to a metal first.")
        return
    if not (data.price_metal or "").strip():
        raise ValueError("Name the metal the price is linked to.")
    if data.price_base_rate is not None:
        input_rules.number(data.price_base_rate, "Base rate")
        if data.price_base_rate < 0:
            raise ValueError("The base rate must be zero or more.")


def quoted_on_time(db: Session, rfq_no: str, supplier: str, due_date: date) -> bool:
    """The supplier has a quote on the RFQ received on or before the closing date: its later revisions are a
    negotiation round, not a late bid (OP-2)."""
    return (
        db.execute(
            text("select 1 from quote where rfq_no = :r and supplier_code = :s and received_on <= :d limit 1"),
            {"r": rfq_no, "s": supplier, "d": due_date},
        ).first()
        is not None
    )


def late_words(rfq_no: str, due_date: date) -> str:
    return f"{rfq_no} closed on {due_date:%d %b %Y}: a quote received after the closing date is refused (late bid)"


def enter_quote(
    db: Session,
    rfq_no: str,
    data: QuoteInput,
    actor: Actor,
    *,
    now: datetime | None = None,
    after_quote: bool = True,
) -> str:
    """Record what a supplier offered. A second quote from the same supplier is a new revision (a negotiation round).

    A first quote received after the RFQ closed (the end of its due date) is refused; a revision from a supplier that
    quoted on time is accepted (12.6, OP-2). A typed quote is received the day it is entered: no backdating (OP-3)."""
    if data.channel not in ("entered", "email"):
        raise QuoteError(f"a quote comes by email or is entered, not by {data.channel}")
    quote_no = _enter_quote(db, rfq_no, data, actor, now=now)
    db.commit()
    if after_quote:
        _after_quote(db, rfq_no)
    return quote_no


def enter_portal_quote(db: Session, rfq_no: str, data: QuoteInput, actor: Actor, *, now: datetime) -> str:
    if data.channel != "portal" or actor.kind != "supplier" or actor.id != data.supplier_code:
        raise QuoteError("A supplier portal session is required")
    if data.contact_id is None or not data.sender_address or data.received_on is None:
        raise QuoteError("The portal quote has no contact provenance")
    portal_actor = Actor("service", actor.identity.removeprefix("service:"))
    return _enter_quote(db, rfq_no, data, portal_actor, now=now)


def enter_counter_quote(db: Session, rfq_no: str, data: QuoteInput, actor: Actor, *, now: datetime) -> str:
    """Enter the validated response in the same transaction as its counter-offer."""
    return _enter_quote(db, rfq_no, data, actor, now=now, counter_offer=True)


def revision_requires_counter_offer(db: Session, rfq_no: str, supplier: str, on: date, due: date) -> bool:
    return (
        db.execute(
            text(
                "select 1 from rfq_counter_offer where rfq_no = :r and supplier_code = :s "
                "and (reply_by >= :d or :d > :due or final_round) limit 1"
            ),
            {"r": rfq_no, "s": supplier, "d": on, "due": due},
        ).first()
        is not None
    )


def _enter_quote(
    db: Session,
    rfq_no: str,
    data: QuoteInput,
    actor: Actor,
    *,
    now: datetime | None,
    counter_offer: bool = False,
) -> str:
    today = now.astimezone(IST).date() if now is not None else business_today()
    now = now or datetime.now(UTC)
    rfq = db.execute(text("select status, due_date from rfq where no = :n for update"), {"n": rfq_no}).first()
    if rfq is None:
        raise QuoteError(f"{rfq_no} does not exist")
    if rfq[0] != "sent":
        raise QuoteError(f"{rfq_no} is {rfq[0]}; quotes can only be entered while it is out with the suppliers")
    received_on = data.received_on if data.channel in ("email", "portal") and data.received_on else today
    if is_late(received_on, rfq[1]) and not quoted_on_time(db, rfq_no, data.supplier_code, rfq[1]):
        raise QuoteError(late_words(rfq_no, rfq[1]))
    if not counter_offer and revision_requires_counter_offer(db, rfq_no, data.supplier_code, today, rfq[1]):
        raise QuoteError("This supplier is in negotiation. Submit this revision as a response to the counter-offer")
    invited = db.execute(
        text("select 1 from rfq_supplier where rfq_no = :r and supplier_code = :s"),
        {"r": rfq_no, "s": data.supplier_code},
    ).first()
    if not invited:
        raise QuoteError(f"{data.supplier_code} was not asked to quote on {rfq_no}")
    if not data.lines:
        raise QuoteError("a quote needs at least one priced line")
    rfq_lines = {
        r["line_no"]: dict(r)
        for r in db.execute(
            text(
                "select l.*, i.base_uom, i.attributes from rfq_line l left join item i on i.code = l.item_code "
                "where l.rfq_no = :n"
            ),
            {"n": rfq_no},
        ).mappings()
    }
    policy = input_policy.load(db)
    slabs = input_policy.gst_rates(db, today)
    check_valid_until(data.valid_until, today)
    if data.warranty_months is not None:
        try:
            input_rules.integer(data.warranty_months, "Warranty months")
        except ValueError as exc:
            raise QuoteInputError(str(exc)) from None
    seen: set[int] = set()
    for line in data.lines:
        if line.rfq_line_no not in rfq_lines:
            raise QuoteError(f"line {line.rfq_line_no} is not on {rfq_no}")
        if line.rfq_line_no in seen:
            raise QuoteError(f"line {line.rfq_line_no} is priced twice")
        seen.add(line.rfq_line_no)
        asked = rfq_lines[line.rfq_line_no]
        field = f"Line {line.rfq_line_no}"
        unit = asked["uom"]
        attrs = asked["attributes"] if unit == asked["base_uom"] else None
        try:
            qty = policy.quantity(
                line.qty if line.qty is not None else asked["qty"], unit, f"{field} quantity", attributes=attrs
            )
            if line.moq is not None:
                policy.quantity(line.moq, unit, f"{field} minimum order", attributes=attrs, zero=True)
            input_rules.number(line.unit_price, f"{field} price")
            input_rules.number(line.discount_pct, f"{field} discount")
            input_rules.gst_rate(line.gst_rate, slabs, f"{field} GST rate")
            if line.delivery_days is not None:
                input_rules.integer(line.delivery_days, f"{field} delivery days")
            policy.line_value(qty * line.unit_price, f"{field} value")
        except ValueError as exc:
            raise QuoteInputError(str(exc)) from None
        if line.unit_price <= 0:
            raise QuoteInputError(f"{field} price must be above zero.")
        if not 0 <= line.discount_pct <= 100:
            raise QuoteInputError(f"{field} discount must be between 0% and 100%.")
        if qty > asked["qty"]:
            raise QuoteInputError(f"{field} quantity offered can be at most {format_qty(asked['qty'])}.")
    try:
        input_rules.number(data.freight, "Freight")
        input_rules.number(data.packing_forwarding, "Packing charges")
        input_rules.number(data.insurance, "Insurance")
        input_rules.number(data.one_off_charge, "One-off charge")
        if min(data.freight, data.packing_forwarding, data.insurance, data.one_off_charge) < 0:
            raise ValueError("Freight, packing, insurance and one-off charges must be zero or more.")
        _check_price_basis(data)
        if data.min_order_value is not None:
            input_rules.number(data.min_order_value, "Minimum order value")
            if data.min_order_value < 0:
                raise ValueError("Minimum order value must be zero or more.")
    except ValueError as exc:
        raise QuoteInputError(str(exc)) from None

    auth = (
        data.sender_auth or {"verdict": "none"}
        if data.channel == "email"
        else {"method": "login", "user": int(actor.id) if str(actor.id).isdigit() else actor.id}
    )
    last = (
        db.execute(
            text(
                "select revision, min_order_value, all_or_none from quote "
                "where rfq_no = :r and supplier_code = :s order by revision desc limit 1"
            ),
            {"r": rfq_no, "s": data.supplier_code},
        )
        .mappings()
        .first()
    )
    revision = (last["revision"] if last else 0) + 1
    # a revision that does not state the supplier's conditions keeps the ones it had
    min_order_value = data.min_order_value if data.min_order_value is not None or not last else last["min_order_value"]
    all_or_none = data.all_or_none if data.all_or_none is not None else bool(last and last["all_or_none"])
    quote_no = f"{rfq_no}-{data.supplier_code}-R{revision}"
    db.execute(
        text(
            "insert into quote (no, rfq_no, supplier_code, revision, received_at, valid_until, payment_terms_code, "
            "delivery_terms, packing_forwarding, freight, warranty_months, deviations, document_ref, entered_by, channel, "
            "email_id, sender_address, contact_id, sender_auth, received_on, remarks, insurance, one_off_charge, "
            "one_off_label, freight_included, price_basis, price_metal, price_base_rate, price_base_uom, "
            "min_order_value, all_or_none) values "
            "(:no, :r, :s, :rev, :at, :vu, :pt, :dt, :pf, :fr, :w, :dev, :doc, :by, :ch, :mail, :addr, :contact, "
            "cast(:auth as jsonb), :on, :remarks, :ins, :oo, :oolabel, :fi, :pb, :pm, :pr, :pu, :mov, :aon)"
        ),
        {
            "no": quote_no,
            "r": rfq_no,
            "s": data.supplier_code,
            "rev": revision,
            "at": now,
            "vu": data.valid_until,
            "pt": data.payment_terms_code,
            "dt": data.delivery_terms,
            "pf": data.packing_forwarding,
            "fr": data.freight,
            "w": data.warranty_months,
            "dev": data.deviations,
            "doc": data.document_ref,
            "by": actor.id,
            "ch": data.channel,
            "mail": data.email_id,
            "addr": data.sender_address,
            "contact": data.contact_id,
            "auth": json.dumps(auth, default=str),
            "on": received_on,
            "remarks": data.remarks,
            "ins": data.insurance,
            "oo": data.one_off_charge,
            "oolabel": (data.one_off_label or "").strip() or None,
            "fi": data.freight_included,
            "pb": data.price_basis,
            "pm": (data.price_metal or "").strip().lower() or None,
            "pr": data.price_base_rate,
            "pu": (data.price_base_uom or "").strip() or None,
            "mov": min_order_value,
            "aon": all_or_none,
        },
    )
    for line in data.lines:
        src = rfq_lines[line.rfq_line_no]
        db.execute(
            text(
                "insert into quote_line (quote_no, rfq_line_no, item_code, offered_brand, qty, moq, unit_price, discount_pct, "
                "gst_rate, delivery_days, deviation) values (:q, :l, :i, :b, :qty, :moq, :p, :d, :g, :days, :dev)"
            ),
            {
                "q": quote_no,
                "l": line.rfq_line_no,
                "i": src["item_code"],
                "b": line.offered_brand,
                "qty": line.qty if line.qty is not None else src["qty"],
                "moq": line.moq,
                "p": line.unit_price,
                "d": line.discount_pct,
                "g": line.gst_rate,
                "days": line.delivery_days,
                "dev": line.deviation,
            },
        )
    db.execute(
        text(
            "update rfq_supplier set responded_at = coalesce(responded_at, :n) where rfq_no = :r and supplier_code = :s"
        ),
        {"n": now, "r": rfq_no, "s": data.supplier_code},
    )
    audit.record(
        db,
        actor,
        "quote.enter",
        "quote",
        quote_no,
        after={
            "rfq": rfq_no, "supplier": data.supplier_code, "revision": revision, "lines": len(data.lines),
            "channel": data.channel, "verdict": auth.get("verdict", "login"), "received_on": received_on,
        },
    )  # fmt: skip
    return quote_no


def after_portal_quote(db: Session, rfq_no: str) -> None:
    _after_quote(db, rfq_no)


def _after_quote(db: Session, rfq_no: str) -> None:
    """A quote changes the comparison: the ranking and the briefs are written again (sourcing/notes.py), and a
    negotiation plan waiting for the Manager on the old walk-away is closed."""
    from p2p.sourcing import negotiation_ask, notes  # noqa: PLC0415 - sourcing builds on orders

    if negotiation_ask.close_stale(db, rfq_no, business_today()):
        db.commit()
    notes.on_quote(db, rfq_no)


# ---- comparing ---------------------------------------------------------------------------------


@dataclass
class Offer:
    supplier_code: str
    supplier_name: str
    quote_no: str
    revision: int
    unit_price: Decimal
    discount_pct: Decimal
    net_price: Decimal
    value: Decimal  # quantity times the net price, before tax
    gst_rate: Decimal
    delivery_days: int | None
    flags: list[str] = field(default_factory=list)  # the must-haves it fails: it is dropped and cannot be recommended
    charges: Decimal = Decimal(0)  # this line's share of the quote's freight and packing
    tax: Decimal = Decimal(0)  # the GST the supplier will charge (shown even when it is claimed back)
    landed: Decimal = Decimal(0)  # value + charges + tax: what the line costs to get to our door
    cost: Decimal = Decimal(0)  # what is compared: value + charges, plus the tax only when no input credit is claimed
    last_price: Decimal | None = None  # what we last paid per unit for this item
    questions: list[str] = field(default_factory=list)  # reasons to ask the supplier before trusting the price
    score: Decimal | None = None  # 0 to 100, only in the weighted comparison
    score_parts: dict[str, Decimal] | None = None  # price, delivery, quality and payment terms, each 0 to 1
    qty_offered: Decimal | None = None  # less than the line's quantity when the supplier offers only part
    payment_days: int = 0
    vendor_score: Decimal | None = None  # looked up only when needed (a weighted comparison or a tie)
    rank: int | None = None  # 1 for the best qualifying offer for the whole quantity
    supplier_status: str = "active"
    counts: bool = True  # toward the minimum: a prospect only once its identity is checked and no flag is open
    why_not: str | None = None  # why it does not count (shown as a badge; it may be ranked but not selected)
    delivery_date: date | None = None
    late_by: int = 0
    checks: list[sel.MustHaveCheck] = field(default_factory=list)  # every must-have, passed or failed

    @property
    def compliant(self) -> bool:
        return not self.flags

    @property
    def partial(self) -> bool:
        return self.qty_offered is not None


@dataclass
class LineComparison:
    rfq_line_no: int
    request_line_no: int
    item_code: str | None
    name: str
    qty: Decimal
    uom: str | None
    need_by: date | None
    offers: list[Offer]
    recommended: str | None  # supplier code; None when a split is recommended or nothing qualifies
    why: str  # in words
    awarded: str | None = None  # the selected supplier(s), comma separated
    cheapest: str | None = None  # the qualifying offer with the lowest total cost for the whole quantity
    qualifying: int = 0  # offers that pass every must-have
    split: sel.SplitPlan | None = None  # the cheapest way to share the line between suppliers, when there is one
    awarded_parts: list[tuple[str, Decimal]] = field(default_factory=list)
    award_reason: str | None = None  # the written reason kept with the award when it was not the recommendation
    award_reason_code: str | None = None  # its pick-list code (sel.AWARD_REASONS)
    award_overridden: bool = False
    supplier_allocation: dict[str, Any] | None = None
    explanation: selection_explain.Explanation | None = None
    capped: bool = False  # the supplier limit changed this line's recommendation: a buyer decides
    walk_away: Decimal | None = (
        None  # the most we will pay a unit (the Negotiation tab's figure); None when it has none
    )

    @property
    def split_recommended(self) -> bool:
        return self.split is not None and self.split.worthwhile

    @property
    def split_saves(self) -> bool:
        """Sharing the line would save something (or no one supplier covers it): before the rule's percent such a line
        had no recommendation, so the system never selected it by itself. It still does not."""
        return self.split is not None and (self.split.single is None or self.split.saving > 0)

    @property
    def needs_question(self) -> bool:
        """The recommended offer has a price that needs asking about: a person must decide, never the gate."""
        chosen = {p.supplier_code for p in self.split.parts} if self.split_recommended and self.split else set()
        chosen |= {self.recommended} if self.recommended else set()
        return any(o.questions for o in self.offers if o.supplier_code in chosen)


@dataclass
class Comparison:
    rfq_no: str
    min_quotes: int
    quotes_received: int
    invited: int
    waiting_for: list[str]  # invited suppliers that have not replied and have not declined
    lines: list[LineComparison]
    suppliers: list[dict[str, Any]]
    rule: str = ""  # the selection rule version the comparison used
    basis: str = ""  # what is compared, in words
    min_quotes_rule: str | None = None  # the rule the RFQ's minimum came from, kept from when it was made (R12)
    counting: int = 0  # quotes that count toward the minimum (independent, eligible, valid)
    asked: dict[str, list[int]] = field(default_factory=dict)  # suppliers asked for some lines only, and which
    cost_of_money_pct: Decimal = Decimal(12)  # a year: what a day of payment credit is worth (the setting)
    shortest_credit_days: int | None = None  # the shortest credit any quote states: terms worth is measured from it
    neutral_mark: Decimal = NEUTRAL  # the mark a supplier with no record is assumed to have
    method: str = "total_cost"
    weights: dict[str, Decimal] = field(default_factory=dict)  # the rule's weights (weighted method)
    rule_version: int = 0
    rule_from: date | None = None
    recommended_supplier: str | None = None  # the supplier recommended on every item, when there is one
    why_recommended: list[str] = field(default_factory=list)  # short facts that decided it, in words
    supplier_limit_note: str | None = (
        None  # the recommendations need more suppliers than the rule allows: a buyer chooses
    )
    award_plan: dict[str, Any] | None = (
        None  # the plan for the whole RFQ (single, mix, recommended), when it was asked for
    )
    walk_aways: dict[int, Decimal] = field(default_factory=dict)  # line to the walk-away the comparison was given
    plan_terms: dict[str, sel.SupplierTerms] = field(default_factory=dict)  # each quote's conditions and its charges


class ScreenExplanation(selection_explain.Explanation):
    trial: dict[str, Any]
    buying_rule: str | None


def _min_quotes(db: Session, category: str | None) -> int:
    if category:
        value = db.execute(text("select min_quotes from item_category where code = :c"), {"c": category}).scalar()
        if value:
            return int(value)
    default = db.execute(text("select value from org_setting where key = 'min_quotes_default'")).scalar()
    return int(default) if default else 2


@remembered
def _org_setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value not in (None, "") else default


def _quote_charges(q: dict[str, Any]) -> Decimal:
    """Everything a quote adds to its goods to get them delivered: freight, packing, insurance, one-off charges."""
    return rules.delivered_charges(q["freight"], q["packing_forwarding"], q["insurance"], q["one_off_charge"])


def last_paid(db: Session, item_codes: list[str]) -> dict[str, tuple[Decimal, str]]:
    """What we last paid per unit, net of discount, for each item that has been ordered before, and on which order (the
    latest order that is not a draft and not cancelled)."""
    if not item_codes:
        return {}
    rows = db.execute(
        text(
            "select distinct on (pl.item_code) pl.item_code, pl.unit_price, p.no from po_line pl join po p on p.no = pl.po_no "
            "where pl.item_code = any(:c) and p.status not in ('draft', 'cancelled') and pl.status <> 'cancelled' "
            "order by pl.item_code, p.created_at desc, p.no desc"
        ),
        {"c": item_codes},
    )
    return {r[0]: (r[1], r[2]) for r in rows}


def last_prices(db: Session, item_codes: list[str]) -> dict[str, Decimal]:
    """What we last paid per unit, net of discount, for each item that has been ordered before."""
    return {item: price for item, (price, _) in last_paid(db, item_codes).items()}


def _input_credit(db: Session, rule: sel.SelectionRule, location: str | None) -> bool:
    """GST is claimed back when the rule says the company claims it and the delivery place is registered for GST."""
    if not rule.input_credit:
        return False
    gstin = (
        db.execute(text("select gstin from location where code = :c"), {"c": location}).scalar()
        or db.execute(text("select gstin from gst_registration where is_default limit 1")).scalar()
    )
    return bool(gstin)


class _VendorScores:
    """Vendor scores from our own records, read once and only when a comparison needs them."""

    def __init__(self, db: Session, as_of: date) -> None:
        self.db, self.as_of = db, as_of
        self._scores: dict[str, scoring.SupplierScore] | None = None

    def get(self, code: str) -> scoring.SupplierScore | None:
        if self._scores is None:
            self._scores = scoring.score_all(self.db, self.as_of)
        return self._scores.get(code)


def _history_numbers(vendor: scoring.SupplierScore | None) -> dict[str, str | None]:
    """On-time delivery and rejection in percent from our own receipts (None until there is a record)."""
    numbers = vendor.numbers() if vendor else {}
    accepted = numbers.get("accepted_pct")
    return {
        "deliveries": str(numbers.get("receipts_judged", 0)),
        "on_time_pct": numbers.get("on_time_pct"),
        "rejection_pct": str(Decimal(100) - Decimal(accepted)) if accepted is not None else None,
    }


def _score_parts(
    offer: Offer, vendor: scoring.SupplierScore | None, best_cost: Decimal, longest_terms: int
) -> dict[str, Decimal]:
    return {
        "price": sel.price_score(best_cost, offer.cost),
        "delivery": vendor.delivery if vendor else NEUTRAL,
        "quality": vendor.quality if vendor else NEUTRAL,
        "payment_terms": sel.terms_score(offer.payment_days, longest_terms),
    }


def _rank_line(good: list[Offer], rule: sel.SelectionRule, vendors: _VendorScores) -> tuple[list[Offer], str | None]:
    """Order the qualifying offers for the whole quantity, best first, and say how a tie was broken."""
    costs = [o.cost for o in good]
    tie = len(costs) != len(set(costs))
    if rule.method == "weighted" or tie:
        for o in good:
            found = vendors.get(o.supplier_code)
            o.vendor_score = found.total if found else Decimal(0)
    if rule.method == "weighted" and good:
        best = min(costs)
        longest_terms = max(o.payment_days for o in good)  # like the price, scaled among the qualifying offers only
        for o in good:
            parts = _score_parts(o, vendors.get(o.supplier_code), best, longest_terms)
            o.score_parts = parts
            o.score = sel.weighted_score(
                rule.weights, parts["price"], parts["delivery"], parts["quality"], parts["payment_terms"]
            )
    candidates = {
        o.supplier_code: sel.Candidate(o.supplier_code, o.cost, o.delivery_days, o.vendor_score or Decimal(0), o.score)
        for o in good
    }
    ranked = sel.rank(list(candidates.values()), rule)
    order = {c.supplier_code: i for i, c in enumerate(ranked)}
    good.sort(key=lambda o: order[o.supplier_code])
    for i, o in enumerate(good, start=1):
        o.rank = i
    return good, sel.tie_reason(ranked, rule)


def _charges_counted(o: Offer, gst_reg_type: str | None, credit: bool) -> Decimal:
    """The offer's share of the quote's charges, with the GST on it at the line's own rate only without input credit."""
    rate = Decimal(0) if credit else sel.charged_rate(o.gst_rate, gst_reg_type)
    return o.charges + quote_tax(Decimal(0), o.charges, rate)


def _split_offer(o: Offer, moq: Decimal | None, gst_reg_type: str | None, credit: bool) -> sel.SplitOffer:
    """An offer as the split arithmetic sees it: GST counted on the goods and the charges only without input credit."""
    rate = Decimal(0) if credit else sel.charged_rate(o.gst_rate, gst_reg_type)
    return sel.SplitOffer(
        o.supplier_code, o.net_price, rate, o.qty_offered, moq, _charges_counted(o, gst_reg_type, credit)
    )


def _why(best: Offer, n: int, rule: sel.SelectionRule, basis: str, tie: str | None) -> str:
    """Why this offer is recommended, in words, from the numbers that decided it (a template, no model)."""
    if rule.method == "weighted":
        pct = {k: int((v * 100).to_integral_value()) for k, v in (best.score_parts or {}).items()}
        why = (
            f"Best score ({best.score} of 100) among {count(n, 'qualifying offer')}: price {pct.get('price')}, "
            f"delivery {pct.get('delivery')}, quality {pct.get('quality')}, payment terms {pct.get('payment_terms')}; "
            f"weights {rule.weights.label()}"
        )
    else:
        why = f"Lowest total cost among {count(n, 'qualifying offer')}: {format_inr(best.cost)} ({basis})"
    return f"{why}; {tie}" if tie else why


def _explain_line(
    line: LineComparison,
    rule: sel.SelectionRule,
    credit: bool,
    vendors: _VendorScores,
    doc_flags: dict[str, tuple[str, ...]],
    payment: dict[str, str],
    last_paid: Decimal | None,
    market: Decimal | None,
) -> selection_explain.Explanation:
    facts = []
    for offer in line.offers:
        vendor = vendors.get(offer.supplier_code)
        history = vendor.numbers() if vendor else {}
        dropped = [*offer.flags]
        if not offer.counts and offer.why_not:
            dropped.append(offer.why_not)
        facts.append(
            selection_explain.QuoteFacts(
                candidate=sel.Candidate(
                    offer.supplier_code, offer.cost, offer.delivery_days, vendor.total if vendor else Decimal(0), offer.score
                ),
                name=offer.supplier_name, quote=offer.quote_no, gst=offer.tax, landed=offer.landed,
                net_price=offer.net_price, payment=payment[offer.quote_no], payment_days=offer.payment_days,
                status=offer.supplier_status, rank=offer.rank, parts=offer.score_parts,
                on_time=history.get("on_time_pct"), accepted=history.get("accepted_pct"),
                partial=offer.partial, dropped=tuple(dropped), document_flags=doc_flags[offer.supplier_code],
                price_questions=tuple(offer.questions),
            )
        )  # fmt: skip
    chosen = [line.recommended] if line.recommended else []
    if line.split is not None and line.split_recommended:
        chosen = [part.supplier_code for part in line.split.parts]
    if line.supplier_allocation and line.supplier_allocation["status"] == "ready":
        chosen = [part["supplier_code"] for part in line.supplier_allocation["parts"]]
    return selection_explain.explain(
        facts, rule, as_of=vendors.as_of, need_by=line.need_by, input_credit=credit,
        recommended=chosen, decision=line.why, last_paid=last_paid, market=market,
    )  # fmt: skip


def _explain_comparison(
    db: Session,
    rfq: dict[str, Any],
    quote_rows: list[dict[str, Any]],
    lines: list[LineComparison],
    vendors: _VendorScores,
    rule: sel.SelectionRule,
    credit: bool,
    *,
    screen: bool = False,
    route_bands: dict[int, str] | None = None,
) -> None:
    if not quote_rows and not route_bands:
        return
    location, on = rfq["delivery_location"], vendors.as_of
    try:
        price_rule = price_review.rule_for(db, rfq["category_code"], on)
    except price_review.ReviewError:
        price_rule = None
    doc_flags = {}
    payment = {}
    quote_details = {}
    certificates: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if screen and quote_rows:
        for supplier, kind, verified, expiry in db.execute(
            text(
                "select supplier_code, doc_type, verified, expires_on from supplier_document "
                "where supplier_code = any(:suppliers) and doc_type in ('gst_cert', 'udyam', 'iso', 'licence', 'insurance') "
                "order by doc_type, expires_on nulls first"
            ),
            {"suppliers": [quote["supplier_code"] for quote in quote_rows]},
        ):
            expired = expiry is not None and expiry < on
            status = "expired" if expired else "verified" if verified else "awaiting verification"
            end = f" · {expiry:%d %b %Y}" if expiry else ""
            certificates[supplier].append(
                {"pass": bool(verified) and not expired, "text": f"{DOCUMENT_LABELS[kind]} · {status}{end}"}
            )
    for quote in quote_rows:
        supplier = quote["supplier_code"]
        docs = documents.check_supplier(db, supplier, on)
        doc_flags[supplier] = tuple([*docs.blocking, *docs.warnings])
        term = quote["payment_name"] or quote["payment_code"]
        days = int(quote["payment_days"])
        payment[quote["no"]] = (
            f"{term} · {count(days, 'day')} credit" if days else str(term or "Payment terms unavailable")
        )
        if screen:
            quote_details[quote["no"]] = {
                "payment_terms_code": quote["payment_terms_code"],
                "payment_name": payment[quote["no"]] if quote["payment_terms_code"] else None,
                "advance_pct": str(quote["advance_pct"] or 0),
                "credit_days": days if quote["payment_terms_code"] and quote["payment_name"] else None,
                "delivery_terms": quote["delivery_terms"],
                "warranty_months": quote["warranty_months"],
                "document_checks": [
                    *certificates[supplier],
                    *({"pass": False, "text": problem} for problem in doc_flags[supplier]),
                ]
                or [{"pass": True, "text": "Required supplier documents are in order"}],
            }
    reference: dict[tuple[str, str | None], tuple[Decimal | None, Decimal | None]] = {}
    for line in lines:
        item = line.item_code
        last, market = None, None
        if item and line.offers:
            key = (item, line.uom)
            if key not in reference:
                paid = price_history.last_paid_at(db, item, location, line.uom, on)
                if line.uom and price_rule:
                    markets = price_review.counting_markets(
                        db, item, line.uom, Scope.of([location]), on, price_rule.evidence_max_age_days
                    )
                    market = min((price for price, _ in markets.prices), default=None)
                reference[key] = (paid.price if paid else None, market)
            last, market = reference[key]
        explanation = _explain_line(line, rule, credit, vendors, doc_flags, payment, last, market)
        line.explanation = (
            ScreenExplanation(
                **explanation,
                trial=_trial_inputs(line, rule, vendors, quote_details),
                buying_rule=(route_bands or {}).get(line.rfq_line_no),
            )
            if screen
            else explanation
        )


def _trial_inputs(
    line: LineComparison, rule: sel.SelectionRule, vendors: _VendorScores, quotes: dict[str, Any]
) -> dict[str, Any]:
    """Give the browser the same score inputs used by the rule, without writing a comparison or changing a winner."""
    whole = [o for o in line.offers if o.compliant and not o.partial]
    best = min((o.cost for o in whole), default=Decimal(0))
    longest = max((o.payment_days for o in whole), default=0)
    result: dict[str, Any] = {}
    for offer in line.offers:
        vendor = vendors.get(offer.supplier_code)
        parts = _score_parts(offer, vendor, best, longest) if offer.compliant and not offer.partial else {}
        result[offer.quote_no] = {
            **quotes[offer.quote_no],
            "score_parts": {name: format(value, "f") for name, value in parts.items()},
            "vendor_score": str(vendor.total) if vendor else None,
            "delivery_date": offer.delivery_date.isoformat() if offer.delivery_date else None,
            "late_by": offer.late_by,
        }
    return {
        "weights": {
            name: format(getattr(rule.weights, name), "f") for name in ("price", "delivery", "quality", "payment_terms")
        },
        "tie_break": rule.tie_break,
        "offers": result,
    }


def _route_bands(db: Session, rfq: dict[str, Any], lines: list[dict[str, Any]]) -> dict[int, str]:
    """Use the saved decision date and version to explain the bands that applied when this RFQ was made."""
    from p2p.sourcing import route  # noqa: PLC0415 - sourcing builds on orders

    by_date: dict[date, buying_route.RouteRule | None] = {}
    result = {}
    for line in lines:
        on = line["route_decided_on"]
        if not on or not line["route_rule"] or line["route"] != "rfq":
            continue
        if on not in by_date:
            try:
                by_date[on] = route.rule_for(db, rfq["category_code"], on)
            except route.RouteError:
                by_date[on] = None
        rule = by_date[on]
        if rule is None or rule.version != line["route_rule"]:
            continue
        result[line["line_no"]] = (
            f"Company rule ({rule.version}, set by the admin). "
            f"Ask for 1 quote below {format_inr(rule.two_quotes_from)}, "
            f"2 from {format_inr(rule.two_quotes_from)} and 3 above {format_inr(rule.three_quotes_above)}. "
            f"The rule counts the value of the same item over {count(rule.window_days, 'day')}."
        )
    return result


FACTORS = ("price", "delivery", "quality", "payment_terms")


def _cost_of_money(db: Session) -> Decimal:
    return Decimal(_org_setting(db, "cost_of_money_pct", "12"))


def _why_recommended(suppliers: list[dict[str, Any]], recommended: str | None) -> list[str]:
    """The short facts behind the recommendation, from the other qualifying suppliers' quotes (no model)."""

    def facts(s: dict[str, Any]) -> selection_explain.SupplierFacts:
        history = s["history"]
        on_time = history["on_time_pct"]
        return selection_explain.SupplierFacts(
            name=s["supplier_name"], total=s["total_compared"], credit_days=s["quoted_payment_days"],
            on_time_pct=Decimal(on_time) if on_time is not None else None, deliveries=s["history_receipts"],
            delivery_date=s["delivery_date"], must_met=s["must_met"], must_total=s["must_total"],
        )  # fmt: skip

    winner = next((s for s in suppliers if s["supplier_code"] == recommended), None)
    if winner is None:
        return []
    others = [facts(s) for s in suppliers if s is not winner and s["must_met"] == s["must_total"]]
    return selection_explain.why_bullets(facts(winner), others)


def _must_haves(offers: list[Offer]) -> tuple[int, int]:
    """(met, total) over a supplier's items: a must-have is met only when it is met on every item."""
    names: dict[str, bool] = {}
    for offer in offers:
        for check in offer.checks:
            names[check.name] = names.get(check.name, True) and check.passed
    return sum(names.values()), len(names)


def _supplier_score(offers: list[Offer], rule: sel.SelectionRule) -> dict[str, Any] | None:
    """A supplier's marks and points on the weighted rule over all its items (each item counts by its value), the points
    adding up to the score. None when the rule does not weigh or the supplier is not ranked."""
    scored = [o for o in offers if o.score_parts is not None]
    if rule.method != "weighted" or not scored:
        return None
    weight = sum((o.value for o in scored), Decimal(0))
    marks = {
        f: (
            sum(((o.score_parts or {})[f] * o.value for o in scored), Decimal(0)) / weight
            if weight > 0
            else sum(((o.score_parts or {})[f] for o in scored), Decimal(0)) / len(scored)
        )
        for f in FACTORS
    }
    score = sel.weighted_score(rule.weights, *(marks[f] for f in FACTORS))
    weights = [getattr(rule.weights, f) for f in FACTORS]
    points = rules.factor_points(weights, [marks[f] for f in FACTORS], score)
    return {
        "score": str(score),
        "marks": {f: str(marks[f].quantize(Decimal("0.01"), ROUND_HALF_UP)) for f in FACTORS},
        "points": {f: str(p) for f, p in zip(FACTORS, points, strict=True)},
    }


def _whole_recommendation(lines: list[LineComparison]) -> str | None:
    """The supplier recommended on every item, or None (items differ, a split, or nothing qualifies)."""
    codes = {line.recommended for line in lines}
    return next(iter(codes)) if len(codes) == 1 and None not in codes else None


def _later_but_cheaper(offers: list[Offer], reference: Decimal | None) -> list[str]:
    """Quotes dropped only because the goods come after the need-by date, though they cost less than the recommendation."""
    if reference is None:
        return []
    return [
        f"{o.supplier_name} is cheaper but delivers {count(o.late_by, 'day')} after the need-by date"
        for o in offers
        if o.late_by
        and not o.partial
        and o.counts
        and o.cost < reference
        and all(f.startswith("delivers") for f in o.flags)
    ]


def _chosen_codes(line: LineComparison) -> set[str]:
    if line.split is not None and line.split_recommended:
        return {p.supplier_code for p in line.split.parts}
    return {line.recommended} if line.recommended else set()


def _cap_suppliers(
    lines: list[LineComparison], inputs: dict[int, tuple[Decimal, list[sel.SplitOffer]]], rule: sel.SelectionRule
) -> str | None:
    """An award never uses more suppliers than the rule allows, counting those already awarded on earlier lines. When
    the recommendations of the open lines would, the cheapest set that fits replaces them, each line keeping its own
    recommendation when its suppliers are in the set (weighted: the rule's order), and its earlier reasons. When no set
    fits, the recommendations stay and the returned note says so: a buyer chooses."""
    open_lines = [x for x in lines if not x.awarded and not x.supplier_allocation and _chosen_codes(x)]
    already = {s for x in lines if x.awarded for s, _ in x.awarded_parts}
    if len({code for x in open_lines for code in _chosen_codes(x)} | already) <= rule.max_suppliers:
        return None
    cap = {}
    for x in open_lines:
        qty, offers = inputs[x.rfq_line_no]
        own = x.split.parts if x.split is not None and x.split_recommended else None
        if own is None:
            own = tuple(o.as_part(qty) for o in offers if o.supplier_code == x.recommended)
        ranked = tuple(o.supplier_code for o in x.offers if o.rank is not None and o.counts)
        cap[x.rfq_line_no] = sel.CapLine(qty, offers, tuple(own), ranked if rule.method == "weighted" else ())
    plan = sel.cover_within(cap, rule.max_suppliers, already=already, min_saving_pct=rule.split_min_saving_pct)
    if plan is None:
        return (
            f"More than {count(rule.max_suppliers, 'supplier')} would be needed to cover every line"
            + (" counting those already awarded" if already else "")
            + ": the buyer chooses"
        )
    for x in open_lines:
        names = {o.supplier_code: o.supplier_name for o in x.offers}
        parts = plan[x.rfq_line_no]
        x.capped = True
        if len(parts) == 1:
            x.recommended, x.split = parts[0].supplier_code, None
            note = f"At most {count(rule.max_suppliers, 'supplier')} are allowed for the award: all to {names.get(x.recommended, x.recommended)}"
        else:
            x.recommended = None
            x.split = sel.SplitPlan(tuple(parts), None, Decimal(0), True, rule.split_min_saving_pct, rule.max_suppliers)
            note = x.split.reason(names, x.uom)
        x.why = f"{x.why}; {note}"
    return None


def comparison(
    db: Session,
    rfq_no: str,
    as_of: date,
    *,
    cutoff: datetime | None = None,
    explain: bool = False,
    screen: bool = False,
    walk_aways: Mapping[int, Decimal] | None = None,
) -> Comparison:
    """The comparison of an RFQ's quotes, line by line. With `walk_aways` (line to the most we will pay a unit, empty when
    there are none; see `planned_comparison`) the open lines are recommended as one plan for the whole RFQ."""
    found = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if found is None:
        raise QuoteError(f"{rfq_no} does not exist")
    rfq = dict(found)
    if rfq["delivery_location"] is None:  # an RFQ made before the location was kept: its request's place decides
        rfq["delivery_location"] = db.execute(
            text("select ship_to_location from request where no = :n"), {"n": rfq["request_no"]}
        ).scalar()
    rule = selection_rule.rule_for(db, as_of)
    credit = _input_credit(db, rule, rfq["delivery_location"])
    basis = (
        "price and freight; GST is claimed back, so it is shown but not counted" if credit else "price, freight and GST"
    )
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select l.*, coalesce(l.need_by, rl.need_by, r.need_by) as selection_need_by, "
                "d.decided_on as route_decided_on, d.route, d.route_rule, "
                "i.base_uom, i.gst_rate_before, i.gst_rate_after, i.gst_rate_change_date from rfq_line l "
                "left join request r on r.no = l.request_no "
                "left join request_line rl on rl.request_no = l.request_no and rl.line_no = l.request_line_no "
                "left join sourcing_decision d on d.request_no = l.request_no and d.line_no = l.request_line_no "
                "and d.rfq_no = l.rfq_no "
                "left join item i on i.code = l.item_code where l.rfq_no = :n order by l.line_no"
            ),
            {"n": rfq_no},
        ).mappings()
    ]
    quotes = [
        dict(r)
        for r in db.execute(
            text(
                "select q.*, coalesce(s.trade_name, s.legal_name) as supplier_name, s.status as supplier_status, "  # noqa: S608
                "s.gst_reg_type, s.gstin, s.msme_category, coalesce(q.payment_terms_code, s.payment_terms_code) as payment_code, "
                "t.name as payment_name, t.advance_pct, t.days as quoted_payment_days, coalesce(t.days, 0) as payment_days, "
                "(cast(:cat as text) is null or exists (select 1 from supplier_category c where c.supplier_code = s.code "
                f"and c.category_code = :cat and (c.approved_from is null or c.approved_from <= :d) and {regions.approved_in_scope('c')})) as approved "
                "from quote q join supplier s on s.code = q.supplier_code "
                "left join payment_terms t on t.code = coalesce(q.payment_terms_code, s.payment_terms_code) "
                "where q.rfq_no = :n and q.revision = "
                "(select max(revision) from quote x where x.rfq_no = q.rfq_no and x.supplier_code = q.supplier_code "
                "and (cast(:cutoff as timestamptz) is null or x.received_at < :cutoff)) "
                "order by q.supplier_code"
            ),
            {"n": rfq_no, "cat": rfq["category_code"], "d": as_of, "loc": rfq["delivery_location"], "cutoff": cutoff},
        ).mappings()
    ]
    where = regions.names(db).get(rfq["delivery_location"]) if rfq["delivery_location"] else None
    qlines: dict[tuple[str, int], dict[str, Any]] = {
        (r["quote_no"], r["rfq_line_no"]): dict(r)
        for r in db.execute(
            text("select ql.* from quote_line ql join quote q on q.no = ql.quote_no where q.rfq_no = :n"), {"n": rfq_no}
        ).mappings()
    }
    awards: dict[int, list[tuple[str, Decimal]]] = defaultdict(list)
    award_notes: dict[int, tuple[str | None, bool, str | None]] = {}
    for line_no, supplier, qty, why, overridden, code in db.execute(
        text(
            f"select rfq_line_no, supplier_code, qty, reason, overridden, reason_code from award "  # noqa: S608
            f"where rfq_no = :n and lapsed_at is null and {LIVE} order by qty desc, supplier_code"
        ),
        {"n": rfq_no},
    ):
        awards[line_no].append((supplier, qty))
        award_notes[line_no] = (why, bool(overridden), code)
    threshold = Decimal(_org_setting(db, "low_price_flag_pct", "40"))
    last = last_prices(db, sorted({line["item_code"] for line in lines if line["item_code"]}))
    vendors = _VendorScores(db, as_of)
    standing = {q["supplier_code"]: prospects.counts_as_checked(db, q["supplier_code"]) for q in quotes}
    linked = _flag_links(db, list(standing))
    scope = {str(q["supplier_code"]): line_scope.asked(db, rfq_no, str(q["supplier_code"])) for q in quotes}
    per_line: dict[int, list[Offer]] = {}
    of_quote: dict[str, list[Offer]] = defaultdict(list)  # a quote's offers, in line order
    line_of: dict[int, dict[str, Any]] = {}  # an offer (by id) to its RFQ line
    for line in lines:
        expected = current_gst_rate(
            line["gst_rate_before"], line["gst_rate_after"], line["gst_rate_change_date"], as_of
        )
        offers: list[Offer] = []
        for q in quotes:
            ql = qlines.get((q["no"], line["line_no"]))
            if ql is None:
                continue
            net = net_unit_price(ql["unit_price"], ql["discount_pct"])
            offered = ql["qty"] if ql["qty"] is not None and ql["qty"] < line["qty"] else None
            quote_date, need_by = q["received_on"], line["selection_need_by"]
            promised = sel.delivery_date(quote_date, ql["delivery_days"])
            days = (promised - as_of).days if promised else None
            offer = Offer(
                supplier_code=q["supplier_code"],
                supplier_name=q["supplier_name"],
                quote_no=q["no"],
                revision=q["revision"],
                unit_price=ql["unit_price"],
                discount_pct=ql["discount_pct"],
                net_price=net,
                value=round_money(line["qty"] * net),
                gst_rate=ql["gst_rate"],
                delivery_days=days,
                last_price=last.get(line["item_code"]),
                qty_offered=offered,
                payment_days=int(q["payment_days"]),
                supplier_status=str(q["supplier_status"]),
                counts=standing[q["supplier_code"]][0],
                why_not=standing[q["supplier_code"]][1],
                delivery_date=promised,
                late_by=sel.days_late(quote_date, ql["delivery_days"], need_by),
            )
            facts = sel.OfferFacts(
                as_of=as_of,
                qty=line["qty"],
                need_by=need_by,
                valid_until=q["valid_until"],
                delivery_days=days,
                moq=ql["moq"],
                gst_rate=ql["gst_rate"],
                expected_gst_rate=expected,
                supplier_status=q["supplier_status"],
                approved=bool(q["approved"]),
                gst_reg_type=q["gst_reg_type"],
                gstin=q["gstin"],
                location_name=where,
            )
            offer.checks = sel.must_have_checks(facts)
            offer.flags = [c.detail for c in offer.checks if not c.passed and c.drops]
            if ql["delivery_days"] is not None and promised is None:
                offer.flags.append("the quoted delivery date is outside the supported calendar")
                offer.checks.append(
                    sel.MustHaveCheck(
                        "Delivery date supported", False, "the quoted delivery date is outside the supported calendar"
                    )
                )
            allowed = scope[q["supplier_code"]]
            if allowed is not None and line["line_no"] not in allowed:
                # a price for a line the supplier was not asked for is kept as information and never ranked (as SAP
                # and Coupa keep an unsolicited bid line): the buyer can ask for it on a new round
                reason = "not asked to quote this line; the price is shown for information"
                offer.flags.append(reason)
                offer.checks.append(sel.MustHaveCheck("Asked for this line", False, reason))
            if offer.flags and offer.why_not is None:  # dropped for a must-have: say which, beside the "dropped" rank
                offer.why_not = "; ".join(offer.flags)
            offers.append(offer)
            of_quote[q["no"]].append(offer)
            line_of[id(offer)] = line
        per_line[line["line_no"]] = offers
    # the freight and packing of a quote are one amount for the whole quote: share them over the lines it prices
    registration = {q["no"]: q["gst_reg_type"] for q in quotes}
    for q in quotes:
        mine = of_quote.get(q["no"], [])
        shares = rules.allocate(_quote_charges(q), [o.value for o in mine])
        for o, share in zip(mine, shares, strict=True):
            landed = rules.landed_cost(o.value, share, sel.charged_rate(o.gst_rate, registration[q["no"]]))
            o.charges, o.tax, o.landed = landed.charges, landed.tax, landed.total
            o.cost = sel.total_cost(o.value, o.charges, o.tax, credit)
    result_lines: list[LineComparison] = []
    split_inputs: dict[int, tuple[Decimal, list[sel.SplitOffer]]] = {}  # what the supplier limit works from
    for line in lines:
        offers = per_line[line["line_no"]]
        for o in offers:
            others = [x.net_price for x in offers if x is not o]
            o.questions = rules.price_questions(o.net_price, o.last_price, others, threshold)
        qualifying = [o for o in offers if o.compliant]
        counting = [o for o in qualifying if o.counts]
        whole = [o for o in qualifying if not o.partial]
        ranked, tie = _rank_line(whole, rule, vendors)
        selectable = [o for o in ranked if o.counts]
        in_ranking = {id(o) for o in ranked}
        rest = sorted(  # offers for part of the quantity, then those dropped
            (o for o in offers if id(o) not in in_ranking), key=lambda o: (not o.compliant, o.cost, o.supplier_code)
        )
        offers[:] = [*ranked, *rest]
        split_offers = [
            _split_offer(o, qlines[(o.quote_no, line["line_no"])]["moq"], registration[o.quote_no], credit)
            for o in counting
        ]
        split_inputs[line["line_no"]] = (line["qty"], split_offers)
        plan = sel.plan_split(
            line["qty"], split_offers, min_saving_pct=rule.split_min_saving_pct, max_suppliers=rule.max_suppliers
        )
        names = {o.supplier_code: o.supplier_name for o in offers}
        by_cost = sel.rank(  # the cheapest qualifying offer, equal totals settled by the rule's tie-break
            [sel.Candidate(o.supplier_code, o.cost, o.delivery_days, o.vendor_score or Decimal(0)) for o in selectable],
            replace(rule, method="total_cost"),
        )
        cheapest = by_cost[0].supplier_code if by_cost else None
        recommended: str | None = None
        if plan is not None and plan.worthwhile:
            why = plan.reason(names, line["uom"])
        elif selectable:
            recommended = selectable[0].supplier_code
            why = _why(selectable[0], len(qualifying), rule, basis, tie)
            if selectable[0].questions:
                why += f"; ask the supplier first: price is {selectable[0].questions[0]}"
            if plan is not None:
                why += "; " + plan.reason(names, line["uom"], selectable[0].supplier_code)
        elif ranked:
            why = "Only offers that do not count yet qualify: " + "; ".join(
                f"{o.supplier_code} {o.why_not}" for o in ranked
            )
        elif offers:
            why = "No offer qualifies; a buyer has to decide"
        else:
            why = "No quotes yet"
        reference = selectable[0].cost if recommended else plan.total if plan is not None and plan.worthwhile else None
        why += "".join(f"; {note}" for note in _later_but_cheaper(offers, reference))
        supplier_allocation = None
        if line["item_code"] and mrp_shares.is_mrp_buy(db, line["request_no"], line["request_line_no"]):
            eligible = {
                o.supplier_code: o
                for o in counting
                if o.supplier_status == "active" and documents.check_supplier(db, o.supplier_code, as_of).ok
            }

            def takes_share(
                code: str, qty: Decimal, facts: dict[str, Any] = line, offers: dict[str, Offer] = eligible
            ) -> bool:
                offer = offers.get(code)
                if not offer or facts["uom"] != facts["base_uom"]:
                    return False
                moq = qlines[(offer.quote_no, facts["line_no"])]["moq"]
                return (moq is None or qty >= moq) and (offer.qty_offered is None or qty <= offer.qty_offered)

            allocation = mrp_shares.allocation_for(
                db,
                line["item_code"],
                rfq["delivery_location"],
                line["qty"],
                as_of,
                takes_share,
            )
            if allocation["status"] != "no_rule":
                supplier_allocation = allocation
                recommended = plan = None
                why = f"MRP supplier share rule v{allocation['revision']}"
                if allocation["status"] == "stop":
                    why += f" needs a buyer review ({allocation['reason_code']})"
                else:
                    why += " allocates " + ", ".join(
                        f"{part['supplier_code']} {format_qty(part['qty'])}" for part in allocation["parts"]
                    )
        parts = awards.get(line["line_no"], [])
        result_lines.append(
            LineComparison(
                rfq_line_no=line["line_no"],
                request_line_no=line["request_line_no"] or 0,
                item_code=line["item_code"],
                name=line["description"],
                qty=line["qty"],
                uom=line["uom"],
                need_by=line["selection_need_by"],
                offers=offers,
                recommended=recommended,
                why=why,
                awarded=", ".join(s for s, _ in parts) or None,
                cheapest=cheapest,
                qualifying=_independent(counting, linked),
                split=plan,
                awarded_parts=parts,
                award_reason=award_notes.get(line["line_no"], (None, False, None))[0],
                award_overridden=award_notes.get(line["line_no"], (None, False, None))[1],
                award_reason_code=award_notes.get(line["line_no"], (None, False, None))[2],
                supplier_allocation=supplier_allocation,
            )
        )
    terms = award_plan.terms_of(
        quotes,
        {
            q["supplier_code"]: sum(
                (_charges_counted(o, registration[q["no"]], credit) for o in of_quote.get(q["no"], [])), Decimal(0)
            )
            for q in quotes
        },
    )
    walk = dict(walk_aways or {})
    for x in result_lines:
        x.walk_away = walk.get(x.rfq_line_no)
    plans: sel.AwardPlans | None = None
    plan_applied = False
    planned = award_plan.open_lines(result_lines)
    if walk_aways is not None and planned:
        already = {s for x in result_lines if x.awarded for s, _ in x.awarded_parts}
        weighted = rule.method == "weighted"
        items = award_plan.items_of(planned, split_inputs, walk, weighted=weighted)
        plans = sel.plan_award(
            items, terms, min_saving_pct=rule.split_min_saving_pct, max_suppliers=rule.max_suppliers, already=already,
            names={q["supplier_code"]: q["supplier_name"] for q in quotes},
            weights=rule.weights if weighted else None,
        )  # fmt: skip
        plan_applied = award_plan.apply(planned, plans, items, terms, already, rule)
    limit_note = (
        None
        if plans is not None and plans.recommended is not None
        else _cap_suppliers(result_lines, split_inputs, rule)
    )
    if explain:
        _explain_comparison(
            db,
            rfq,
            quotes,
            result_lines,
            vendors,
            rule,
            credit,
            screen=screen,
            route_bands=_route_bands(db, rfq, lines) if screen else None,
        )
    invited = [
        dict(r)
        for r in db.execute(
            text("select supplier_code, responded_at, declined, line_nos from rfq_supplier where rfq_no = :n"),
            {"n": rfq_no},
        ).mappings()
    ]
    asked = {str(i["supplier_code"]): sorted(i["line_nos"]) for i in invited if i["line_nos"]}
    suppliers = []
    price_tolerance = tolerances.in_force(db, as_of).decimal(
        "supplier_price_buyer_pct", "2"
    )  # a quote's rise on the last price
    due_date = min((line["need_by"] for line in lines if line["need_by"]), default=None)
    stated_days = [int(q["quoted_payment_days"]) for q in quotes if q["quoted_payment_days"] is not None]
    shortest_credit = min(stated_days, default=None)
    cost_of_money = _cost_of_money(db)
    for q in quotes:
        offers = of_quote.get(q["no"], [])
        history = _history_numbers(vendors.get(q["supplier_code"]))
        judged = int(history["deliveries"] or 0)
        charges = _quote_charges(q)
        values = [
            offer.value if offer.qty_offered is None else round_money(offer.qty_offered * offer.net_price)
            for offer in offers
        ]
        goods_value = sum(values, Decimal(0))
        before_gst = goods_value + charges
        if any(offer.partial for offer in offers):
            shares = rules.allocate(charges, values)
            gst = sum(
                (
                    rules.landed_cost(value, share, sel.charged_rate(offer.gst_rate, registration[q["no"]])).tax
                    for offer, value, share in zip(offers, values, shares, strict=True)
                ),
                Decimal(0),
            )
        else:
            gst = sum((offer.tax for offer in offers), Decimal(0))
        total_compared = sel.total_cost(goods_value, charges, gst, credit)
        quantities = [
            ((o.qty_offered if o.qty_offered is not None else line_of[id(o)]["qty"]), line_of[id(o)]["uom"])
            for o in offers
        ]
        one_off = rules.one_off_per_unit(q["one_off_charge"], quantities)
        must_met, must_total = _must_haves(offers)
        dates = [o.delivery_date for o in offers]
        suppliers.append(
            {
                "supplier_code": q["supplier_code"],
                "supplier_name": q["supplier_name"],
                "quote_no": q["no"],
                "revision": q["revision"],
                "valid_until": q["valid_until"],
                "remarks": q["remarks"],
                "channel": q["channel"],
                "deviations": q["deviations"],
                "msme_category": q["msme_category"],
                "history": history,
                "history_receipts": judged,  # deliveries counted in the score (last 12 months)
                "new_supplier": scoring_rules.is_new_supplier(judged),
                "risks": sel.risk_signals(
                    prices=[(o.net_price, o.last_price, line_of[id(o)]["qty"]) for o in offers],
                    tolerance_pct=price_tolerance,
                    short_items=[line_of[id(o)]["description"] for o in offers if o.qty_offered is not None],
                    valid_until=q["valid_until"],
                    due=due_date,
                    deviations=q["deviations"],
                    on_time_pct=Decimal(history["on_time_pct"]) if history["on_time_pct"] is not None else None,
                ),
                "freight": q["freight"],
                "packing_forwarding": q["packing_forwarding"],
                "insurance": q["insurance"],
                "one_off_charge": q["one_off_charge"],
                "one_off_label": q["one_off_label"],
                "one_off_per_unit": one_off[0] if one_off else None,
                "one_off_qty": one_off[1] if one_off else None,
                "one_off_uom": quantities[0][1] if one_off else None,
                "freight_included": q["freight_included"],
                "price_basis": q["price_basis"],
                "price_metal": q["price_metal"],
                "price_base_rate": q["price_base_rate"],
                "price_base_uom": q["price_base_uom"],
                "goods_value": goods_value,
                "must_met": must_met,
                "must_total": must_total,
                "delivery_date": max((d for d in dates if d), default=None) if all(dates) and dates else None,
                "terms_worth": rules.terms_worth(
                    total_compared, q["quoted_payment_days"], shortest_credit, cost_of_money
                ),
                "score_table": _supplier_score(offers, rule),
                "payment_terms_code": q["payment_terms_code"],
                "payment_days": q["payment_days"],
                "quoted_payment_days": q["quoted_payment_days"],
                "warranty_months": q["warranty_months"],
                "total_before_gst": before_gst,
                "total_gst": gst,
                "total_with_gst": before_gst + gst,
                "total_compared": total_compared,
                "min_order_value": q["min_order_value"],
                "all_or_none": bool(q["all_or_none"]),
                "lines_quoted": sum(1 for line in lines if (q["no"], line["line_no"]) in qlines),
                "asked_lines": asked.get(q["supplier_code"]),  # None: asked for every line
            }
        )
    recommended = _whole_recommendation(result_lines)
    return Comparison(
        rfq_no=rfq_no,
        cost_of_money_pct=cost_of_money,
        shortest_credit_days=shortest_credit,
        method=rule.method,
        weights={f: getattr(rule.weights, f) for f in FACTORS},
        rule_version=rule.version,
        rule_from=rule.effective_from,
        recommended_supplier=recommended,
        why_recommended=_why_recommended(suppliers, recommended),
        min_quotes=rfq["min_quotes"] or _min_quotes(db, rfq["category_code"]),  # kept on the RFQ when it was made
        quotes_received=len(quotes),
        invited=len(invited),
        waiting_for=sorted(i["supplier_code"] for i in invited if not i["responded_at"] and not i["declined"]),
        lines=result_lines,
        suppliers=suppliers,
        rule=rule.label,
        basis=basis,
        min_quotes_rule=rfq["min_quotes_rule"],
        counting=_independent([o for line in result_lines for o in line.offers if o.compliant and o.counts], linked),
        asked=asked,
        supplier_limit_note=limit_note,
        award_plan=award_plan.as_json(
            plans, {q["supplier_code"]: q["supplier_name"] for q in quotes}, rule, applied=plan_applied
        )
        if plans is not None
        else None,
        walk_aways=walk,
        plan_terms=terms,
    )


def planned_comparison(
    db: Session,
    rfq_no: str,
    as_of: date,
    *,
    cutoff: datetime | None = None,
    explain: bool = False,
    screen: bool = False,
) -> Comparison:
    """The comparison with the open lines recommended as one plan for the whole RFQ (freight once for each supplier, one
    supplier unless a mix saves the rule's percent, prices inside each item's walk-away). What a screen shows and what an
    award is judged against; the Negotiation tab's own comparison is the plain one (it would ask for itself)."""
    from p2p.sourcing import award_walk_away  # noqa: PLC0415 - sourcing builds on orders

    return comparison(
        db, rfq_no, as_of, cutoff=cutoff, explain=explain, screen=screen,
        walk_aways=award_walk_away.for_rfq(db, rfq_no, as_of),
    )  # fmt: skip


def comparison_as_shown(
    db: Session, rfq_no: str, today: date, *, explain: bool = False, plan: bool = True
) -> Comparison:
    """The comparison a screen shows. An RFQ still out is read as of today; an awarded one as of the day it was
    awarded, so a quote that was in time on that day is not shown as dropped later because the need-by date has since
    passed (the page would say "0 of 3 quotes count" beside the award it recorded)."""
    awarded_on = db.execute(
        text(f"select max(awarded_on) from award where rfq_no = :n and {LIVE}"),  # noqa: S608
        {"n": rfq_no},
    ).scalar()
    status = db.execute(text("select status from rfq where no = :n"), {"n": rfq_no}).scalar()
    return (planned_comparison if plan else comparison)(
        db,
        rfq_no,
        min(today, awarded_on) if status == "awarded" and awarded_on else today,
        explain=explain,
        screen=explain,
    )


_COMPARISON_HEADERS = [
    "Line", "Item", "Qty asked", "Qty offered", "Unit", "Needed by", "Supplier code", "Supplier name",
    "Quote", "Revision", "Unit price (Rs)", "Discount %", "Net price (Rs)", "GST %", "Value before GST (Rs)",
    "Charges (Rs)", "GST (Rs)", "Compared (Rs)", "With GST (Rs)", "Delivery days", "Delivery date",
    "Payment days", "Valid until", "Rank", "Score", "Must-haves failed", "Recommended", "Awarded",
]  # fmt: skip
_SUPPLIER_HEADERS = [
    "Supplier code", "Supplier name", "Quote", "Revision", "Valid until", "Freight (Rs)",
    "Packing and forwarding (Rs)", "Insurance (Rs)", "One-off charge (Rs)", "Goods before GST (Rs)",
    "GST (Rs)", "With GST (Rs)", "Compared (Rs)", "Terms worth (Rs)", "Payment days", "Warranty (months)",
    "Lines quoted", "Channel", "Deviations", "Must-haves met",
]  # fmt: skip
_MONEY = "#,##0.00"


def comparison_workbook(db: Session, rfq_no: str, today: date) -> bytes:
    """The comparison the RFQ page shows, as an Excel workbook: one row per offer, then each supplier's totals.

    Read only: built from `comparison_as_shown`, so an awarded RFQ downloads as it was awarded. Money cells carry the
    Decimal amounts themselves; no figure is worked out here."""
    comp = comparison_as_shown(db, rfq_no, today)
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Comparison"
    sheet.append([f"Comparison for {rfq_no}"])
    sheet["A1"].font = Font(bold=True, size=12)
    sheet.append(["Basis", comp.basis])
    sheet.append(["Selection rule", f"{comp.rule} (version {comp.rule_version})" if comp.rule_version else comp.rule])
    sheet.append([
        "Quotes", f"{comp.counting} counting of {comp.min_quotes} wanted; {comp.quotes_received} received; "
        f"{comp.invited} invited",
    ])  # fmt: skip
    sheet.append(["Recommended supplier", comp.recommended_supplier or ""])
    if comp.why_recommended:
        sheet.append(["Why recommended", "; ".join(comp.why_recommended)])
    sheet.append([])
    header_row = sheet.max_row + 1
    sheet.append(_COMPARISON_HEADERS)
    for cell in sheet[header_row]:
        cell.font = Font(bold=True)
    valid_until = {str(s["supplier_code"]): s["valid_until"] for s in comp.suppliers}
    for line in comp.lines:
        split_codes = (
            {part.supplier_code for part in line.split.parts}
            if line.split_recommended and line.split
            else set()
        )  # fmt: skip
        awarded_codes = {code.strip() for code in (line.awarded or "").split(",") if code.strip()}
        for offer in line.offers:
            sheet.append([
                line.rfq_line_no, line.name, line.qty, offer.qty_offered, line.uom or "", line.need_by,
                offer.supplier_code, offer.supplier_name, offer.quote_no, offer.revision, offer.unit_price,
                offer.discount_pct, offer.net_price, offer.gst_rate, offer.value, offer.charges, offer.tax,
                offer.cost, offer.landed, offer.delivery_days, offer.delivery_date, offer.payment_days,
                valid_until.get(offer.supplier_code), offer.rank, offer.score, "; ".join(offer.flags),
                "Yes (split)" if offer.supplier_code in split_codes else "Yes" if line.recommended == offer.supplier_code else "",
                "Yes" if offer.supplier_code in awarded_codes else "",
            ])  # fmt: skip
            row = sheet.max_row
            for column in (6, 21, 23):
                sheet.cell(row=row, column=column).number_format = "yyyy-mm-dd"
            for column in (11, 13, 15, 16, 17, 18, 19):
                sheet.cell(row=row, column=column).number_format = _MONEY
    sheet.freeze_panes = f"A{header_row + 1}"
    widths = (6, 34, 11, 11, 8, 12, 12, 22, 12, 9, 14, 10, 14, 9, 16, 12, 12, 14, 14, 12, 13, 12, 12, 8, 8, 30, 13, 10)
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width

    totals = book.create_sheet("Suppliers")
    totals.append(_SUPPLIER_HEADERS)
    for cell in totals[1]:
        cell.font = Font(bold=True)
    for supplier in comp.suppliers:
        totals.append([
            supplier["supplier_code"], supplier["supplier_name"], supplier["quote_no"], supplier["revision"],
            supplier["valid_until"], supplier["freight"], supplier["packing_forwarding"], supplier["insurance"],
            supplier["one_off_charge"], supplier["goods_value"], supplier["total_gst"], supplier["total_with_gst"],
            supplier["total_compared"], supplier["terms_worth"], supplier["quoted_payment_days"],
            supplier["warranty_months"], supplier["lines_quoted"], supplier["channel"], supplier["deviations"],
            f"{supplier['must_met']} of {supplier['must_total']}",
        ])  # fmt: skip
        row = totals.max_row
        totals.cell(row=row, column=5).number_format = "yyyy-mm-dd"
        for column in (6, 7, 8, 9, 10, 11, 12, 13, 14):
            totals.cell(row=row, column=column).number_format = _MONEY
    for column, width in enumerate(
        (12, 24, 12, 9, 12, 12, 16, 12, 14, 16, 12, 14, 14, 14, 12, 12, 11, 12, 20, 13), start=1
    ):
        totals.column_dimensions[get_column_letter(column)].width = width
    totals.freeze_panes = "A2"
    # text from people and suppliers stays text: a name starting with "=" must never become a formula
    for page in (sheet, totals):
        for row in page.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def award_explanations(db: Session, po_no: str) -> list[dict[str, Any]]:
    """The award facts for the source lines of an order, including orders with more than one source."""
    found = db.execute(
        text("""
            with sources as (
                select s.request_no, s.request_line_no, s.source_ref from po_line_source s
                where s.po_no = :n and s.status <> 'cancelled'
                union
                select l.request_no, l.request_line_no, l.source_ref from po_line l
                where l.po_no = :n and l.status <> 'cancelled' and l.source = 'award'
            )
            select distinct on (q.rfq_no, rl.line_no) q.rfq_no, rl.line_no, rl.description, a.supplier_code,
                a.quote_no, a.reason, a.overridden, a.selection_rule, a.awarded_on, a.at,
                (select e.after->'supplier_why'->rl.line_no::text from audit_event e
                 where e.entity = 'rfq' and e.entity_id = q.rfq_no and e.action = 'rfq.award'
                   and e.after->'award_ids'->rl.line_no::text @> jsonb_build_array(a.id)
                 order by e.id desc limit 1) as explanation
            from sources s join quote q on q.no = s.source_ref
            join rfq_line rl on rl.rfq_no = q.rfq_no and rl.request_no = s.request_no
                and rl.request_line_no = s.request_line_no
            join award a on a.rfq_no = q.rfq_no and a.rfq_line_no = rl.line_no and a.quote_no = q.no
            join po p on p.no = :n and p.supplier_code = a.supplier_code
            where a.status = 'final' and a.at <= p.created_at
            order by q.rfq_no, rl.line_no, a.id desc
        """),
        {"n": po_no},
    ).mappings()
    result = []
    comparisons: dict[tuple[str, date, datetime], Comparison] = {}
    for raw in found:
        row = dict(raw)
        on, at = row.pop("awarded_on"), row.pop("at")
        row["recorded"] = row["explanation"] is not None
        if not row["recorded"] and on:
            key = (row["rfq_no"], on, at)
            if key not in comparisons:
                try:
                    comparisons[key] = comparison(db, key[0], on, cutoff=at, explain=True)
                except selection_rule.SelectionRuleError:
                    result.append(row)
                    continue
            if comparisons[key].rule == row["selection_rule"]:
                row["explanation"] = next(
                    (line.explanation for line in comparisons[key].lines
                     if line.rfq_line_no == row["line_no"] and any(o.quote_no == row["quote_no"] for o in line.offers)),
                    None,
                )  # fmt: skip
        result.append(row)
    return result


def _flag_links(db: Session, suppliers: list[str]) -> set[frozenset[str]]:
    """Pairs of the suppliers that an open flag names together (a possible related party)."""
    return {
        frozenset((str(a), str(b)))
        for a, b in db.execute(
            text(
                "select supplier_code, other_ref from supplier_flag where cleared_at is null "
                "and supplier_code = any(:s) and other_ref = any(:s)"
            ),
            {"s": suppliers},
        )
    }


def _independent(offers: list[Offer], linked: set[frozenset[str]]) -> int:
    """How many independent quotes: suppliers an open flag links together count as one until it is cleared."""
    groups: list[set[str]] = []
    for code in dict.fromkeys(o.supplier_code for o in offers):
        joined = [g for g in groups if any(frozenset((code, other)) in linked for other in g)]
        merged = {code}.union(*joined) if joined else {code}
        groups = [g for g in groups if g not in joined] + [merged]
    return len(groups)


# ---- selecting --------------------------------------------------------------------------------


@dataclass
class AwardResult:
    rfq_no: str
    awarded: dict[int, str]  # line to supplier(s), comma separated for a split
    overridden: list[int]
    complete: bool  # every line of the RFQ now has a selection
    proposal_id: int | None = None  # the award waits for an approver (the proposal)
    why: str = ""  # for the screen: who it waits for and why, in words
    decision: Any = None  # a period RFQ: the award waiting for the band's approver (award_approval.Proposed)


Parts = list[tuple[str, Decimal]]


def _parts_of_choice(line: LineComparison, supplier: str) -> Parts:
    offer = next((o for o in line.offers if o.supplier_code == supplier), None)
    if offer is None:
        raise QuoteError(f"{supplier} has not quoted line {line.rfq_line_no}")
    if offer.partial:
        raise QuoteError(
            f"{supplier} offers only {format_qty(offer.qty_offered)} of {format_qty(line.qty)} on line "
            f"{line.rfq_line_no}; split the line"
        )
    return [(supplier, line.qty)]


def _check_split(line: LineComparison, parts: Parts) -> None:
    if len({s for s, _ in parts}) != len(parts) or len(parts) < 2:
        raise QuoteError(f"line {line.rfq_line_no}: a split names two or more different suppliers")
    for supplier, qty in parts:
        offer = next((o for o in line.offers if o.supplier_code == supplier), None)
        if offer is None:
            raise QuoteError(f"{supplier} has not quoted line {line.rfq_line_no}")
        if qty <= 0 or (offer.qty_offered is not None and qty > offer.qty_offered):
            raise QuoteError(f"line {line.rfq_line_no}: {supplier} cannot take {format_qty(qty)}")
    if sum((q for _, q in parts), Decimal(0)) != line.qty:
        raise QuoteError(f"line {line.rfq_line_no}: the split must add up to {format_qty(line.qty)}")


def _is_recommended(line: LineComparison, parts: Parts) -> bool:
    """The choice is the recommendation: the offer the rule ranks first (the cheapest under total cost, the best score
    under the weighted rule), or the split the comparison recommends."""
    if allocation := line.supplier_allocation:
        return allocation["status"] == "ready" and sorted(parts) == sorted(
            (part["supplier_code"], part["qty"]) for part in allocation["parts"]
        )
    if line.split_recommended and line.split is not None:
        return sorted(parts) == sorted((p.supplier_code, p.qty) for p in line.split.parts)
    if len(parts) != 1:
        return False
    supplier = parts[0][0]
    offer = next(o for o in line.offers if o.supplier_code == supplier)
    return offer.compliant and supplier == line.recommended


def _retire_lapsed(db: Session, rfq_no: str, line_no: int, supplier: str) -> None:
    """A lapsed award of the same supplier on the line (replaced by a buyer's choice, expired, never activated) still
    holds the unique `award_live` slot by its status; it keeps its lapse reason as history and gives the slot up."""
    db.execute(
        text(
            "update award set status = 'withdrawn' where rfq_no = :r and rfq_line_no = :l and supplier_code = :s "
            "and lapsed_at is not null and status in ('final', 'approved')"
        ),
        {"r": rfq_no, "l": line_no, "s": supplier},
    )


def award(
    db: Session,
    rfq_no: str,
    choices: dict[int, str],
    actor: Actor,
    *,
    reason: str | None = None,
    reason_code: str | None = None,
    as_of: date,
    tenant: str | None = None,
    splits: dict[int, Parts] | None = None,
    agreed: bool = False,
    regret_notes: bool = True,
    tell_others: bool = False,
    internal_recommendation: bool = False,
    cutoff: datetime | None = None,
) -> AwardResult:
    """Select a supplier for RFQ lines (or share a line between suppliers, `splits`: line to supplier and quantity).

    A written reason is required when a choice is not the recommended offer (or the recommended
    split), and when a line has fewer qualifying quotes than the route asked for. A selection is final for a line; the
    purchase orders follow from it, one per supplier.

    With `tell_others`, the award that completes an operational RFQ queues one short note to each supplier that quoted
    and won nothing (sourcing/award_notice.py); a period RFQ has its own regret notes (`regret_notes`).

    The reason is the buyer's note; with a `reason_code` from the pick list (`sel.AWARD_REASONS`) the reason kept is
    the code's words followed by the note, and the code is stored with the award.
    """
    note = reason
    try:
        reason = sel.award_reason_words(reason_code, note)
    except ValueError as exc:
        raise QuoteError(str(exc)) from None
    rfq = db.execute(
        text("select status, request_no, kind, type from rfq where no = :n for update"), {"n": rfq_no}
    ).first()
    if rfq is None:
        raise QuoteError(f"{rfq_no} does not exist")
    status = rfq[0]
    if not agreed:  # one award proposal at a time: a second one while it waits is refused
        short_award.refuse_if_waiting(db, rfq_no)
    elif (
        status == "award_proposed"
        and not db.execute(
            text("select 1 from award_decision where rfq_no = :n and status = 'waiting'"), {"n": rfq_no}
        ).first()
    ):  # the Manager agreed to the award that was waiting: it is made now
        status = "sent"
        db.execute(text("update rfq set status = 'sent' where no = :n"), {"n": rfq_no})
    if status == "award_proposed":
        raise QuoteError(f"the award of {rfq_no} waits for its approver; it can be withdrawn first")
    if status != "sent":
        raise QuoteError(f"{rfq_no} is {status}; a supplier can only be selected while the RFQ is out")
    from p2p.sourcing import negotiations  # noqa: PLC0415

    if negotiations.pending(db, rfq_no, as_of):
        raise QuoteError("Wait for the counter-offer replies or their deadline before selecting suppliers")
    if (cutoff is not None or actor.kind == "service") and negotiations.started(db, rfq_no):
        raise QuoteError("The buyer selects the award after a negotiation round")
    wanted: dict[int, Parts] = {**{k: [(v, Decimal(0))] for k, v in choices.items()}, **(splits or {})}
    if not wanted:
        raise QuoteError("choose a supplier for at least one line")
    if rfq[3] == "combined":  # the lines of several requests: one that moved since the mailing makes the choice stale
        _refuse_changed(db, rfq_no, list(wanted))
    comp = planned_comparison(db, rfq_no, as_of, cutoff=cutoff, explain=True)
    by_line = {line.rfq_line_no: line for line in comp.lines}
    overridden: list[int] = []
    short: list[str] = []
    late: list[str] = []
    above: list[str] = []  # chosen prices above the item's walk-away: a reason, and the Manager decides
    above_lines: set[int] = set()
    failing: list[str] = []  # chosen suppliers that fail a must-have: the Manager always decides these
    chosen: dict[int, list[tuple[Offer, Decimal]]] = {}
    for line_no, asked in wanted.items():
        line = by_line.get(line_no)
        if line is None:
            raise QuoteError(f"line {line_no} is not on {rfq_no}")
        if line.awarded:
            raise QuoteError(f"line {line_no} already has a supplier selected: {line.awarded}")
        if splits and line_no in splits:
            parts = list(asked)
            _check_split(line, parts)
        else:
            parts = _parts_of_choice(line, asked[0][0])
        if line.supplier_allocation and not _is_recommended(line, parts):
            raise QuoteError(f"line {line_no}: {line.why}. The full share allocation must qualify before award")
        offers = {o.supplier_code: o for o in line.offers}
        for s, _ in parts:
            if not offers[s].counts:
                raise QuoteError(f"{PROSPECT_REFUSED}: {s} {offers[s].why_not}")
            expired = next((f for f in offers[s].flags if f.startswith("expired")), None)
            if expired:  # an award is refused after the quote's validity, with or without a reason (Rev s12 #16, OP-9)
                raise QuoteError(f"{s}'s quote {expired}: ask for a renewed price before selecting it")
            if offers[s].late_by:
                late.append(
                    f"line {line_no}: {offers[s].supplier_name} delivers {count(offers[s].late_by, 'day')} late"
                )
        chosen[line_no] = [(offers[s], q) for s, q in parts]
        if over := award_plan.above_walk_away(line, parts, comp.walk_aways):
            above.extend(over)
            above_lines.add(line_no)
        recommended = _is_recommended(line, parts) or (
            internal_recommendation and len(parts) == 1 and parts[0][0] == line.recommended
        )
        if not recommended or not all(offers[s].compliant for s, _ in parts):
            overridden.append(line_no)
        failing.extend(offers[s].supplier_name for s, _ in parts if not offers[s].compliant)
        if line.qualifying < comp.min_quotes:
            dropped = len(line.offers) - line.qualifying
            short.append(
                f"line {line_no}: only {count(line.qualifying, 'quote')} came in and {comp.min_quotes} are wanted"
                + (f" ({dropped} more did not qualify)" if dropped else "")
            )
    if breaks := award_plan.condition_breaks(by_line, chosen, comp.plan_terms):
        raise QuoteError(award_plan.refusal(breaks))
    if late and (actor.kind != "user" or not (reason and reason.strip())):
        raise QuoteError("a reason is required from the buyer to select a late quote: " + ", ".join(late))
    if above and not agreed and actor.kind != "user":
        raise QuoteError(
            "a buyer's reason and the Manager's approval are needed above the walk-away: " + "; ".join(above)
        )
    if (overridden or short or above) and not (reason and reason.strip()):
        why = []
        if overridden:
            why.append("a choice is not the recommended offer")
        if above:
            why.append("a price is above the walk-away")
        why.extend(short)
        raise QuoteError("a reason is required: " + " and ".join(why))
    supplier_why = {str(k): by_line[k].explanation for k in chosen}
    call = None
    if (
        not agreed and not above
    ):  # the company's small-decision limits: the buyer, Operations or the Manager decides (owner, 12 Dec)
        user_id = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
        call = small_decisions.judge_award(db, rfq_no, chosen, by_line, overridden, as_of, user_id)
    if call is not None and call.decider != small_formulas.BUYER and not short_award.pending(db, rfq_no):
        why_not = small_rules.require_reason(reason) if actor.kind == "user" else reason
        short_award.mark_proposed(db, rfq_no)  # committed with the proposal
        pid = proposals.propose(
            db, actor, action=SHORT_ACTION, value=_chosen_value(chosen),
            summary=small_decisions.proposal_words(rfq_no, call, why_not),
            payload={
                "rfq": rfq_no, "choices": {str(k): v for k, v in choices.items()},
                "splits": {str(k): [[s, str(q)] for s, q in v] for k, v in (splits or {}).items()},
                "reason": note, "reason_code": reason_code, "tenant": tenant, "regret_notes": regret_notes,
                "tell_others": tell_others,
                "small": {"kind": call.kind, "decider": call.decider, "always": call.always, "words": call.words,
                          "rule": call.rule.label if call.rule else None, "amount": str(call.award_value)},
            },
            required_permission=short_award.LATE_PERMISSION if call.decider == small_formulas.OPERATIONS
            else "sourcing.route_approve",
        )  # fmt: skip
        who = "Operations" if call.decider == small_formulas.OPERATIONS else "the Manager"
        return AwardResult(
            rfq_no, {}, overridden, False, proposal_id=pid, why=f"Waiting for {who}: {small_decisions.reasons(call)}"
        )
    if call is not None and call.uses_limit:
        small_rules.require_reason(reason)
        failing = []  # inside the buyer's limit: the buyer decides, and it is on the Manager's monthly review
    # Too few quotes goes to the Manager above the buying route's limit; a quote failing a must-have always does.
    agreement = _needs_agreement(db, rfq_no, chosen, as_of) if short else ""
    needs = ", ".join(dict.fromkeys(failing)) or agreement
    if (short or failing or above) and not agreed and (needs or above):
        short_award.mark_proposed(db, rfq_no)  # committed with the proposal
        manager_always = [
            *([f"a must-have waived ({needs})"] if failing else []),
            *([f"a price above the walk-away ({'; '.join(above)})"] if above else []),
        ]
        pid = proposals.propose(
            db, actor, action=SHORT_ACTION, value=_chosen_value(chosen),
            summary=(f"Select on {rfq_no} with a price above the walk-away ({'; '.join(above)}). Reason: {reason}"
                     if above else
                     f"Select on {rfq_no} with a quote that fails a must-have ({needs}). Reason: {reason}"
                     if failing else f"Select on {rfq_no} with too few counting quotes ({needs}). Reason: {reason}"),
            payload={
                "rfq": rfq_no, "choices": {str(k): v for k, v in choices.items()},
                "splits": {str(k): [[s, str(q)] for s, q in v] for k, v in (splits or {}).items()},
                "reason": note, "reason_code": reason_code, "tenant": tenant, "regret_notes": regret_notes,
                "tell_others": tell_others,
                # a must-have waived, or a price above the walk-away, is the Manager's whatever the value: on the
                # Admin's list once signed off
                **({"manager_always": manager_always} if manager_always else {}),
            },
            required_permission="sourcing.route_approve",
        )  # fmt: skip
        too_few = [f"too few counting quotes ({'; '.join(short)}; {agreement})"] if agreement else []
        return AwardResult(
            rfq_no,
            {},
            overridden,
            False,
            proposal_id=pid,
            why="Waiting for the Manager: " + "; ".join(manager_always + too_few),
        )
    if rfq[2] == "period":  # the band's approver decides; no order is made from a period award
        from p2p.sourcing import award_approval  # noqa: PLC0415 - sourcing builds on orders

        try:
            got = award_approval.propose(
                db, actor, rfq_no, chosen, reason=reason, overridden=overridden, as_of=as_of,
                regret_notes=regret_notes, tenant=tenant, supplier_why=supplier_why,
            )  # fmt: skip
        except (award_approval.AwardError, ApprovalRuleError) as exc:
            db.rollback()
            raise QuoteError(str(exc)) from None
        picked_words = {k: ", ".join(o.supplier_code for o, _ in p) for k, p in chosen.items()}
        _settle(db, rfq_no, "its award is proposed")
        return AwardResult(rfq_no, picked_words, overridden, False, decision=got)

    who = actor.id if actor.kind == "user" else f"{actor.kind}:{actor.id}"
    award_ids: dict[str, list[int]] = defaultdict(list)
    for line_no, picked in chosen.items():
        for offer, qty in picked:
            _retire_lapsed(db, rfq_no, line_no, offer.supplier_code)
            first, saving = negotiations.award_saving(
                db, offer.quote_no, offer.supplier_code, rfq_no, line_no, offer.net_price, qty
            )
            award_id = db.execute(
                text(
                    "insert into award (rfq_no, rfq_line_no, supplier_code, quote_no, qty, price, reason, overridden, "
                    "by_user, split, selection_rule, conditional, awarded_on, first_quote_price, negotiation_saving, "
                    "reason_code) values (:r, :l, :s, :q, :qty, :p, :why, :o, :by, :split, :rule, :cond, :on, :first, "
                    ":saving, :code) returning id"
                ),
                {
                    "r": rfq_no,
                    "l": line_no,
                    "s": offer.supplier_code,
                    "q": offer.quote_no,
                    "qty": qty,
                    "p": offer.net_price,
                    "why": reason if line_no in overridden or line_no in above_lines or short else by_line[line_no].why,
                    "o": line_no in overridden,
                    "by": who,
                    "split": len(picked) > 1,
                    "rule": comp.rule,
                    "cond": offer.supplier_status == "prospect",
                    "on": as_of,
                    "first": first,
                    "saving": saving,
                    "code": reason_code if line_no in overridden or line_no in above_lines or short else None,
                },
            ).scalar_one()
            award_ids[str(line_no)].append(award_id)
            if offer.supplier_status == "prospect":  # a conditional award: no order until the supplier is active (R5)
                audit.record(
                    db, actor, "award.conditional", "rfq", rfq_no,
                    after={"line": line_no, "supplier": offer.supplier_code, "quote": offer.quote_no},
                    reason="a prospect is awarded on condition that it is qualified and activated before any order",
                )  # fmt: skip
    awarded_all = db.execute(
        text(f"select count(distinct rfq_line_no) from award where rfq_no = :n and {LIVE}"),  # noqa: S608
        {"n": rfq_no},
    ).scalar_one()
    complete = awarded_all == len(comp.lines)
    if complete:
        db.execute(text("update rfq set status = 'awarded' where no = :n"), {"n": rfq_no})
        tasks.close(db, "rfq_award", {"rfq_no": rfq_no}, actor, "The quotation was awarded.")
        task_lifecycle.reconcile(db, actor, subject_type="rfq", ref=rfq_no)
    audit.record(
        db,
        actor,
        "rfq.award",
        "rfq",
        rfq_no,
        after={
            "awards": {
                str(k): [
                    {"supplier": o.supplier_code, "qty": format_qty(q), "price": str(o.net_price), "quote": o.quote_no}
                    for o, q in picked
                ]
                for k, picked in chosen.items()
            },
            "ranking": {
                str(k): [
                    {
                        "supplier": o.supplier_code,
                        "rank": o.rank,
                        "cost": str(o.cost),
                        "score": o.score,
                        "dropped": o.flags,
                    }
                    for o in by_line[k].offers
                ]
                for k in chosen
            },
            "why": {str(k): by_line[k].why for k in chosen},
            "supplier_why": supplier_why,
            "award_ids": award_ids,
            "overridden": overridden,
            "reason_code": reason_code,
            "reason_note": note,
            "too_few_quotes": short,
            "above_walk_away": above,
            "complete": complete,
        },
        reason=reason,
        rule_version=comp.rule,
    )
    if call is not None and call.uses_limit and call.rule is not None:
        small_rules.record_use(
            db, actor, call.rule, rfq_no, str(reason), amount=call.award_value, extra=call.extra or None,
            entity="rfq", **small_decisions.facts_of(call),
        )  # fmt: skip
    if complete and tell_others:
        from p2p.sourcing import award_notice  # noqa: PLC0415 - sourcing builds on orders

        award_notice.tell_others(db, actor, rfq_no)
    if not internal_recommendation:
        _decide_ranking(db, rfq_no, actor, overridden, reason)
    db.commit()
    if complete:
        _settle(db, rfq_no, "every line has a supplier selected")
    if tenant:
        for request_no in _source_requests(db, rfq_no, list(chosen)):
            worker.enqueue(tenant, "order_request", {"request_no": request_no})
    return AwardResult(
        rfq_no, {k: ", ".join(o.supplier_code for o, _ in picked) for k, picked in chosen.items()}, overridden, complete
    )


def award_preview(
    db: Session, rfq_no: str, choices: dict[int, str], splits: dict[int, Parts] | None, user_id: int | None, as_of: date
) -> dict[str, Any]:
    """What the limits say about an award before it is made (the award panel): the extra cost against the recommended
    supplier, whether it is inside the buyer's limit, and who decides when it is not. Nothing is written."""
    wanted: dict[int, Parts] = {**{k: [(v, Decimal(0))] for k, v in choices.items()}, **(splits or {})}
    if not wanted:
        raise QuoteError("choose a supplier for at least one line")
    comp = planned_comparison(db, rfq_no, as_of, explain=True)
    by_line = {line.rfq_line_no: line for line in comp.lines}
    chosen: dict[int, list[tuple[Offer, Decimal]]] = {}
    overridden: list[int] = []
    above: list[str] = []
    for line_no, asked in wanted.items():
        line = by_line.get(line_no)
        if line is None:
            raise QuoteError(f"line {line_no} is not on {rfq_no}")
        parts = list(asked) if splits and line_no in splits else _parts_of_choice(line, asked[0][0])
        offers = {o.supplier_code: o for o in line.offers}
        missing = [s for s, _ in parts if s not in offers]
        if missing:
            raise QuoteError(f"{missing[0]} has not quoted line {line_no}")
        chosen[line_no] = [(offers[s], q) for s, q in parts]
        above += award_plan.above_walk_away(line, parts, comp.walk_aways)
        if not _is_recommended(line, parts) or not all(offers[s].compliant for s, _ in parts):
            overridden.append(line_no)
    call = None if above else small_decisions.judge_award(db, rfq_no, chosen, by_line, overridden, as_of, user_id)
    names = ", ".join(dict.fromkeys(o.supplier_name for parts in chosen.values() for o, _ in parts))
    recommended = ", ".join(
        dict.fromkeys(
            str(r.supplier_name) for line_no in overridden if (r := _reference_offer(by_line[line_no])) is not None
        )
    )
    out: dict[str, Any] = {"rfq": rfq_no, "pick": names, "recommended": recommended, "kind": "recommended",
                           "overridden": overridden, "decider": small_formulas.BUYER, "rule_in_force": False,
                           "above_walk_away": above,
                           "conditions": award_plan.condition_breaks(by_line, chosen, comp.plan_terms)}  # fmt: skip
    if above:  # the Manager decides it, whatever the limits say
        out |= {"decider": small_formulas.MANAGER, "reason_required": True, "words": "; ".join(above)}
    if call is None:
        return out
    out.update(small_decisions.preview_of(call, names, recommended))
    return out


def _reference_offer(line: LineComparison) -> Offer | None:
    return small_decisions.reference(line)


SHORT_ACTION = short_award.ACTION


def _settle(db: Session, rfq_no: str, why: str) -> None:
    """The RFQ's no-response case is done (sourcing/closing.py)."""
    from p2p.sourcing import closing  # noqa: PLC0415 - sourcing builds on orders

    closing.settle(db, rfq_no, why)


def _decide_ranking(db: Session, rfq_no: str, actor: Actor, overridden: list[int], reason: str | None) -> None:
    """The buyer's selection decides the ranking explanation: accepted when it is the recommendation, else rejected with
    the reason. It never blocks the selection. Does not commit."""
    from p2p.sourcing import notes  # noqa: PLC0415 - sourcing builds on orders

    notes.decide_ranking(db, rfq_no, actor, accepted=not overridden, note=reason)


def _needs_agreement(db: Session, rfq_no: str, chosen: dict[int, list[tuple[Offer, Decimal]]], as_of: date) -> str:
    """Too few counting quotes (R9): above the buying route's agreement limit the purchase manager agrees as well."""
    from p2p.sourcing import route  # noqa: PLC0415 - sourcing builds on orders

    category = db.execute(text("select category_code from rfq where no = :n"), {"n": rfq_no}).scalar()
    limit = route.rule_for(db, category, as_of).agree_above
    value = _chosen_value(chosen)
    return f"{format_inr(value)} is above {format_inr(limit)}" if value > limit else ""


def _chosen_value(chosen: dict[int, list[tuple[Offer, Decimal]]]) -> Decimal:
    """The selection's value before tax: a whole line at its offer's value, a share at its quantity."""
    return sum(
        (round_money(q * o.net_price) if q else o.value for picked in chosen.values() for o, q in picked), Decimal(0)
    )


def _source_requests(db: Session, rfq_no: str, line_nos: list[int]) -> list[str]:
    """The requests the orders for these lines are made for: the RFQ's one, or each line's own on a combined RFQ."""
    return sorted(
        {
            str(r[0])
            for r in db.execute(
                text(
                    "select request_no from rfq_line where rfq_no = :n and line_no = any(:lines) "
                    "and request_no is not null"
                ),
                {"n": rfq_no, "lines": line_nos},
            )
        }
    )


def _refuse_changed(db: Session, rfq_no: str, line_nos: list[int]) -> None:
    """A combined RFQ asks for several requests' lines: one whose request or line moved is stale, and it is refused."""
    for line_no, request_no, request_status, line_status in db.execute(
        text(
            "select l.line_no, l.request_no, r.status, rl.status from rfq_line l "
            "join request r on r.no = l.request_no "
            "join request_line rl on rl.request_no = l.request_no and rl.line_no = l.request_line_no "
            "where l.rfq_no = :n and l.line_no = any(:lines) order by l.line_no"
        ),
        {"n": rfq_no, "lines": line_nos},
    ):
        if request_status != "approved" or line_status != "sourcing":
            raise QuoteError(
                f"line {line_no} of {rfq_no}: {request_no} is {request_status} and its line is {line_status} since the "
                "quotation request went out; it is stale, so the line is asked for again"
            )


@proposals.executor(SHORT_ACTION)
def _award_agreed(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """The purchase manager agreed: the buyer's selection is made as it was asked, in the buyer's name."""
    running = proposals.RUNNING.get()
    buyer = running[1] if running else actor
    small = payload.get("small") or {}
    always = [*(small.get("always") or []), *(payload.get("manager_always") or [])]
    if always and running:  # the Manager's own exception, for the Admin's list
        what = "; ".join([*always, str(small["words"])] if small.get("words") else always)
        small_rules.record_manager_use(db, actor, running[0], str(payload["rfq"]), f"Award: {what}",
                                       str(small.get("rule") or "always the Manager's"))  # fmt: skip
    elif small.get("decider") == small_formulas.OPERATIONS and running and small.get("rule"):
        # Operations decided a late quote below the Manager: a use of the limit, on the monthly review
        small_rules.record_decided(
            db, actor, running[0], "late_quote", str(small["rule"]), str(payload["rfq"]),
            amount=Decimal(str(small["amount"])) if small.get("amount") else None, entity="rfq",
            decision="late_quote", words=small.get("words"), fallback_reason=payload.get("reason"),
        )  # fmt: skip
    result = award(
        db, str(payload["rfq"]), {int(k): str(v) for k, v in dict(payload["choices"]).items()}, buyer,
        reason=payload.get("reason"), reason_code=payload.get("reason_code"), as_of=business_today(),
        tenant=payload.get("tenant"),
        splits={int(k): [(str(s), Decimal(q)) for s, q in v] for k, v in dict(payload.get("splits") or {}).items()},
        agreed=True, regret_notes=bool(payload.get("regret_notes", True)),
        tell_others=bool(payload.get("tell_others", False)),
    )  # fmt: skip
    if result.decision is not None:
        return {"award_proposed": result.decision.decision_id, "approver": result.decision.approver}
    orders = _order_now(db, payload.get("tenant"), str(payload["rfq"]), list(result.awarded))
    return {"awarded": {str(k): v for k, v in result.awarded.items()}, "complete": result.complete, "orders": orders}


def _order_now(db: Session, tenant: Any, rfq_no: str, line_nos: list[int]) -> list[str]:
    """The approver sees the orders the award made: they are made now (the queued job then finds nothing left)."""
    if not tenant:
        return []
    from p2p.orders import service  # noqa: PLC0415 - the order service reads awards made here

    made: list[str] = []
    for request_no in _source_requests(db, rfq_no, line_nos):
        try:
            made += service.order_request(db, str(tenant), request_no, as_of=business_today()).pos
            db.commit()
        except Exception:  # noqa: BLE001 - the queued job orders it instead
            db.rollback()
    return made


def auto_award(db: Session, tenant: str, rfq_no: str, *, as_of: date) -> AwardResult | None:
    """Select the recommendations without a person, when the autonomy gate allows it and nothing is in doubt.

    Only when every invited supplier has replied or declined, and every line has enough qualifying quotes and a single
    recommended offer that is also the cheapest and raises no price question. Otherwise the buyer decides.
    """
    from p2p.sourcing import negotiations  # noqa: PLC0415

    header = db.execute(text("select kind, autopilot_policy_revision from rfq where no = :n"), {"n": rfq_no}).one()
    if short_award.pending(db, rfq_no):
        return None  # an award waits for the Manager
    if header[0] == "period" or header[1] is not None or negotiations.started(db, rfq_no):
        return None  # a period award is always proposed by a buyer and decided by the band's approver
    comp = planned_comparison(db, rfq_no, as_of)
    if comp.waiting_for or comp.quotes_received < comp.min_quotes or comp.supplier_limit_note:
        return None
    for line in comp.lines:
        if line.recommended is None or line.awarded or line.needs_question or line.split_saves or line.capped:
            return None  # a line that could be shared (or was changed by the supplier limit) is a buyer's decision
        if award_plan.above_walk_away(line, [(line.recommended, line.qty)], comp.walk_aways):
            return None  # above the walk-away: a buyer's reason and the Manager's approval, never the system's
        if line.recommended != line.cheapest or line.qualifying < comp.min_quotes:
            return None
        if any(o.supplier_status != "active" for o in line.offers if o.supplier_code == line.recommended):
            return None  # a conditional award to a prospect is always a person's decision
    value = sum(
        (o.value for line in comp.lines for o in line.offers if o.supplier_code == line.recommended), Decimal(0)
    )
    gate = autonomy.gate(db, AWARD_DECISION, value=value, confidence=1.0)  # a rule picked it, not a model's guess
    if not gate.allowed:
        return None
    result = award(
        db,
        rfq_no,
        {line.rfq_line_no: str(line.recommended) for line in comp.lines},
        SERVICE,
        as_of=as_of,
        tenant=tenant,
    )
    autonomy.record_outcome(db, AWARD_DECISION, auto=True, ref=rfq_no)
    return result
