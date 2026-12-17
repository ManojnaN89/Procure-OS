"""The award of a whole RFQ as one plan (owner, 14 Dec): the comparison's offers, walk-aways and quote conditions made
into the formula's inputs (`formulas/selection.py` `plan_award`), the plan written back as each line's recommendation,
the figures for the screen, and the two checks an award must pass: a price above its walk-away, and a supplier's
minimum order value or all-or-none condition.

No database here: `orders/quotes.py` hands over what it has read. The walk-aways come from the Negotiation tab's
figures (`sourcing/award_walk_away.py`).
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from p2p.formulas import selection as sel
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.words import count

if TYPE_CHECKING:
    from p2p.orders.quotes import LineComparison, Offer

D = Decimal
Inputs = Mapping[int, tuple[Decimal, list[sel.SplitOffer]]]  # line to (quantity, the offers that count)


def open_lines(lines: Sequence["LineComparison"]) -> list["LineComparison"]:
    """The lines the plan decides: not awarded, not on a supplier share rule."""
    return [x for x in lines if not x.awarded and not x.supplier_allocation]


def items_of(
    lines: Sequence["LineComparison"], inputs: Inputs, walk: Mapping[int, Decimal], *, weighted: bool = False
) -> list[sel.PlanItem]:
    """The plan's items. For the weighted rule each carries the marks the comparison gave its offers."""
    return [
        sel.PlanItem(x.rfq_line_no, x.name or f"line {x.rfq_line_no}", inputs[x.rfq_line_no][0], tuple(inputs[x.rfq_line_no][1]),
                     walk.get(x.rfq_line_no), _marks(x) if weighted else ())
        for x in lines
    ]  # fmt: skip


def _marks(line: "LineComparison") -> tuple[sel.OfferMarks, ...]:
    """The weighted rule's marks of the line's scored offers, in its order (rank 0 is the best)."""
    scored = [o for o in line.offers if o.score_parts is not None and o.rank is not None]
    return tuple(
        sel.OfferMarks(
            o.supplier_code, i, o.score_parts["delivery"], o.score_parts["quality"], o.score_parts["payment_terms"]
        )
        for i, o in enumerate(sorted(scored, key=lambda o: o.rank or 0))  # fmt: skip
        if o.score_parts is not None
    )


def terms_of(quote_rows: Sequence[Mapping[str, Any]], charges: Mapping[str, Decimal]) -> dict[str, sel.SupplierTerms]:
    """Each quote's conditions and its charges counted once. `charges` is what the comparison already worked out for
    the quote: its freight shared over its lines, with the GST on each share at that line's own rate when GST is
    counted (no input credit)."""
    return {
        q["supplier_code"]: sel.SupplierTerms(
            q["supplier_code"],
            charges[q["supplier_code"]],
            q.get("min_order_value"),
            bool(q.get("all_or_none")),
            q["supplier_name"],
        )
        for q in quote_rows
    }  # fmt: skip


def _legacy(lines: Sequence["LineComparison"]) -> dict[int, list[tuple[str, Decimal]]]:
    """What the line-by-line recommendations give: a supplier for the whole line, or the recommended split."""
    out: dict[int, list[tuple[str, Decimal]]] = {}
    for x in lines:
        if x.split is not None and x.split_recommended:
            out[x.rfq_line_no] = [(p.supplier_code, p.qty) for p in x.split.parts]
        elif x.recommended:
            out[x.rfq_line_no] = [(x.recommended, x.qty)]
    return out


def apply(
    lines: Sequence["LineComparison"], plans: sel.AwardPlans, items: Sequence[sel.PlanItem],
    terms: Mapping[str, sel.SupplierTerms], already: set[str], rule: sel.SelectionRule,
) -> bool:  # fmt: skip
    """Write the recommended plan into the lines unless the line-by-line recommendations are the same plan (at the same
    cost, which keeps the rule's tie-break; for the weighted rule, giving each supplier the same items). True when the
    lines were changed."""
    best = plans.recommended
    if best is None:
        return False
    own = sel.evaluate(items, terms, _legacy(lines), max_suppliers=rule.max_suppliers, already=already)
    if own is not None and (
        own.assignment == best.assignment if rule.method == "weighted" else own.total == best.total
    ):
        return False
    names = {code: t.name for code, t in terms.items()}
    for x in lines:
        given = best.of_item(x.rfq_line_no)
        before = {x.recommended} if x.recommended else {p.supplier_code for p in x.split.parts} if x.split else set()
        if len(given) == 1:
            x.recommended, x.split = given[0][0], None
            note = f"all to {names.get(x.recommended, x.recommended)}"
        else:
            note = " and ".join(f"{names.get(c, c)} {format_qty(q)}" for c, q in given)
            x.recommended = None
            x.split = sel.SplitPlan(
                tuple(sel.Part(c, q, _goods(items, x.rfq_line_no, c, q), D(0)) for c, q in given),
                None, D(0), True, rule.split_min_saving_pct, None, note,
            )  # fmt: skip
        if {c for c, _ in given} != before:
            x.why = f"{x.why}; for the whole RFQ, with freight counted once for each supplier: {note}"
    return True


