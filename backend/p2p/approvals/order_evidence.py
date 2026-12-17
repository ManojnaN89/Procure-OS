"""What the chosen quote and the order ask an approver to accept."""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_inr
from p2p.formulas.words import count


def quote_risks(offers: list[dict[str, Any]], chosen_quote: str, *, split: bool = False) -> list[str]:
    chosen = next((offer for offer in offers if offer["quote"] == chosen_quote), None)
    if chosen is None:
        return []
    risks = [f"Must-have not met · {reason}" for reason in chosen["dropped"]]
    delivery = chosen["delivery"]
    if "after need-by" in delivery or delivery == "Delivery date unquoted":
        risks.append(delivery)
    alternatives = [
        offer
        for offer in offers
        if offer is not chosen and not offer["partial"] and not offer["dropped"] and offer["rank"] is not None
    ]
    # A split or partial quote does not cover the same quantity as a full-line alternative.
    if alternatives and not split and not chosen["partial"]:
        next_offer = min(alternatives, key=lambda offer: Decimal(offer["cost"]))
        extra = Decimal(chosen["cost"]) - Decimal(next_offer["cost"])
        if extra > 0:
            risks.append(f"{format_inr(extra).removesuffix('.00')} dearer than {next_offer['name']} for the full line")
    return list(dict.fromkeys([*risks, *chosen["risks"]]))


def award_risks(db: Session, awards: list[dict[str, Any]], order: dict[str, Any]) -> list[dict[str, Any]]:
    if not awards:
        return []
    payment_code = order["payment_terms_code"]
    selected = {
        (no, line): (split, code, name or code, order_name or payment_code)
        for no, line, split, code, name, order_name in db.execute(
            text("""
                select distinct on (q.no, a.rfq_line_no)
                    q.no, a.rfq_line_no, a.split, q.payment_terms_code, quoted.name, ordered.name
                from award a join quote q on q.no = a.quote_no
                left join payment_terms quoted on quoted.code = q.payment_terms_code
                left join payment_terms ordered on ordered.code = :payment
                where q.no = any(:quotes) and a.status = 'final' and a.at <= :created
                order by q.no, a.rfq_line_no, a.id desc
                """),
            {
                "payment": payment_code,
                "quotes": [award["quote_no"] for award in awards],
                "created": order["created_at"],
            },
        )
    }
    result = []
    for award in awards:
        explanation = award["explanation"] or {}
        split, quoted, quote_term, order_term = selected.get(
            (award["quote_no"], award["line_no"]), (True, None, None, None)
        )
        risks = quote_risks(explanation.get("offers", []), award["quote_no"], split=split)
        if quoted and quoted != payment_code:
            risks.append(
                f"Payment terms differ from the quote ({quote_term} quoted, {order_term or 'none'} on the order)"
            )
        result.append({**award, "approval_risks": risks})
    return result


def delivery_risks(lines: list[dict[str, Any]]) -> list[str]:
    risks = []
    for line in lines:
        promised, needed = line["promised_date"], line["need_by"]
        if line["status"] != "cancelled" and promised and needed and promised > needed:
            risks.append(
                f"{line['description']} · Order promises delivery {count((promised - needed).days, 'day')} after need-by"
            )
    return risks
