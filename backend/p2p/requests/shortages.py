"""The shortage list: the lines a storekeeper's confirmed stock check left short (item 4).

Read only. Each line is what the store confirmed it cannot cover, with the order it is for and the draft purchase request
it went into. A line stops showing when the request buying for it is cancelled or rejected; a newer confirmed check for
the same material request replaces what an older one saw. A line nothing was raised for (no price to estimate) stays,
with the request fields empty, until a person asks for the purchase request (`material.buy_shortfall`). Earliest need-by first.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.formulas.mrp import offset
from p2p.invoices.trace import People
from p2p.invoices.track import Reader
from p2p.platform import permissions, reference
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


_PLANNING = """
    select ml.id, m.no as mr_no, coalesce(p.order_no, m.order_no, m.no) as order_no, p.order_no is not null as production, product.name as product_name, ml.location_code, loc.name as plant,
           m.department_code, ml.item_code, i.name as item_name, ml.uom,
           coalesce(i.purchase_uom, i.base_uom) as purchase_uom, ml.need_qty, ml.need_by,
           least(ml.need_qty, ml.reserved_qty + ml.issued_qty) as from_stock,
           greatest(ml.need_qty - ml.reserved_qty - ml.issued_qty, 0) as short_qty,
           ml.status = 'issued' as issued, c.no as check_no, c.confirmed_by,
           coalesce(il.lead_days_override, i.default_lead_days) as lead_days,
           live.request_no, live.request_status, live.requester,
           coalesce(live.owner_name, requester.name) as owner_name, live.approver_name,
           rfq.no as rfq_no, rfq.buyer as rfq_buyer,
           arrived.no as arrived_no, arrived.status as arrived_status, arrived.buyer as arrived_buyer
    from material_request_line ml
    join material_request m on m.no = ml.mr_no
    left join material_requirement q on q.id = ml.requirement_id
    left join production_order p
        on (p.id = q.production_order_id or (q.source_kind = 'mrp' and p.order_no = q.mrp_demand_ref))
    join item i on i.code = ml.item_code
    left join item product on product.code = p.product_code
    left join location loc on loc.code = ml.location_code
    left join org_user requester on requester.code = m.requested_by
    left join item_location il on il.item_code = ml.item_code and il.location_code = ml.location_code
    join lateral (
        select c.id, c.no, c.confirmed_by from stock_check c
        where c.mr_no = m.no and c.status in ('confirmed', 'corrected')
        order by c.id desc limit 1
    ) c on true
    join stock_check_line cl on cl.check_id = c.id and cl.mr_line_id = ml.id
    left join lateral (
        select r.no as request_no, rl.line_no, r.status as request_status, r.requester, owner.name as owner_name,
               (select u.name from approval_step s join org_user u on u.code = coalesce(s.delegate, s.approver)
                where s.request_no = r.no and s.round = r.approval_round and s.status = 'pending'
                order by s.step limit 1) as approver_name
        from material_request_buy b
        join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
        join request r on r.no = b.request_no
        left join org_user owner on owner.code = coalesce(r.owner_code, r.requester, m.requested_by)
        where b.mr_line_id = ml.id and b.qty > 0 and rl.status <> 'cancelled'
          and r.status not in ('cancelled', 'rejected')
        order by b.id desc limit 1
    ) live on true
    left join lateral (
        select r.no, r.buyer from rfq_line l join rfq r on r.no = l.rfq_no
        where l.request_no = live.request_no and l.request_line_no = live.line_no and r.status <> 'cancelled'
        order by r.created_at desc, r.no desc limit 1
    ) rfq on true
    left join lateral (
        select o.no, o.status, o.buyer
        from po_source_supply s join po o on o.no = s.po_no
        where s.request_no = live.request_no and s.request_line_no = live.line_no
          and o.status in ('received', 'closed')
        order by o.created_at desc, o.no desc limit 1
    ) arrived on true
    where ml.status in ('open', 'issued') and (p.id is null or p.status = 'open')
    order by ml.need_by, order_no, ml.item_code, ml.id