def _goods(items: Sequence[sel.PlanItem], key: int, code: str, qty: Decimal) -> Decimal:
    item = next(i for i in items if i.key == key)
    return next(o for o in item.offers if o.supplier_code == code).goods(qty)


# ---- for the screen --------------------------------------------------------------------------------------------


def _plan_json(plan: sel.AwardPlan | None, names: Mapping[str, str]) -> dict[str, Any] | None:
    if plan is None:
        return None
    return {
        "total": str(plan.total),
        "score": str(plan.score) if plan.score is not None else None,  # the weighted rule's, 0 to 100
        "orders": plan.orders,
        "suppliers": [
            {
                "code": code,
                "name": names.get(code, code),
                "goods": str(sum((p.goods for p in plan.parts if p.supplier_code == code), D(0))),
                "charges": str(charges),
                "total": str(plan.of_supplier(code)),
                "items": [
                    {"line": p.item, "qty": format_qty(p.qty), "value": str(p.value)}
                    for p in plan.parts if p.supplier_code == code  # fmt: skip
                ],
            }
            for code, charges in plan.fixed
        ],
        "lines": {str(p.item): [{"supplier": c, "qty": format_qty(q)} for c, q in plan.of_item(p.item)] for p in plan.parts},
    }  # fmt: skip


def as_json(
    plans: sel.AwardPlans, names: Mapping[str, str], rule: sel.SelectionRule, *, applied: bool
) -> dict[str, Any]:
    """The plan as the comparison's API gives it; every figure is the server's."""
    return {
        "method": rule.method,
        "reason": plans.reason,
        "recommended": _plan_json(plans.recommended, names),
        "single": _plan_json(plans.single, names),
        "mix": _plan_json(plans.mix, names),
        "cheapest_per_item": _plan_json(plans.cheapest, names),
        "uncovered": list(plans.uncovered),
        "mix_saving": str(plans.saving),
        "mix_saving_pct": str(plans.saving_pct),
        "min_saving_pct": str(rule.split_min_saving_pct),
        "max_suppliers": rule.max_suppliers,
        "applied": applied,  # the lines' recommendations were changed to the plan
    }


# ---- what an award may not do ----------------------------------------------------------------------------------


def above_walk_away(
    line: "LineComparison", parts: Sequence[tuple[str, Decimal]], walk: Mapping[int, Decimal]
) -> list[str]:
    """The chosen prices above the line's walk-away (the quoted price a unit, before freight and GST), in words."""
    limit = walk.get(line.rfq_line_no)
    if limit is None:
        return []
    offers = {o.supplier_code: o for o in line.offers}
    return [
        f"line {line.rfq_line_no}: {offers[c].supplier_name} {format_inr(offers[c].net_price)} is above the walk-away "
        f"{format_inr(limit)}"
        for c, _ in parts
        if c in offers and offers[c].net_price > limit
    ]


def condition_breaks(
    lines: Mapping[int, "LineComparison"], chosen: Mapping[int, Sequence[tuple["Offer", Decimal]]],
    terms: Mapping[str, sel.SupplierTerms],
) -> list[str]:  # fmt: skip
    """A supplier's minimum order value or all-or-none condition broken by this award, counting what it already holds
    on the same RFQ."""
    words: list[str] = []
    for code in sorted({o.supplier_code for picked in chosen.values() for o, _ in picked}):
        t = terms.get(code)
        if t is None or (t.min_order_value is None and not t.all_or_none):
            continue
        taken: dict[int, Decimal] = {}
        quoted: dict[int, Decimal] = {}
        value = D(0)
        for no, line in lines.items():
            offer = next((o for o in line.offers if o.supplier_code == code), None)
            if offer is None or not (offer.compliant and offer.counts):
                continue  # only the offers the plan counts are what a supplier quoted
            quoted[no] = offer.qty_offered if offer.qty_offered is not None else line.qty
            qty = sum((q for s, q in line.awarded_parts if s == code), D(0)) + sum(
                (q for o, q in chosen.get(no, ()) if o.supplier_code == code), D(0)
            )
            if qty:
                taken[no] = qty
                value += round_money(qty * offer.net_price)
        words += sel.condition_breaks(t, quoted, taken, value)
    return words


def refusal(breaks: Sequence[str]) -> str:
    return f"The award breaks {count(len(breaks), 'condition')} of the quotes: " + "; ".join(breaks)
