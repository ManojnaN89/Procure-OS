"""Read-only inventory figures for the item master."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.platform.permissions import can
from p2p.platform.rows import rows

OPEN_ORDERS = """
    select p.no, p.supplier_code, p.ship_to_location, l.item_code,
           coalesce(l.promised_date, l.need_by) as due,
           (l.qty - l.received_qty - l.short_closed_qty) *
             coalesce(l.base_qty / nullif(l.qty, 0), case when l.uom = i.base_uom then 1 end) as qty
    from po p join po_line l on l.po_no = p.no join item i on i.code = l.item_code
    where p.ship_to_location = any(:places)
      and p.status in ('approved', 'sent', 'acknowledged', 'part_received')
      and l.status in ('open', 'part_received') and l.qty > l.received_qty + l.short_closed_qty
      and (p.created_at at time zone 'Asia/Kolkata')::date <= :today
"""

STOCK_JOIN = """
    cross join lateral (
        select count(*) as place_count, coalesce(sum(p.on_hand), 0) as on_hand_total,
               sum(p.reorder_point) as reorder_level, coalesce(sum(p.on_order), 0) as open_supply,
               coalesce(sum(p.reserved), 0) as reserved_total, coalesce(sum(p.free), 0) as free_total,
               coalesce(bool_or(p.on_hand < p.reorder_point), false) as below_reorder,
               coalesce(jsonb_agg(jsonb_build_object(
                   'code', p.code, 'name', p.name, 'on_hand', p.on_hand::text,
                   'reserved', p.reserved::text, 'held', p.held::text, 'free', p.free::text,
                   'on_order', p.on_order::text, 'next_order', p.next_order, 'next_date', p.next_date
               ) order by p.name, p.code), '[]'::jsonb) as places
        from (
            select loc.code, loc.name, coalesce(s.on_hand, 0) as on_hand, il.reorder_point,
                   res.qty as reserved, coalesce(s.on_hand, 0) - res.qty as free,
                   held.qty as held, incoming.qty as on_order, incoming.next_order, incoming.next_date
            from location loc
            left join stock_level s on s.item_code = i.code and s.location_code = loc.code
            left join item_location il on il.item_code = i.code and il.location_code = loc.code
            cross join lateral (
                select coalesce(sum(m.reserved_qty), 0) as qty from material_request_line m
                where m.item_code = i.code and m.location_code = loc.code and m.status = 'open'
            ) res
            cross join lateral (
                select coalesce(sum(q.qty), 0) as qty from stock_quality_level q
                where q.item_code = i.code and q.location_code = loc.code and q.quality <> 'usable'
            ) held
            cross join lateral (
                select count(*) as lines, case when count(*) = count(o.qty) then coalesce(sum(o.qty), 0) end as qty,
                       (array_agg(o.no order by o.due, o.no) filter (where o.due is not null))[1] as next_order,
                       min(o.due) as next_date
                from item_open_orders o where o.item_code = i.code and o.ship_to_location = loc.code
            ) incoming
            where loc.code = any(:places) and
                  (s.item_code is not null or il.item_code is not null or res.qty <> 0 or incoming.lines > 0)
        ) p
    ) stock
