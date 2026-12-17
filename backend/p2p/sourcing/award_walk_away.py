"""The walk-away of each item of an RFQ, as the award reads it (owner, 14 Dec): the figure on the Negotiation tab, the
buyer's own when set, else the one taken from the item's cost recipe, else the last price paid plus the company's percent (sourcing/negotiation_map.py works it out; this
only reads it). Only a negotiated line has one (owner, 14 Dec): the tab suggests negotiating it (an A item, a line or an
RFQ worth the minimums), the buyer set its walk-away or took a cost-recipe suggestion, or a round was sent on it. Every other line, a direct buy, has no
limit here and keeps only the Autopilot's price-rise rule. An item never bought here, with no figure set by the buyer,
has no walk-away either: the tab's figure for it (its best other quote plus the percent) is a guide for negotiating, not
a limit on an award. Read only."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.sourcing import negotiation_map

OPEN = ("sent", "award_proposed")  # an RFQ that is awarded or closed has nothing left to limit


def for_rfq(db: Session, rfq_no: str, today: date) -> dict[int, Decimal]:
    """Line number to the most we will pay a unit, for the items that have one."""
    status = db.execute(text("select status from rfq where no = :n"), {"n": rfq_no}).scalar()
    if status not in OPEN:
        return {}
    items = negotiation_map.build(db, rfq_no, today, can_send=False)["items"]
    buyer_set = set(negotiation_map.chosen_walk_aways(db, rfq_no))
    asked = _lines_asked(db, rfq_no)
    return {
        int(i["line"]): Decimal(i["plan"]["walk_away"])
        for i in items
        if i["plan"]
        and (i["plan"]["ask"] or i["plan"]["walk_away_set"] or i["plan"]["target_basis"] == "cost_recipe")
        and (
            i["suggested"]
            or int(i["line"]) in buyer_set
            or int(i["line"]) in asked
            or i["plan"]["target_basis"] == "cost_recipe"
        )
    }


def _lines_asked(db: Session, rfq_no: str) -> set[int]:
    """The lines a negotiation round was sent on."""
    return {
        int(line)
        for line in db.execute(
            text("select distinct jsonb_object_keys(targets) from rfq_counter_offer where rfq_no = :n"), {"n": rfq_no}
        ).scalars()
    }
