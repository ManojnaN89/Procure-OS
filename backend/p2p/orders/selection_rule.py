"""The supplier selection rule in force: how quotes are compared (total cost or a weighted score), the weights, the
tie-break order and whether GST input credit is claimed. One row of `supplier_selection_rule` per version; a change
closes the version in force and adds the next, so every selection can be repeated against the version it used."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import selection as sel
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count
from p2p.invoices import price_measures
from p2p.platform import audit
from p2p.platform.read_memo import remembered
from p2p.platform.sod import Actor

if TYPE_CHECKING:
    from p2p.orders.quotes import Comparison, Offer, ScreenExplanation


class SelectionRuleError(Exception):
    pass


def _in_force(db: Session, as_of: date) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(
                "select * from supplier_selection_rule where effective_from <= :d "
                "and (effective_to is null or effective_to >= :d) order by version desc limit 1"
            ),
            {"d": as_of},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _rule(row: dict[str, Any]) -> sel.SelectionRule:
    return sel.SelectionRule(
        version=int(row["version"]),
        method=str(row["method"]),
        weights=sel.Weights(
            Decimal(row["weight_price"]),
            Decimal(row["weight_delivery"]),
            Decimal(row["weight_quality"]),
            Decimal(row["weight_payment_terms"]),
        ),
        tie_break=tuple(t for t in str(row["tie_break"]).split(",") if t),
        input_credit=bool(row["input_credit"]),
        effective_from=row["effective_from"],
        split_min_saving_pct=Decimal(row["split_min_saving_pct"]),
        max_suppliers=int(row["max_suppliers"]),
    )


@remembered
def rule_for(db: Session, as_of: date) -> sel.SelectionRule:
    row = _in_force(db, as_of)
    if row is None:
        raise SelectionRuleError(f"no supplier selection rule is in force on {as_of}")
    return _rule(row)


def _quote_words(
    offer: Offer, facts: dict[str, Any], runner: Offer | None, other: dict[str, Any], *,
    input_credit: bool, need_by: date | None, validity: date | None, as_of: date,
) -> list[str]:  # fmt: skip
    landed = f"{format_inr(offer.landed)} landed, including {format_inr(offer.charges)} freight and packing"
    cost = f"{format_inr(offer.cost)} after {format_inr(offer.tax)} GST credit" if input_credit and offer.tax else None
    comparison = f"vs {format_inr(runner.cost)} from {runner.supplier_name}" if runner else None
    delivery = None
    if offer.delivery_date:
        delivery = f"Delivery {offer.delivery_date:%d %b %Y}"
        if need_by:
            delivery += f" ({sel.delivery_comparison(offer.delivery_date, need_by, 'need-by')})"
    remaining = (validity - as_of).days if validity else 0
    valid = f"Valid until {validity:%d %b %Y} ({count(remaining, 'day')} left)" if validity else None

    def compared(value: Any, reference: Any, label: str, unit: str) -> str | None:
        if value is None:
            return None
        against = (
            f" vs {count(reference, unit)} from {runner.supplier_name}" if runner and reference is not None else ""
        )
        return f"{count(value, unit)} {label}{against}"

    payment = compared(facts.get("credit_days"), other.get("credit_days"), "credit", "day")
    warranty = compared(facts.get("warranty_months"), other.get("warranty_months"), "warranty", "month")
    on_time, score = facts.get("on_time"), facts.get("vendor_score")
    history = f"{format_qty(on_time)}% of recorded receipts on time" if on_time is not None else None
    if history and runner and other.get("on_time") is not None:
        history += f" vs {format_qty(other['on_time'])}% from {runner.supplier_name}"
    if history is None and score is not None:
        history = f"Supplier score {format_qty(score)}/100"
        if runner and other.get("vendor_score") is not None:
            history += f" vs {format_qty(other['vendor_score'])}/100 from {runner.supplier_name}"
    return [
        " · ".join(part for part in group if part)
        for group in (
            (landed, cost, comparison),
            (delivery, valid),
            (payment, warranty),
            (history,),
            ("Meets must-haves",),
        )
        if any(group)
    ]


def _candidate(offer: Offer, facts: dict[str, Any]) -> sel.Candidate:
    return sel.Candidate(
        offer.supplier_code, offer.cost, offer.delivery_days, Decimal(facts.get("vendor_score") or 0), offer.score
    )


def shown_explanations(db: Session, comparison: Comparison) -> dict[int, dict[str, Any]]:
    """Add comparisons for the screen's existing recommendations, without reranking any quote."""
    validity = {row["quote_no"]: row["valid_until"] for row in comparison.suppliers}
    lines = {}
    for line in comparison.lines:
        evidence = line.explanation
        if not evidence or not line.offers:
            continue
        as_of = date.fromisoformat(evidence["as_of"])
        rule = rule_for(db, as_of)
        trial = cast("ScreenExplanation", evidence).get("trial", {}).get("offers", {})
        facts = {row["quote"]: {**row, **trial.get(row["quote"], {})} for row in evidence["offers"]}
        ranked = sorted(
            (offer for offer in line.offers if offer.rank is not None and offer.counts), key=lambda o: o.rank or 0
        )
        winner = next((o for o in ranked if o.supplier_code == line.recommended), None)
        standard = price_measures.standard_for(db, line.item_code, line.uom, as_of)
        split = (
            {part.supplier_code: part.qty for part in line.split.parts} if line.split and line.split_recommended else {}
        )
        if line.supplier_allocation and line.supplier_allocation["status"] == "ready":
            split = {part["supplier_code"]: part["qty"] for part in line.supplier_allocation["parts"]}
        offers = {}
        for offer in line.offers:
            own = facts[offer.quote_no]
            other = next((o for o in ranked if o is not offer), None)
            why, why_not = [], list(own["dropped"])
            if offer.supplier_code in evidence["recommended"] and not why_not:
                why = _quote_words(offer, own, other, facts[other.quote_no] if other else {},
                                   input_credit=evidence["input_credit"], need_by=line.need_by,
                                   validity=validity.get(offer.quote_no), as_of=as_of)  # fmt: skip
            elif offer.partial:
                why_not.append(
                    f"Offers {format_qty(offer.qty_offered)} of {format_qty(line.qty)} {line.uom or ''}".rstrip()
                )
            elif winner and offer.rank is not None and not why_not:
                reason = sel.lower_rank_reason(_candidate(winner, facts[winner.quote_no]), _candidate(offer, own), rule)
                if reason:
                    why_not.append(reason)
            qty = split.get(offer.supplier_code, offer.qty_offered or line.qty)
            variance = standard.compare(qty, offer.net_price) if standard and qty else None
            offers[offer.quote_no] = {"why": why, "why_not": why_not, "ppv": variance,
                                      "ppv_qty": str(qty) if qty != line.qty else None}  # fmt: skip
        lines[line.rfq_line_no] = offers
    return lines


