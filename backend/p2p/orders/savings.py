"""Savings this financial year: received order lines priced against their contract price or last price paid.

The query reads what was received (accepted quantity once inspected, else the quantity received) in the year by the gate
date, with the order price and the request line's estimate and its source; the sum is `formulas/savings`. Returns to the
supplier are not taken off (the goods were bought at that price); cancelled lines are left out.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from p2p.formulas.fy import fy_bounds
from p2p.formulas.savings import SavingLine, net_savings
from p2p.platform.rows import rows as _rows


def received_lines(db: Session, start: date, end: date) -> list[SavingLine]:
    return [
        SavingLine(
            reference_price=None if r["est_price"] is None else Decimal(r["est_price"]),
            order_price=Decimal(r["unit_price"]),
            received_qty=Decimal(r["qty"]),
            source=r["est_source"],
            cancelled=r["status"] == "cancelled",
        )
        for r in _rows(
            db,
            """
            select l.unit_price, l.status, rl.est_price, rl.est_source, sum(coalesce(g.qty_accepted, g.qty_received)) as qty
            from gr_line g join goods_receipt r on r.no = g.gr_no
            join po_line l on l.po_no = g.po_no and l.line_no = g.po_line_no
            join request_line rl on rl.request_no = l.request_no and rl.line_no = l.request_line_no
            where (r.gate_entry_at at time zone 'Asia/Kolkata')::date between :a and :z
            group by l.po_no, l.line_no, l.unit_price, l.status, rl.est_price, rl.est_source
            """,
            a=start,
            z=end,
        )
    ]


def net_this_year(db: Session, today: date) -> Decimal:
    """Net savings of the financial year the day falls in, before GST (price rises count against it)."""
    start, end = fy_bounds(today)
    return net_savings(received_lines(db, start, min(end, today)))
