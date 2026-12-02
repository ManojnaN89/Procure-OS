"""The shortage list: the lines a storekeeper's confirmed stock check left short (item 4).

Read only. Each line is what the store confirmed it cannot cover, with the order it is for and the draft purchase request
it went into. A line stops showing when the request buying for it is cancelled or rejected; a newer confirmed check for
the same material request replaces what an older one saw. A line nothing was raised for (no price to estimate) stays,
with the request fields empty. Earliest need-by first.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.requests import shortfall

_LIST = """
    select m.no as mr_no, m.order_no, m.source_kind, m.location_code, l.mr_line_id, ml.status as material_line_status,
           ml.need_qty as current_need, ml.reserved_qty + ml.issued_qty as in_hand,
           l.item_code, i.name as item_name, l.uom, coalesce(i.purchase_uom, i.base_uom) as purchase_uom,
           l.need_qty, l.from_stock, l.uncovered as short_qty, l.need_by, m.department_code,
           live.cost_centre_code, live.request_no, live.request_line_no, live.request_qty, live.request_status
    from stock_check c
    join material_request m on m.no = c.mr_no
    join stock_check_line l on l.check_id = c.id
    join material_request_line ml on ml.id = l.mr_line_id
    join item i on i.code = l.item_code
    left join lateral (
        select b.request_no, b.request_line_no, rl.qty as request_qty, rl.cost_centre_code,
               r.status as request_status
        from material_request_buy b
        join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
        join request r on r.no = b.request_no
        where b.mr_line_id = l.mr_line_id and b.qty > 0 and rl.status <> 'cancelled'
          and r.status not in ('cancelled', 'rejected')
        order by b.id
        limit 1
    ) live on true
    where c.status = 'confirmed'
      and c.id = (
          select max(c2.id) from stock_check c2 where c2.mr_no = c.mr_no and c2.status = 'confirmed'
      )
      and l.uncovered > 0
      and (
          live.request_no is not null
          or not exists (select 1 from material_request_buy b2 where b2.mr_line_id = l.mr_line_id)
      )
    order by l.need_by, m.order_no, l.item_code
"""


def listing(db: Session) -> list[dict[str, Any]]:
    """Every confirmed short line still outstanding, earliest need-by first."""
    result = [dict(row) for row in db.execute(text(_LIST)).mappings()]
    today = business_today()
    live = shortfall.figures(db, sorted({row["mr_no"] for row in result}), today)
    for row in result:
        actual = live.get(row.pop("mr_line_id"))
        row["days_left"] = (row["need_by"] - today).days
        supply = (actual or {}).get("supply", [])
        ordered = sum((part["qty"] for part in supply if part["doc_type"] == "po" and part["timely"]), Decimal(0))
        row["covered"] = row.pop("material_line_status") == "issued" or (
            row["in_hand"] + ordered >= row["current_need"]
        )
        del row["in_hand"], row["current_need"]
        row["late_orders"] = [
            {"no": part["doc_no"], "due": part["date"].isoformat(), "qty": format_qty(part["qty"]),
             "supplier": part["supplier"]}
            for part in supply if part["doc_type"] == "po" and not part["timely"]
        ]  # fmt: skip
    return result
