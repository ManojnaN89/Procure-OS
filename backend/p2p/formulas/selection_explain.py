"""Explain the selection already made by the ranking and eligibility rules."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import NotRequired, TypedDict

from p2p.formulas import selection as sel
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.words import count


@dataclass(frozen=True)
class QuoteFacts:
    candidate: sel.Candidate
    name: str
    quote: str
    gst: Decimal
    landed: Decimal
    net_price: Decimal
    payment: str
    payment_days: int
    status: str
    rank: int | None = None
    parts: dict[str, Decimal] | None = None
    on_time: str | None = None
    accepted: str | None = None
    partial: bool = False
    dropped: tuple[str, ...] = ()
    document_flags: tuple[str, ...] = ()
    price_questions: tuple[str, ...] = ()


class QuoteComparison(TypedDict):
    supplier_code: str
    name: str
    quote: str
    rank: int | None
    cost: str
    landed: str
    gst: str
    gst_credit: str
    delivery: str
    vendor_score: str | None
    on_time: str | None
    accepted: str | None
    payment: str
    status: str
    score: str | None
    partial: bool
    recommended: bool
    risks: list[str]
    dropped: list[str]
    checks: NotRequired[list[dict[str, str | bool]]]


class Explanation(TypedDict):
    rule: str
    method: str
    input_credit: bool
    as_of: str
    need_by: str | None
    recommended: list[str]
    reasons: list[str]
    trade_offs: list[str]
    offers: list[QuoteComparison]


def _amount(value: Decimal) -> str:
    return format_inr(round_money(value)).removesuffix(".00")


def _delivery(offer: QuoteFacts, on: date, need_by: date | None) -> str:
    days = offer.candidate.delivery_days
    if days is None:
        return "Delivery date unquoted"
    if need_by is None:
        return f"Delivers in {count(days, 'day')} · no need-by date"
    delta = (on + timedelta(days=days) - need_by).days
    if not delta:
        return "Delivers on need-by date"
    return f"Delivers {count(abs(delta), 'day')} {'after' if delta > 0 else 'before'} need-by"


def _premium(price: Decimal, reference: Decimal | None, label: str) -> list[str]:
    if reference is None:
        return []
    gap = round_money(price - reference)
    return [f"{_amount(gap)} per unit above {label} ({_amount(reference)})"] if gap > 0 else []


def _weighted_reasons(winner: QuoteFacts, runner: QuoteFacts, rule: sel.SelectionRule) -> list[str]:
    """Positive contributions to the winner's margin, using the actual weighted score inputs."""
    weights = rule.weights
    factors = (
        ("price", weights.price, "Lower total cost"),
        (
            "delivery",
            weights.delivery,
            "Stronger delivery history"
            if winner.on_time is None
            else f"Stronger delivery history · {format_qty(winner.on_time)}% on time",
        ),
        (
            "quality",
            weights.quality,
            "Stronger quality history"
            if winner.accepted is None
            else f"Stronger quality history · {format_qty(winner.accepted)}% accepted",
        ),
        ("payment_terms", weights.payment_terms, f"Longer payment terms · {count(winner.payment_days, 'day')}"),
    )
    advantages = [
        (weight * ((winner.parts or {}).get(key, Decimal(0)) - (runner.parts or {}).get(key, Decimal(0))), label)
        for key, weight, label in factors
    ]
    return [label for margin, label in sorted(advantages, key=lambda item: -item[0]) if margin > 0]


