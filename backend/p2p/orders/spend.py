"""Issued-order lines used by the spend reports and spend insight."""

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from p2p.platform.rows import rows


def placed_lines(db: Session, locations: list[str] | None, start: date, end: date) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select p.no, l.line_no, p.supplier_code, p.rfq_no, p.ship_to_location,
               coalesce(i.category_code, r.category_code) as category, c.name as category_name,
               coalesce(s.trade_name, s.legal_name) as supplier_name, l.qty, l.unit_price,
               l.taxable, l.source, l.source_ref, l.item_code, l.uom, p.sent_at,
               (p.created_at at time zone 'Asia/Kolkata')::date as created_on,
               (p.sent_at at time zone 'Asia/Kolkata')::date as ordered_on
        from po p join po_line l on p.no = l.po_no join supplier s on s.code = p.supplier_code
        left join item i on i.code = l.item_code
        left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
        left join item_category c on c.code = coalesce(i.category_code, r.category_code)
        where (cast(:locations as text[]) is null or p.ship_to_location = any(:locations))
          and p.status in ('sent', 'acknowledged', 'part_received', 'received', 'closed')
          and l.status <> 'cancelled' and (p.sent_at at time zone 'Asia/Kolkata')::date between :start and :end
        order by p.no, l.line_no
        """,
        locations=locations,
        start=start,
        end=end,
    )
