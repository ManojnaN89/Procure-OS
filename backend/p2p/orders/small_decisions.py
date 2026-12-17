"""Who decides an award, now that the buyer may decide small ones alone (owner, 12 Dec; limits in `small_decision_rule`).

A buyer's award that is not the recommended supplier, or takes a quote that arrives late, is judged here against the
company's limits. Inside them the buyer decides (with a reason, on the Manager's monthly review); late with stock cover
but beyond the buyer's days or value, Operations decides; anything else goes to the Manager. Some cases are the
Manager's whatever the limits: a must-have other than lateness waived, a related supplier, no stock cover so
production waits, and an award of the buyer's own request. A company with no rows keeps the old rule (a quote failing a
must-have goes to the Manager; a not recommended award is the buyer's with a reason).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas import small_decisions as sd
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.words import count
from p2p.platform import small_rules

if TYPE_CHECKING:
    from p2p.orders.quotes import LineComparison, Offer

Chosen = dict[int, list[tuple["Offer", Decimal]]]


@dataclass
class AwardCall:
    """What the limits say about one award."""

    kind: str  # recommended, other_supplier or late_quote
    decider: str  # buyer, operations or manager
    within: bool
    words: str  # why, for the screen and the proposal
    rule: small_rules.Rule | None
    extra: Decimal = Decimal(0)
    pct: Decimal = Decimal(0)
    award_value: Decimal = Decimal(0)
    recommended_total: Decimal = Decimal(0)
    pick_total: Decimal = Decimal(0)
    days_late: int = 0
    cover_days: Decimal | None = None
    always: list[str] = field(default_factory=list)  # the reasons that make it the Manager's whatever the limits

    @property
    def uses_limit(self) -> bool:
        """The buyer decides below the Manager: it is recorded for the monthly review."""
        return self.decider == sd.BUYER and self.rule is not None


def _value(offer: "Offer", qty: Decimal) -> Decimal:
    return round_money(qty * offer.net_price) if qty else offer.value


def _cost(offer: "Offer", qty: Decimal, line_qty: Decimal) -> Decimal:
    """What is compared, before GST (the price and the freight and packing), for the quantity taken."""
    whole = offer.landed - offer.tax
    if not qty or qty == line_qty or not line_qty:
        return whole
    return round_money(whole * qty / line_qty)


def reference(line: "LineComparison") -> "Offer | None":
    return next((o for o in line.offers if o.rank == 1), None) or next(
        (o for o in line.offers if o.supplier_code == line.recommended), None
    )


def stock_cover(db: Session, rfq_no: str, line: "LineComparison", today: date) -> Decimal | None:
    """Days the free stock of the item at the delivery place lasts at its recent use; None when it is not measured."""
    if not line.item_code:
        return None
    from p2p.formulas import kpis  # noqa: PLC0415
    from p2p.formulas.replenishment import USAGE_DAYS  # noqa: PLC0415
    from p2p.receiving.stock import stock_levels  # noqa: PLC0415
    from p2p.requests import replenishment  # noqa: PLC0415

    place = db.execute(text("select delivery_location from rfq where no = :n"), {"n": rfq_no}).scalar()
    if not place:
        return None
    used = replenishment.recent_usage(db, today, {str(place)}).get((line.item_code, str(place)))
    levels = stock_levels(db, location=str(place), item=line.item_code)
    if not levels:
        return None
    return kpis.cover_days(levels[0].free, used, USAGE_DAYS)


def _own_request(db: Session, rfq_no: str, line_nos: list[int], person: str | None) -> bool:
    """The deciding person asked for one of these lines themselves."""
    if not person:
        return False
    return bool(
        db.execute(
            text(
                "select 1 from rfq_line l join request r on r.no = coalesce(l.request_no, "
                "(select request_no from rfq where no = l.rfq_no)) where l.rfq_no = :n and l.line_no = any(:l) "
                "and r.requester = :p limit 1"
            ),
            {"n": rfq_no, "l": line_nos, "p": person},
        ).first()
    )


def _related(db: Session, suppliers: list[str]) -> bool:
    return bool(
        db.execute(
            text("select 1 from supplier_flag where cleared_at is null and supplier_code = any(:s) limit 1"),
            {"s": suppliers},
        ).first()
    )


def judge_award(
    db: Session, rfq_no: str, chosen: Chosen, by_line: "dict[int, LineComparison]", overridden: list[int],
    as_of: date, user_id: int | None,
) -> AwardCall | None:  # fmt: skip
    """The limits applied to an award, or None when the company has no rule that touches it (the old rule stands)."""
    rule_other = small_rules.in_force(db, "award_other", as_of)
    rule_late = small_rules.in_force(db, "late_quote", as_of)
    picked = [(line_no, o, q) for line_no, parts in chosen.items() for o, q in parts]
    failing = [(line_no, o) for line_no, o, _ in picked if not o.compliant]
    late_only = bool(failing) and all(all(f.startswith("delivers") for f in o.flags) for _, o in failing)
    if failing and not (late_only and rule_late):
        return None  # a must-have other than lateness, or no late-quote rule: the Manager, as before
    if not failing and not (overridden and rule_other):
        return None
    value = sum((_value(o, q) for _, o, q in picked), Decimal(0))
    always: list[str] = []
    suppliers = sorted({o.supplier_code for _, o, _ in picked})
    if _related(db, suppliers):
        always.append("a related supplier")
    person = org_code_of(db, user_id) if user_id is not None else None
    if _own_request(db, rfq_no, list(chosen), person):
        always.append("the buyer's own request")
    if failing:
        assert rule_late is not None
        days = max(o.late_by for _, o in failing)
        covers = [stock_cover(db, rfq_no, by_line[line_no], as_of) for line_no, _ in failing]
        cover = None if any(c is None for c in covers) else min(c for c in covers if c is not None)
        verdict = sd.late_quote(days, value, cover, rule_late.limits)
        if verdict.decider == sd.MANAGER:
            always.append("stock does not cover the delay, so production waits")
        words = f"{count(days, 'day')} late; " + (
            f"stock covers {cover:.1f} days" if cover is not None else "stock cover is not known"
        )
        decider = sd.MANAGER if always else verdict.decider
        return AwardCall("late_quote", decider, verdict.within and not always, words, rule_late, award_value=value,
                         days_late=days, cover_days=cover, always=always)  # fmt: skip
    assert rule_other is not None
    extra = Decimal(0)
    ref_total = Decimal(0)
    pick = Decimal(0)
    for line_no in overridden:
        line = by_line[line_no]
        ref = reference(line)
        mine = sum((_cost(o, q, line.qty) for o, q in chosen[line_no]), Decimal(0))
        pick += mine
        if ref is None:
            always.append("no recommended supplier to compare with")
            continue
        base = ref.landed - ref.tax
        ref_total += base
        extra += max(mine - base, Decimal(0))
    verdict = sd.award_other(extra, ref_total, value, rule_other.limits)
    decider = sd.MANAGER if always else verdict.decider
    return AwardCall("other_supplier", decider, verdict.within and not always, verdict.why, rule_other,
                     extra=verdict.extra or Decimal(0), pct=verdict.pct or Decimal(0), award_value=value,
                     recommended_total=ref_total, pick_total=pick, always=always)  # fmt: skip


def reasons(call: AwardCall) -> str:
    return "; ".join([*call.always, call.words] if call.always else [call.words])


def proposal_words(rfq_no: str, call: AwardCall, reason: str | None) -> str:
    who = "Operations" if call.decider == sd.OPERATIONS else "the Manager"
    return f"Select on {rfq_no}: {reasons(call)}. For {who} to decide. Reason: {reason}"


def facts_of(call: AwardCall) -> dict[str, Any]:
    """What the monthly review shows of a use."""
    return {
        "decision": call.kind,
        "days_late": call.days_late or None,
        "cover_days": None if call.cover_days is None else str(call.cover_days),
        "pct": str(call.pct) if call.kind == "other_supplier" else None,
        "words": call.words,
    }


def _rs(value: Decimal) -> str:
    """A round limit as people say it: ₹50,000."""
    return format_inr(value).replace("₹ ", "₹").removesuffix(".00")


def limit_words(call: AwardCall) -> str:
    rule = call.rule
    if rule is None:
        return ""
    lim = rule.limits
    if call.kind == "other_supplier":
        return (f"up to {lim['max_pct']:f}% and {_rs(lim['max_award'])}; "
                f"extra cost at most {_rs(lim['max_extra'])}")  # fmt: skip
    return f"up to {lim['buyer_max_days']:f} days late and {_rs(lim['buyer_max_value'])}, with stock cover"


def preview_of(call: AwardCall, pick: str, recommended: str) -> dict[str, Any]:
    """The award panel's figures: every number is the server's."""
    lim = call.rule.limits if call.rule else {}
    share: Decimal | None = None
    if call.kind == "other_supplier" and lim:
        share = max(
            call.pct * 100 / lim["max_pct"] if lim["max_pct"] else Decimal(0),
            call.extra * 100 / lim["max_extra"] if lim["max_extra"] else Decimal(0),
            call.award_value * 100 / lim["max_award"] if lim["max_award"] else Decimal(0),
        )
    elif lim:
        share = max(
            Decimal(call.days_late) * 100 / lim["buyer_max_days"] if lim["buyer_max_days"] else Decimal(0),
            call.award_value * 100 / lim["buyer_max_value"] if lim["buyer_max_value"] else Decimal(0),
        )
    return {
        "rule_in_force": True,
        "kind": call.kind,
        "decider": call.decider,
        "within": call.within,
        "words": call.words,
        "always": call.always,
        "limit": limit_words(call),
        "rule": call.rule.label if call.rule else None,
        "extra": str(call.extra),
        "pct": str(call.pct),
        "award_value": str(call.award_value),
        "recommended_total": str(call.recommended_total),
        "pick_total": str(call.pick_total),
        "days_late": call.days_late,
        "cover_days": None if call.cover_days is None else str(call.cover_days),
        "share": None if share is None else str(min(share, Decimal(100)).quantize(Decimal("1"))),
        "pick": pick,
        "recommended": recommended,
        "reason_required": True,
        "on_review": call.decider == sd.BUYER,
    }


# ---- a supplier's price rise -------------------------------------------------------------------------------------


@dataclass
class PriceCall:
    rule: small_rules.Rule
    verdict: sd.Verdict
    base: Decimal
    old: Decimal
    new: Decimal
    qty: Decimal
    line_before: Decimal
    line_after: Decimal
    line_rise: Decimal
    line_pct: Decimal
    order_pct: Decimal
    contract: bool
    always: list[str] = field(default_factory=list)  # the reasons that make it the Manager's whatever the size

    @property
    def decider(self) -> str:
        return self.verdict.decider


def _own_order_request(db: Session, po_no: str, person: str | None) -> bool:
    """The deciding person asked for something this order buys."""
    if not person:
        return False
    return bool(
        db.execute(
            text(
                "select 1 from request r join po_line_source s on s.request_no = r.no where s.po_no = :n "
                "and s.status <> 'cancelled' and r.requester = :p limit 1"
            ),
            {"n": po_no, "p": person},
        ).first()
    )


def judge_price(db: Session, change: dict[str, Any], on: date, user_id: int | None = None) -> PriceCall | None:
    """A supplier's price rise on one line against the company's limits, or None when there is no rule (the buyer
    decides any size, as before) or the change is not a rise. The rise counts from the first approved price, and the
    order's other risen lines count toward its total. A related supplier, or an order for the decider's own request,
    is the Manager's whatever the size."""
    from p2p.orders import approved_versions  # noqa: PLC0415

    rule = small_rules.in_force(db, "price_rise", on)
    if rule is None or change["kind"] != "price":
        return None
    new, old = Decimal(change["new_value"]), Decimal(change["old_value"])
    if new <= old:
        return None
    po_no, line_no = change["po_no"], int(change["po_line_no"])
    lines = [
        dict(r)
        for r in db.execute(
            text("select line_no, qty, unit_price, source from po_line where po_no = :n and status <> 'cancelled'"),
            {"n": po_no},
        ).mappings()
    ]
    mine = next(r for r in lines if r["line_no"] == line_no)
    base = Decimal(change["base_value"]) if change.get("base_value") else old
    qty = Decimal(mine["qty"])
    base_total = Decimal(0)
    rise_total = Decimal(0)
    for r in lines:
        first = approved_versions.base_price(db, po_no, int(r["line_no"]))
        was = first if first is not None else Decimal(r["unit_price"])
        now = new if r["line_no"] == line_no else Decimal(r["unit_price"])
        base_total += was * Decimal(r["qty"])
        rise_total += max(now - was, Decimal(0)) * Decimal(r["qty"])
    line_rise = round_money((new - base) * qty)
    line_pct = sd.pct_of(new - base, base)
    order_pct = sd.pct_of(rise_total, base_total)
    verdict = sd.price_rise(new - base, base, line_rise, rise_total, base_total, mine["source"] == "contract",
                            rule.limits)  # fmt: skip
    supplier = db.execute(text("select supplier_code from po where no = :n"), {"n": po_no}).scalar()
    always = ["a related supplier"] if _related(db, [str(supplier)]) else []
    if _own_order_request(db, po_no, org_code_of(db, user_id) if user_id is not None else None):
        always.append("an order for the decider's own request")
    if always:
        why = "; ".join([*always, verdict.why] if not verdict.within else always)
        verdict = sd.Verdict(sd.MANAGER, False, why, verdict.pct, verdict.extra)
    return PriceCall(rule, verdict, base, old, new, qty, round_money(old * qty), round_money(new * qty), line_rise,
                     line_pct, order_pct, mine["source"] == "contract", always)  # fmt: skip