def save_rule(
    db: Session,
    actor: Actor,
    *,
    effective_from: date,
    method: str | None = None,
    weights: sel.Weights | None = None,
    tie_break: tuple[str, ...] | None = None,
    input_credit: bool | None = None,
    split_min_saving_pct: Decimal | None = None,
    max_suppliers: int | None = None,
    note: str | None = None,
    apply: bool = True,
) -> int:
    """Make the next version from a date; what is not given is kept from the version in force. Returns the version.
    With apply False it only checks the change."""
    current_row = _in_force(db, effective_from)
    if current_row is None:
        raise SelectionRuleError("the company has no supplier selection rule to change")
    current = _rule(current_row)
    new = sel.SelectionRule(
        version=int(db.execute(text("select coalesce(max(version), 0) + 1 from supplier_selection_rule")).scalar_one()),
        method=method or current.method,
        weights=weights or current.weights,
        tie_break=current.tie_break if tie_break is None else tie_break,
        input_credit=current.input_credit if input_credit is None else input_credit,
        effective_from=effective_from,
        split_min_saving_pct=current.split_min_saving_pct if split_min_saving_pct is None else split_min_saving_pct,
        max_suppliers=current.max_suppliers if max_suppliers is None else max_suppliers,
    )
    problems = sel.check_rule(new.method, new.weights, new.tie_break, new.split_min_saving_pct, new.max_suppliers)
    if problems:
        raise SelectionRuleError("; ".join(problems))
    if not apply:
        return new.version
    db.execute(
        text("update supplier_selection_rule set effective_to = :t where id = :i"),
        {"t": effective_from - timedelta(days=1), "i": current_row["id"]},
    )
    w = new.weights
    db.execute(
        text(
            "insert into supplier_selection_rule (version, effective_from, method, weight_price, weight_delivery, "
            "weight_quality, weight_payment_terms, tie_break, input_credit, split_min_saving_pct, max_suppliers, "
            "note, created_by) values (:v, :f, :m, :wp, :wd, :wq, :wt, :tb, :ic, :sp, :ms, :n, :by)"
        ),
        {
            "v": new.version,
            "f": effective_from,
            "m": new.method,
            "wp": w.price,
            "wd": w.delivery,
            "wq": w.quality,
            "wt": w.payment_terms,
            "tb": ",".join(new.tie_break),
            "ic": new.input_credit,
            "sp": new.split_min_saving_pct,
            "ms": new.max_suppliers,
            "n": note,
            "by": f"{actor.kind}:{actor.id}",
        },
    )
    audit.record(
        db,
        actor,
        "supplier_selection.change",
        "supplier_selection_rule",
        f"v{new.version}",
        before=asdict(current),
        after={**asdict(new), "effective_from": effective_from},
        reason=note,
        rule_version=new.label,
    )
    db.commit()
    return new.version
