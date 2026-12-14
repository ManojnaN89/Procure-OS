"""Delivery and payment terms a supplier changes in a negotiation round (owner, 14 Dec).

A revise may carry new delivery days and/or payment days beside its prices. Delivery days belong to the offered items
(`quote_line.delivery_days`); payment days are one of the company's payment terms (`quote.payment_terms_code`, the one
net-credit term of that many days). A supplier's change is held for the buyer: nothing enters the comparison until the
buyer accepts it (sourcing/negotiation_review.py). Here only the reading: what changed against the quote.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


class TermsError(ValueError):
    """The terms a supplier asked for cannot be read as one of the company's."""


@dataclass(frozen=True)
class Terms:
    delivery_days: int | None  # for every offered item; None: unchanged
    payment_days: int | None
    payment_code: str | None

    def stored(self, base_delivery: list[int], base_payment_days: int | None) -> dict[str, Any]:
        """As kept on the counter-offer for the buyer: what is asked and what the quote said."""
        return {
            "delivery_days": self.delivery_days, "payment_days": self.payment_days, "payment_code": self.payment_code,
            "was_delivery_days": base_delivery, "was_payment_days": base_payment_days,
        }  # fmt: skip


def payment_code(db: Session, days: int) -> str | None:
    """The one ordinary net-credit term of this many days, or None when there is none or several (a person decides)."""
    codes = (
        db.execute(
            text(
                "select code from payment_terms where days = :days "
                "and lower(coalesce(baseline, 'invoice_date')) in ('invoice', 'invoice_date') "
                "and coalesce(advance_pct, 0) = 0 and coalesce(discount_pct, 0) = 0"
            ),
            {"days": days},
        )
        .scalars()
        .all()
    )
    return str(codes[0]) if len(codes) == 1 else None


def quoted_delivery(db: Session, quote_no: str, lines: set[int]) -> list[int]:
    return sorted(
        int(d)
        for d in db.execute(
            text("select distinct delivery_days from quote_line where quote_no = :q and rfq_line_no = any(:l) "
                 "and delivery_days is not null"),
            {"q": quote_no, "l": list(lines)},
        ).scalars()
    )  # fmt: skip


def quoted_payment_days(db: Session, code: str | None) -> int | None:
    if not code:
        return None
    return db.execute(text("select days from payment_terms where code = :c"), {"c": code}).scalar()


def change_of(
    db: Session, base: dict[str, Any], lines: set[int], delivery_days: int | None, payment_days: int | None
) -> tuple[Terms, list[int], int | None] | None:
    """The change a revise makes to the quote's delivery and payment terms, with what the quote said; None when it
    asks for nothing different."""
    was_delivery = quoted_delivery(db, base["no"], lines)
    was_days = quoted_payment_days(db, base["payment_terms_code"])
    delivery = delivery_days if delivery_days is not None and was_delivery != [delivery_days] else None
    code = None
    days = None
    if payment_days is not None and payment_days != was_days:
        code = payment_code(db, payment_days)
        if code is None:
            raise TermsError(f"No payment term of {payment_days} days is set up. Ask the buyer for one that is.")
        days = payment_days
    if delivery is None and days is None:
        return None
    return Terms(delivery, days, code), was_delivery, was_days