def price_preview(call: PriceCall) -> dict[str, Any]:
    lim = call.rule.limits
    share = max(
        call.line_pct * 100 / lim["max_pct"] if lim["max_pct"] else Decimal(0),
        call.line_rise * 100 / lim["max_line"] if lim["max_line"] else Decimal(0),
        call.order_pct * 100 / lim["max_order_pct"] if lim["max_order_pct"] else Decimal(0),
    )
    return {
        "rule": call.rule.label,
        "decider": call.decider,
        "within": call.verdict.within,
        "words": call.verdict.why,
        "old_price": str(call.old),
        "new_price": str(call.new),
        "line_before": str(call.line_before),
        "line_after": str(call.line_after),
        "rise": str(call.line_rise),
        "rise_pct": str(call.line_pct),
        "order_pct": str(call.order_pct),
        "contract": call.contract,
        "limit": f"up to {lim['max_pct']:f}% and {_rs(lim['max_line'])} a line, {lim['max_order_pct']:f}% on the order",
        "order_limit_pct": str(lim["max_order_pct"]),
        "share": str(min(share, Decimal(100)).quantize(Decimal("1"))),
    }


# ---- the split check ---------------------------------------------------------------------------------------------


def split_judged(db: Session, po: dict[str, Any], value: Decimal, on: date) -> tuple[Decimal, list[str], str | None]:
    """The value an order's approval tier is judged on: its own, plus what earlier orders to the same supplier in the
    window took of the same items, whatever their line order or category (a purchase split into small orders must not
    slip under the tier). Also the orders added up and the rule's version. With no rule in force the order's own value
    stands."""
    rule = small_rules.in_force(db, "po_split", on)
    if rule is None:
        return value, [], None
    days = int(rule.limits["window_days"])
    rows = db.execute(
        text(
            "select p.no, sum(l.taxable) as taxable from po p join po_line l on l.po_no = p.no "
            "where p.supplier_code = :s and p.no <> :n and p.status not in ('cancelled', 'rejected') "
            "and l.status <> 'cancelled' and (p.created_at at time zone 'Asia/Kolkata')::date between :a and :b "
            "and l.item_code in (select item_code from po_line where po_no = :n and item_code is not null "
            "and status <> 'cancelled') group by p.no order by p.no"
        ),
        {"s": po["supplier_code"], "n": po["no"], "a": on - timedelta(days=days), "b": on},
    ).all()
    judged = sd.split_value(value, [Decimal(r[1]) for r in rows])
    return judged, [str(r[0]) for r in rows], rule.label