"""


def places_for(db: Session, user_id: int) -> list[dict[str, Any]]:
    return [
        place
        for place in rows(db, "select code, name, type from location order by name, code")
        if can(db, user_id, "master.view", location=place["code"])
    ]


def summary(row: Any) -> dict[str, Any]:
    return {
        "stocked": row["stocked"],
        "on_hand_total": str(row["on_hand_total"]),
        "reorder_level": _quantity(row["reorder_level"]),
        "open_supply": _quantity(row["open_supply"])
        if all(place["on_order"] is not None for place in row["places"])
        else None,
        "reserved_total": str(row["reserved_total"]),
        "free_total": str(row["free_total"]),
        "below_reorder": row["below_reorder"],
        "stock_status": "no_stock" if row["on_hand_total"] <= 0 else "below_reorder" if row["below_reorder"] else "ok",
        "stock_by_place": row["places"],
    }


def _quantity(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def suppliers(db: Session, codes: list[str], places: list[str], today: date) -> dict[str, list[dict[str, Any]]]:
    """Current contracts first, then actual POs by newest date. Never rank suppliers by price."""
    found = rows(
        db,
        """
        with candidates as (
            select pr.item_code, pr.supplier_code, 0 as priority,
                   pr.valid_from::timestamp at time zone 'Asia/Kolkata' as recent, c.code as ref,
                   pr.lead_days
            from price_record pr join contract c on c.code = pr.contract_code
            join supplier s on s.code = pr.supplier_code
            where pr.item_code = any(:codes) and pr.status = 'active' and s.status = 'active'
              and c.status = 'active' and c.valid_from <= :today and (c.valid_to is null or c.valid_to >= :today)
              and pr.valid_from <= :today and (pr.valid_to is null or pr.valid_to >= :today)
              and (pr.location_code is null and pr.region_code is null or exists (
                  select 1 from location where code = any(:places)
                  and (code = pr.location_code or region_code = pr.region_code)))
            union all
            select l.item_code, p.supplier_code, 1, p.created_at, p.no, null
            from po p join po_line l on l.po_no = p.no
            where l.item_code = any(:codes) and p.ship_to_location = any(:places)
              and p.status not in ('draft', 'submitted', 'returned', 'rejected', 'cancelled') and l.status <> 'cancelled'
              and (p.created_at at time zone 'Asia/Kolkata')::date <= :today
        ), chosen as (
            select distinct on (item_code, supplier_code) * from candidates
            order by item_code, supplier_code, priority, recent desc, ref desc, lead_days asc nulls last
        )
        select c.item_code, c.supplier_code as code, coalesce(s.trade_name, s.legal_name) as name, c.lead_days
        from chosen c join supplier s on s.code = c.supplier_code
        order by c.item_code, c.priority, c.recent desc, c.ref desc, c.supplier_code
        """,
        codes=codes,
        places=places,
        today=today,
    )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for supplier in found:
        grouped[supplier.pop("item_code")].append(supplier)
    return grouped


def supplier_orders(db: Session, code: str, places: list[str], today: date) -> dict[str, dict[str, Any]]:
    found = rows(
        db,
        """
        with deliveries as (
            select p.supplier_code, p.no, loc.name as place, g.no as receipt,
                   (g.gate_entry_at at time zone 'Asia/Kolkata')::date as delivered_on,
                   sum(gl.qty_accepted) filter (where g.no is not null) as qty,
                   min(l.uom) filter (where g.no is not null) as uom,
                   count(distinct l.uom) filter (where g.no is not null) as units,
                   bool_and((g.gate_entry_at at time zone 'Asia/Kolkata')::date <= coalesce(l.promised_date, l.need_by))
                       filter (where coalesce(l.promised_date, l.need_by) is not null) as on_time
            from po p join po_line l on l.po_no = p.no join location loc on loc.code = p.ship_to_location
            left join gr_line gl on (gl.po_no, gl.po_line_no) = (l.po_no, l.line_no)
            left join goods_receipt g on g.no = gl.gr_no and g.status = 'posted'
                and g.accepted_on <= :today and gl.qty_accepted > 0
            where l.item_code = :code and p.ship_to_location = any(:places) and l.status <> 'cancelled'
                and p.status not in ('draft', 'submitted', 'returned', 'rejected', 'cancelled')
                and (p.created_at at time zone 'Asia/Kolkata')::date <= :today
            group by p.supplier_code, p.no, loc.name, g.no, g.gate_entry_at
        ), latest as (
            select distinct on (supplier_code) * from deliveries where receipt is not null
            order by supplier_code, delivered_on desc, receipt desc
        )
        select d.supplier_code, array_agg(distinct d.place order by d.place) as destinations,
               max(l.delivered_on) as last_delivery,
               max(l.qty)::text as last_qty, max(l.uom) as last_uom, max(l.units) as last_units,
               count(*) filter (where d.delivered_on > :since and d.on_time) as on_time,
               count(*) filter (where d.delivered_on > :since and d.on_time is not null) as delivery_count
        from deliveries d left join latest l on l.supplier_code = d.supplier_code
        group by d.supplier_code
        """,
        code=code,
        places=places,
        today=today,
        since=today - timedelta(days=365),
    )
    details = {row.pop("supplier_code"): row for row in found}
    orders = rows(
        db,
        "with item_open_orders as (" + OPEN_ORDERS + ") "  # noqa: S608
        "select distinct supplier_code, no from item_open_orders where item_code = :code order by no",
        code=code,
        places=places,
        today=today,
    )
    for order in orders:
        details.setdefault(order["supplier_code"], {}).setdefault("open_orders", []).append(order["no"])
    return details


def activity(db: Session, code: str, places: list[str], today: date) -> dict[str, Any]:
    movements = rows(
        db,
        """
        select m.id, m.date, m.type, m.quality, m.ref_doc, l.name as place,
               (case when m.type in ('receipt', 'transfer_in', 'adjust', 'requalify') then m.qty else -m.qty end)::text
                   as qty,
               event.balance, coalesce(event.display_name, receipt_actor.display_name, person.name) as actor,
               case when g.no is not null then 'receiving' when mr.no is not null then 'material-requests' end as route
        from stock_movement m join location l on l.code = m.location_code
        left join goods_receipt g on g.no = m.ref_doc
        left join material_request mr on mr.no = m.ref_doc
        left join user_profile receipt_actor on receipt_actor.user_id::text = case
            when m.type = 'receipt_reversal' then g.reversed_by
            when m.type = 'requalify' then g.inspected_by else g.posted_by end
        left join org_user person on person.code = case
            when m.type = 'receipt_reversal' then g.reversed_by
            when m.type = 'requalify' then g.inspected_by else g.received_by end
        left join lateral (
            select coalesce(a.after->>'on_hand', a.after->>'counted') as balance, p.display_name from audit_event a
            left join user_profile p on a.actor_type = 'user' and p.user_id::text = a.actor_id
            where a.entity = 'stock' and a.entity_id = m.item_code || '@' || m.location_code
              and a.after->>'movement' = m.id order by a.id desc limit 1
        ) event on true
        where m.item_code = :code and m.location_code = any(:places) and m.date <= :today
        union all
        select 'opening:' || o.location_code, o.as_of, 'opening', 'usable', null, l.name, o.qty::text,
               o.qty::text, null, null
        from stock_opening o join location l on l.code = o.location_code
        where o.item_code = :code and o.location_code = any(:places) and o.as_of <= :today and o.qty is not null
        order by date desc, id desc limit 50
        """,
        code=code,
        places=places,
        today=today,
    )
    usage = rows(
        db,
        """
        select to_char(date, 'YYYY-MM') as month, sum(qty)::text as qty
        from stock_movement
        where item_code = :code and location_code = any(:places) and type = 'issue' and quality = 'usable'
          and date >= date_trunc('month', cast(:today as date)) - interval '5 months' and date <= :today
        group by 1 order by 1
        """,
        code=code,
        places=places,
        today=today,
    )
    production = rows(
        db,
        """
        select distinct p.product_code, p.order_no, mr.no as material_request
        from production_order p join material_request mr on mr.production_order_id = p.id
        join material_request_line l on l.mr_no = mr.no
        where p.status = 'open' and mr.status = 'open' and l.status = 'open'
          and l.item_code = :code and mr.location_code = any(:places)
        order by p.product_code, p.order_no, mr.no
        """,
        code=code,
        places=places,
    )
    return {"movements": movements, "monthly_issues": usage, "production_orders": production}


def prices(db: Session, code: str, places: list[str], today: date) -> dict[str, Any]:
    paid = rows(
        db,
        """
        select distinct on (p.supplier_code) p.supplier_code, p.no, l.uom,
               round(l.unit_price, 2)::text as price, p.created_at
        from po p join po_line l on l.po_no = p.no
        where l.item_code = :code and p.ship_to_location = any(:places)
            and p.status not in ('draft', 'submitted', 'returned', 'rejected', 'cancelled') and l.status <> 'cancelled'
            and (p.created_at at time zone 'Asia/Kolkata')::date <= :today
        order by p.supplier_code, p.created_at desc, p.no desc, l.line_no desc
        """,
        code=code,
        places=places,
        today=today,
    )
    paid.sort(key=lambda row: (row["created_at"], row["no"]), reverse=True)
    return {"last_price": next(iter(paid), None), "supplier_prices": {row["supplier_code"]: row for row in paid}}