def _reasons(winner: QuoteFacts, runner: QuoteFacts | None, rule: sel.SelectionRule, delivery: str) -> list[str]:
    a = winner.candidate
    if runner is None:
        lead = "Only eligible full-quantity quote"
        factors = [f"Total cost · {_amount(a.cost)}"]
    elif rule.method == "weighted":
        tied = a.score == runner.candidate.score
        lead = f"{'Joint top' if tied else 'Top'} weighted score · {a.score}/100"
        factors = [] if tied else _weighted_reasons(winner, runner, rule)
    else:
        gap = runner.candidate.cost - a.cost
        lead = (
            f"Lowest total cost · {_amount(gap)} below next"
            if gap > 0
            else f"Joint lowest total cost · {_amount(a.cost)}"
        )
        factors = []
    if runner and (tie := sel.tie_reason([a, runner.candidate], rule)):
        factors.insert(0, "Tie-break · " + tie.split("decided by ", 1)[1])
    supporting = [delivery] if a.delivery_days is not None else []
    record = (
        f"{format_qty(winner.on_time)}% on time"
        if winner.on_time is not None
        else f"{format_qty(winner.accepted)}% accepted"
        if winner.accepted is not None
        else None
    )
    if record:
        supporting.append(f"{record} across recorded receipts")
        factors = [factor.removesuffix(f" · {record}") for factor in factors]  # the figure is shown once
    return [lead, *supporting, *factors][:4]


def _checks(offer: QuoteFacts, last_paid: Decimal | None) -> list[dict[str, str | bool]]:
    checks: list[dict[str, str | bool]] = [
        {"pass": False, "text": label} for label in (*offer.dropped, *offer.document_flags)
    ]
    if offer.status == "active" and not offer.document_flags:
        checks.append({"pass": True, "text": "Supplier active, required documents valid"})
    if offer.price_questions:
        checks.extend({"pass": False, "text": f"Price {label}"} for label in offer.price_questions)
    elif last_paid is not None:
        checks.append(
            {"pass": True, "text": f"Quoted {_amount(offer.net_price)} per unit, last paid {_amount(last_paid)}"}
        )
    return checks


def _trade_off(winner: QuoteFacts, other: QuoteFacts, delivery: str, label: str) -> str:
    gap = other.candidate.cost - winner.candidate.cost
    price = f"{_amount(abs(gap))} {'cheaper' if gap < 0 else 'more'}" if gap else "Same total cost"
    facts = [price, delivery]
    if other.dropped:
        facts.extend(other.dropped)
    else:
        if other.payment_days != winner.payment_days:
            facts.append(other.payment)
        if other.candidate.score is not None:
            facts.append(f"Weighted score {other.candidate.score}/100")
    return f"{label} · {other.name} ({other.quote}) · " + " · ".join(facts)


def explain(
    offers: Sequence[QuoteFacts],
    rule: sel.SelectionRule,
    *,
    as_of: date,
    need_by: date | None,
    input_credit: bool,
    recommended: Sequence[str],
    decision: str,
    last_paid: Decimal | None = None,
    market: Decimal | None = None,
) -> Explanation:
    """Use the ranked offers in their existing order. Supplemental price evidence never affects ranking."""
    delivery = {o.quote: _delivery(o, as_of, need_by) for o in offers}
    eligible = [o for o in offers if not o.partial and not o.dropped and o.rank is not None]
    winner = next((o for o in eligible if list(recommended) == [o.candidate.supplier_code]), None)
    reasons, trade_offs = [decision], []
    if winner is not None:
        runner = next((o for o in eligible if o is not winner), None)
        reasons = _reasons(winner, runner, rule, delivery[winner.quote])
        if runner is not None:
            trade_offs.append(_trade_off(winner, runner, delivery[runner.quote], "Next eligible"))
        cheapest = min(eligible, key=lambda o: o.candidate.cost)
        if cheapest is not runner and cheapest.candidate.cost < winner.candidate.cost:
            trade_offs.append(_trade_off(winner, cheapest, delivery[cheapest.quote], "Lowest-cost eligible"))
        cheaper = min(
            (o for o in offers if o.dropped and not o.partial and o.candidate.cost < winner.candidate.cost),
            key=lambda o: o.candidate.cost,
            default=None,
        )
        if cheaper is not None:
            trade_offs.append(_trade_off(winner, cheaper, delivery[cheaper.quote], "Dropped"))
    return {
        "rule": rule.label,
        "method": rule.method,
        "input_credit": input_credit,
        "as_of": as_of.isoformat(),
        "need_by": need_by.isoformat() if need_by else None,
        "recommended": list(recommended),
        "reasons": reasons,
        "trade_offs": trade_offs,
        "offers": [
            {
                "supplier_code": o.candidate.supplier_code,
                "name": o.name,
                "quote": o.quote,
                "rank": o.rank,
                "cost": str(o.candidate.cost),
                "landed": str(o.landed),
                "gst": str(o.gst),
                "gst_credit": "No GST charged"
                if not o.gst
                else ("Input credit applied" if input_credit else "GST included in cost"),
                "delivery": delivery[o.quote],
                "vendor_score": str(o.candidate.vendor_score) if o.status == "active" else None,
                "on_time": o.on_time,
                "accepted": o.accepted,
                "payment": o.payment,
                "status": o.status,
                "score": str(o.candidate.score) if o.candidate.score is not None else None,
                "partial": o.partial,
                "recommended": o.candidate.supplier_code in recommended,
                "risks": [
                    *o.document_flags,
                    *(f"Price {flag}" for flag in o.price_questions),
                    *_premium(o.net_price, last_paid, "last paid"),
                    *_premium(o.net_price, market, "market benchmark"),
                ],
                "dropped": list(o.dropped),
                "checks": _checks(o, last_paid),
            }
            for o in offers
        ],
    }