"""
_WITH_SUPPLIER = {"sent", "acknowledged", "part_received"}


def planning(db: Session, user_id: int) -> list[dict[str, Any]]:
    """Confirmed production parts, including those set aside from stock, with operational facts only."""
    scope: dict[tuple[str, str | None], bool] = {}
    create_scope: dict[tuple[str, str | None], bool] = {}
    result = []
    for record in db.execute(text(_PLANNING)).mappings():
        key = record["location_code"], record["department_code"]
        if key not in scope:
            scope[key] = permissions.can(db, user_id, "stock.view", location=key[0], department=key[1])
        if scope[key]:
            result.append(dict(record))
    today = business_today()
    figures = shortfall.figures(db, sorted({row["mr_no"] for row in result}), today) if result else {}
    orders = (
        {
            no: (status, buyer)
            for no, status, buyer in db.execute(
                text("select no, status, buyer from po where no = any(:numbers)"),
                {
                    "numbers": sorted(
                        {p["doc_no"] for f in figures.values() for p in f["supply"] if p["doc_type"] == "po"}
                    )
                },
            )
        }
        if figures
        else {}
    )
    reader = Reader(db, user_id)
    names = People(db) if result else None
    buyer_codes = {buyer for _, buyer in orders.values() if buyer}
    buyer_codes.update(row["rfq_buyer"] for row in result if row["rfq_buyer"])
    buyer_codes.update(row["arrived_buyer"] for row in result if row["arrived_buyer"])
    people = (
        {
            code: (name, email)
            for code, name, email in db.execute(
                text("select code, name, email from org_user where code = any(:codes)"),
                {"codes": sorted(buyer_codes)},
            )
        }
        if buyer_codes
        else {}
    )
    calendars = {}
    for row in result:
        parts = figures.get(row.pop("id"), {}).get("supply", [])
        place, dept = row["location_code"], row.pop("department_code")
        key = place, dept
        if key not in create_scope:
            create_scope[key] = permissions.can(db, user_id, "request.create", location=place, department=dept)
        row.pop("purchase_uom")
        row["can_create"] = create_scope[key]
        req = row["request_no"]
        row["can_remind"] = row["request_status"] == "submitted" and (
            (reader.person is not None and reader.person == row["requester"])
            or reader.has("request", req, "request.view")
        )
        row.pop("requester")
        confirmed_by = row.pop("confirmed_by")
        if names and (row["short_qty"] == 0 or not row["owner_name"]):
            row["owner_name"] = names.display(names(confirmed_by))
        row.update(_planning_stage(row, parts, orders, people, reader))
        row["order_by"] = None
        if (
            row["category"] != "stock"
            and row["expected"] is None
            and row["lead_days"] is not None
            and row["stage"] not in {"received", "closed"}
        ):
            if place not in calendars:
                calendars[place] = reference.calendar_for_location(db, place)
            row["order_by"] = offset(row["need_by"], row["lead_days"], calendars[place])
    return result


def _planning_stage(
    row: dict[str, Any],
    parts: list[dict[str, Any]],
    orders: dict[str, tuple[str, str | None]],
    people: dict[str, tuple[str | None, str | None]],
    reader: Reader,
) -> dict[str, Any]:
    rfq_buyer = row.pop("rfq_buyer")
    rfq_no = row.pop("rfq_no", None)
    arrived_no = row.pop("arrived_no", None)
    arrived_status = row.pop("arrived_status", None)
    arrived_buyer = row.pop("arrived_buyer", None)
    approver = row.pop("approver_name")
    owner = row.pop("owner_name")
    category, kind, no, status = "none", "request", row["request_no"], row["request_status"]
    expected, late_days, buyer_email = None, None, None
    role = "Operations" if owner else None
    po = max(
        (p for p in parts if p["doc_type"] == "po" and p["doc_no"] in orders),
        key=lambda p: (orders[p["doc_no"]][0] in _WITH_SUPPLIER, p["asked"]),
        default=None,
    )
    if row["short_qty"] == 0:
        category, kind, no, status = "stock", "check", row["check_no"], "issued" if row["issued"] else "set_aside"
    elif po:
        kind, no = "po", po["doc_no"]
        status, buyer = orders[no]
        owner, buyer_email = people.get(buyer or "", (None, None))
        role = "Buyer"
        if status in _WITH_SUPPLIER:
            expected = po["asked"]
            late_days = max((expected - row["need_by"]).days, 0)
        category = "late" if late_days else "buying"
    elif arrived_no:
        category, kind, no, status = "buying", "po", arrived_no, arrived_status
        owner, buyer_email = people.get(arrived_buyer or "", (None, None))
        role = "Buyer"
    elif rfq_no:
        category, kind, no, status = "buying", "rfq", rfq_no, "rfq"
        owner, buyer_email = people.get(rfq_buyer or "", (None, None))
        role = "Buyer"
    elif no:
        category = "buying"
        if approver:
            owner, role = approver, "Manager"
    href = _planning_link(reader, kind, no)
    return {
        "category": category, "document_type": kind if no else None, "document_no": no, "document_href": href,
        "stage": status or "no_request", "expected": expected, "late_days": late_days,
        "owner": owner, "owner_role": role, "buyer_email": buyer_email,
    }  # fmt: skip


def _planning_link(reader: Reader, kind: str, no: str | None) -> str:
    if not no or kind == "check" or not reader.can_read(kind, no):
        return ""
    if not reader.has(kind, no, "price.view") and (kind != "po" or reader.can_read_amount(kind, no)):
        return ""
    return reader.link(kind, no)
