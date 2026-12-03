"""The estimate of a request line, read from the company's records: the contract price in force for the quantity, the
last price paid, the item's standard price. The choice between them is `formulas/estimate.py`; every way a request is
raised (the form, the plain-words intake, replenishment, the store check) asks here, so all are estimated alike."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.estimate import Estimate, estimated_price
from p2p.formulas.money import round_money
from p2p.formulas.sourcing import pick_contract_price
from p2p.masters import standard_prices
from p2p.orders.quotes import last_paid
from p2p.sourcing.service import contract_options


def for_item(
    db: Session,
    item_code: str,
    unit: str | None,
    qty: Decimal,
    as_of: date,
    standard: Decimal | None,
    location: str | None = None,
) -> Estimate | None:
    """The estimate of `qty` of an item bought in `unit` on a date for a delivery location (a regional contract price
    only inside its scope). None when the item has no price at all. A market benchmark is never an estimate."""
    contract = pick_contract_price(contract_options(db, item_code, unit, as_of, location), qty)
    # block 13: the standard step reads the version in force on the estimate date (R5.3)
    versioned = standard_prices.in_force(db, item_code, as_of)
    return estimated_price(
        (contract.price, contract.contract_code) if contract else None,
        last_paid(db, [item_code]).get(item_code),
        versioned if versioned is not None else standard,
    )


def material_values(db: Session, numbers: list[str], as_of: date) -> dict[str, Decimal | None]:
    """Estimate each manual material need at the quantity entered, before stock or orders cover any of it."""
    if not numbers:
        return {}
    rows = db.execute(
        text("""
            select l.mr_no, l.item_code, l.location_code, r.qty, r.unit, i.standard_price
            from material_request_line l join material_requirement r on r.id = l.requirement_id
            join item i on i.code = l.item_code
            where l.mr_no = any(:numbers) and r.source_kind = 'manual'
        """),
        {"numbers": numbers},
    ).all()
    totals: dict[str, Decimal | None] = {}
    for no, code, place, qty, unit, standard in rows:
        total = totals.get(no, Decimal(0))
        if total is not None:
            estimate = for_item(db, code, unit, qty, as_of, standard, place)
            totals[no] = total + round_money(qty * estimate.price) if estimate else None
    return totals
