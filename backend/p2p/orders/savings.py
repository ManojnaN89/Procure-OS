"""Net savings against the previous price, from what was received (rules in `formulas/savings.py`).

One row per accepted receipt line, so a quantity received in two months counts in each: the saving of a line is the
reference unit price the request estimated it at (contract price or last price paid) less the order's unit price, times
the quantity accepted, before GST. Standard-price references are added up apart and never counted.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas import savings as rules
from p2p.formulas.fy import fy_bounds
from p2p.formulas.report_shapes import month_key, months_between
from p2p.platform.rows import rows as _rows

SQL = """
select p.no as po_no, l.line_no, p.buyer, l.item_code, l.uom, l.unit_price, l.status, p.status as po_status,
       r.item_code as ref_item, r.uom as ref_uom, r.est_price, r.est_source, gl.qty_accepted as qty,
       coalesce(g.accepted_on, (g.gate_entry_at at time zone 'Asia/Kolkata')::date) as on_date
from gr_line gl join goods_receipt g on g.no = gl.gr_no and g.status = 'posted'
join po p on p.no = gl.po_no join po_line l on l.po_no = gl.po_no and l.line_no = gl.po_line_no
left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
where gl.qty_accepted > 0
  and coalesce(g.accepted_on, (g.gate_entry_at at time zone 'Asia/Kolkata')::date) between :start and :end
  and (cast(:locations as text[]) is null or (p.ship_to_location = any(:locations) and g.location_code = any(:locations)))
  and (cast(:buyer as text) is null or p.buyer = :buyer)
order by on_date, p.no, l.line_no
"""


def _line(r: dict[str, Any]) -> rules.SavingLine:
    return rules.SavingLine(
        reference_price=None if r["est_price"] is None else Decimal(r["est_price"]),
        est_source=r["est_source"],
        po_price=Decimal(r["unit_price"]),
        received_qty=Decimal(r["qty"]),
        cancelled=r["status"] == "cancelled" or r["po_status"] in ("cancelled", "rejected"),
        same_item=r["item_code"] == r["ref_item"],
        same_unit=r["uom"] == r["ref_uom"],
    )


def net_savings(
    db: Session, locations: list[str] | None, start: date, end: date, *, buyer: str | None = None
) -> dict[str, Any]:
    """The headline figure, by month, and how many received lines were counted and left out (and why)."""
    by_month: dict[str, Decimal] = dict.fromkeys(months_between(start, end), rules.ZERO)
    left_out = {rules.NO_REFERENCE: 0, rules.CHANGED: 0, rules.CANCELLED: 0, rules.STANDARD: 0}
    counted = 0
    standard_gap = rules.ZERO
    for r in _rows(db, SQL, start=start, end=end, locations=locations, buyer=buyer):
        line = _line(r)
        kind = rules.classify(line)
        if kind == rules.COUNTED:
            counted += 1
            by_month[month_key(r["on_date"])] += rules.line_saving(line)
        else:
            left_out[kind] += 1
            if kind == rules.STANDARD:
                standard_gap += rules.standard_gap(line)
    return {
        "net": rules.net_total(list(by_month.values())),
        "months": [{"month": month, "amount": rules.net_total([amount])} for month, amount in by_month.items()],
        "counted_lines": counted,
        "standard_gap": rules.net_total([standard_gap]),
        "left_out": left_out,
    }


def net_this_year(db: Session, today: date) -> Decimal:
    """The Manager's card: net savings of the financial year the day falls in, to that day (the Savings report's figure)."""
    start, end = fy_bounds(today)
    return Decimal(net_savings(db, None, start, min(end, today))["net"])