# ---- why one supplier is recommended for the whole RFQ (the short bullets above the factor table) ------------------


@dataclass(frozen=True)
class SupplierFacts:
    """What a supplier's quote as a whole offers, for the bullets: its delivered total, credit, record and must-haves."""

    name: str
    total: Decimal
    credit_days: int | None
    on_time_pct: Decimal | None
    deliveries: int  # receipts judged in the last 12 months
    delivery_date: date | None  # when its last item is promised
    must_met: int
    must_total: int


def _rs(value: Decimal) -> str:
    return format_inr(round_money(value)).replace("₹ ", "₹").removesuffix(".00")


def _day(value: date) -> str:
    return f"{value.day} {value:%b}"


def _cost_bullet(winner: SupplierFacts, others: Sequence[SupplierFacts]) -> str:
    if not others:
        return "The only quote that meets every must-have"
    gap = min(o.total for o in others) - winner.total
    if gap > 0:
        return f"Lowest delivered cost: {_rs(gap)} below the next"
    if gap == 0:
        return "Joint lowest delivered cost"
    lowest = min(others, key=lambda o: o.total)
    return f"Delivered cost {_rs(-gap)} above the lowest ({lowest.name}), outweighed by the other factors"


def why_bullets(winner: SupplierFacts, others: Sequence[SupplierFacts]) -> list[str]:
    """Three or four short facts that decided the recommendation, from the quotes (no model): cost against the others,
    the delivery record, credit or delivery date where the winner leads, and the must-haves. `others` are the other
    suppliers that qualify."""
    bullets = [_cost_bullet(winner, others)]
    if winner.on_time_pct is not None and winner.deliveries > 0:
        bullets.append(
            f"On time {format_qty(winner.on_time_pct)}% over {count(winner.deliveries, 'delivery', 'deliveries')}"
        )
    elif winner.deliveries == 0:
        bullets.append("New supplier: no delivery record yet")
    leads = []
    if winner.credit_days and others and all(winner.credit_days > (o.credit_days or 0) for o in others):
        leads.append(f"Longest credit: {count(winner.credit_days, 'day')}")
    if (
        winner.delivery_date
        and others
        and all(o.delivery_date and winner.delivery_date < o.delivery_date for o in others)
    ):
        leads.append(f"Earliest delivery: {_day(winner.delivery_date)}")
    must = (
        [f"All {winner.must_total} must-haves met"]
        if winner.must_total and winner.must_met == winner.must_total
        else []
    )
    return [*bullets, *leads[: max(0, 4 - len(bullets) - len(must))], *must]
