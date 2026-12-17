"""The control tower: where every case stands (by stage, location and age) and the KPIs, from the platform's own tables."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import ceil
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import kpis as rules
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.formulas.money import round_money
from p2p.formulas.replenishment import USAGE_DAYS
from p2p.invoices import track
from p2p.invoices.trace import People
from p2p.orders.spend import placed_lines
from p2p.platform import permissions
from p2p.platform.rows import rows as _rows
from p2p.receiving.stock import stock_levels
from p2p.requests import replenishment
from p2p.suppliers import scoring

D = Decimal
IST_DATE = "(%s at time zone 'Asia/Kolkata')::date"


@dataclass(frozen=True)
class Item:
    id: str
    label: str
    location: str | None
    value: Decimal
    since: date
    link: str


STAGES: list[tuple[str, str]] = [
    ("request_approval", "Request waiting for approval"),
    ("sourcing", "Approved, not yet sourced"),
    ("rfq_out", "RFQ out, no quotes yet"),
    ("award", "Quotes in, waiting for an award"),
    ("po_approval", "Order waiting for approval"),
    ("po_sent", "Order approved or sent, not acknowledged"),
    ("awaiting_receipt", "Acknowledged, goods to come"),
    ("awaiting_invoice", "Goods received, no invoice yet"),
    ("invoice_blocked", "Invoice blocked"),
    ("awaiting_payment", "Invoice approved, awaiting payment"),
]


def _d(ts: Any) -> date:
    return ts.astimezone(IST).date() if isinstance(ts, datetime) else date(ts.year, ts.month, ts.day)


def stage_items(db: Session, stage: str) -> list[Item]:
    """The cases that are in one stage, each with when it got there."""
    items: list[Item] = []
    if stage == "request_approval":
        for r in _rows(
            db,
            "select no, total_value, ship_to_location, coalesce(submitted_at, created_at) as since from request where status = 'submitted'",
        ):
            items.append(
                Item(
                    r["no"],
                    r["no"],
                    r["ship_to_location"],
                    D(r["total_value"]),
                    _d(r["since"]),
                    f"#/requisitions/{r['no']}",
                )
            )
    elif stage == "sourcing":
        for r in _rows(
            db,
            "select r.no, r.total_value, r.ship_to_location, coalesce(r.decided_at, r.created_at) as since from request r where r.status = 'approved' "
            "and exists (select 1 from request_line l where l.request_no = r.no and l.status = 'open' and not exists "
            "(select 1 from sourcing_decision d where d.request_no = l.request_no and d.line_no = l.line_no))",
        ):
            items.append(
                Item(
                    r["no"],
                    r["no"],
                    r["ship_to_location"],
                    D(r["total_value"]),
                    _d(r["since"]),
                    f"#/requisitions/{r['no']}",
                )
            )
    elif stage in ("rfq_out", "award"):
        quoted = stage == "award"
        for r in _rows(
            db,
            "select f.no, coalesce(f.delivery_location, r.ship_to_location) as ship_to_location, "  # noqa: S608 - fixed fragments only
            "coalesce(r.total_value, (select sum(x.total_value) from request x join rfq_line l "
            "  on l.request_no = x.no where l.rfq_no = f.no), 0) as total_value, "
            "coalesce((select min(q.received_at) from quote q where q.rfq_no = f.no), f.sent_at, f.created_at) as since "
            "from rfq f left join request r on r.no = f.request_no where f.status = 'sent' and "
            + ("exists" if quoted else "not exists")
            + " (select 1 from quote q where q.rfq_no = f.no)",
        ):
            items.append(
                Item(r["no"], r["no"], r["ship_to_location"], D(r["total_value"]), _d(r["since"]), f"#/rfqs/{r['no']}")
            )
    elif stage == "po_approval":
        for r in _rows(
            db, "select no, total, ship_to_location, created_at as since from po where status in ('draft', 'submitted')"
        ):
            items.append(
                Item(
                    r["no"],
                    r["no"],
                    r["ship_to_location"],
                    D(r["total"]),
                    _d(r["since"]),
                    f"#/purchase-orders/{r['no']}",
                )
            )
    elif stage == "po_sent":
        for r in _rows(
            db,
            "select no, total, ship_to_location, coalesce(sent_at, approved_at, created_at) as since from po where status in ('approved', 'sent')",
        ):
            items.append(
                Item(
                    r["no"],
                    r["no"],
                    r["ship_to_location"],
                    D(r["total"]),
                    _d(r["since"]),
                    f"#/purchase-orders/{r['no']}",
                )
            )
    elif stage == "awaiting_receipt":
        for r in _rows(
            db,
            "select p.no, p.ship_to_location, coalesce((select max(g.gate_entry_at) from goods_receipt g where g.po_no = p.no), p.acknowledged_at, p.sent_at, p.created_at) as since, "
            "coalesce((select sum(greatest(l.qty - l.received_qty, 0) * l.unit_price) from po_line l where l.po_no = p.no and l.status in ('open', 'part_received')), 0) as value "
            "from po p where p.status in ('acknowledged', 'part_received')",
        ):
            items.append(
                Item(
                    r["no"],
                    r["no"],
                    r["ship_to_location"],
                    D(r["value"]),
                    _d(r["since"]),
                    f"#/purchase-orders/{r['no']}",
                )
            )
    elif stage == "awaiting_invoice":
        for r in _rows(
            db,
            "select p.no, p.ship_to_location, coalesce((select max(g.accepted_on) from goods_receipt g where g.po_no = p.no), "  # noqa: S608
            + IST_DATE % "p.created_at"
            + ") as since, "
            "sum((l.received_qty - l.invoiced_qty) * l.unit_price) as value from po p join po_line l on l.po_no = p.no "
            "where l.received_qty > l.invoiced_qty and l.status <> 'cancelled' and p.status not in ('draft', 'submitted', 'cancelled') "
            # an order whose invoice is blocked is shown under "Invoice blocked", not twice
            "and not exists (select 1 from invoice_line il join invoice i on i.no = il.invoice_no where il.po_no = p.no "
            "and i.type = 'invoice' and i.status = 'blocked' and i.payment_block <> 'duplicate') "
            "group by p.no, p.ship_to_location, p.created_at",
        ):
            items.append(Item(r["no"], r["no"], r["ship_to_location"], D(r["value"]), _d(r["since"]), "#/invoices/new"))
    elif stage in ("invoice_blocked", "awaiting_payment"):
        blocked = stage == "invoice_blocked"
        for r in _rows(
            db,
            "select i.no, i.total, "  # noqa: S608 - fixed fragments only
            + ("i.received_on" if blocked else "i.due_date")
            + " as since, "
            "(select po.ship_to_location from invoice_line l join po on po.no = l.po_no where l.invoice_no = i.no order by l.line_no limit 1) as location "
            "from invoice i where i.type = 'invoice' and "
            + (
                "i.status = 'blocked' and i.payment_block <> 'duplicate'"
                if blocked
                else "i.status = 'approved' and i.due_date is not null"
            ),
        ):
            items.append(Item(r["no"], r["no"], r["location"], D(r["total"]), _d(r["since"]), f"#/invoices/{r['no']}"))
    else:
        raise KeyError(stage)
    return items


def aged(db: Session, stage: str, today: date, calendar: BusinessCalendar) -> list[tuple[Item, int, str]]:
    out = []
    for item in stage_items(db, stage):
        days = rules.working_days_between(item.since, today, calendar)
        out.append((item, days, rules.bucket_of(days)))
    return out


def places_for(db: Session, uid: int, location: str | None) -> list[str] | None:
    """The places the person's control-tower roles cover (None: every place); a location outside them shows nothing."""
    scopes = set(
        db.execute(
            text(
                "select ur.scope_location from user_role ur join role_permission rp on rp.role = ur.role "
                "where ur.user_id = :u and rp.action = any(:a)"
            ),
            {"u": uid, "a": list(permissions.SCREENS["control_tower"])},
        ).scalars()
    )
    places = None if None in scopes else sorted(scopes)
    if location:
        return [location] if places is None or location in places else []
    return places


def _in(item: Item, location: str | None, places: list[str] | None) -> bool:
    """A case at the location asked for (any when none) and among the person's places (every place when None)."""
    return (location in (None, "") or item.location == location) and (places is None or item.location in places)


def tower(
    db: Session, today: date, calendar: BusinessCalendar, location: str | None = None, places: list[str] | None = None
) -> dict[str, Any]:
    stages = []
    for key, title in STAGES:
        rows = [(i, d, b) for i, d, b in aged(db, key, today, calendar) if _in(i, location, places)]
        buckets = dict.fromkeys(rules.BUCKETS, 0)
        by_location: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "value": D(0)})
        for item, _, bucket in rows:
            buckets[bucket] += 1
            slot = by_location[item.location or "-"]
            slot["count"] += 1
            slot["value"] += item.value
        stages.append(
            {
                "stage": key,
                "title": title,
                "count": len(rows),
                "value": str(sum((i.value for i, _, _ in rows), D(0)).quantize(D("0.01"))),
                "buckets": buckets,
                "oldest_days": max((d for _, d, _ in rows), default=0),
                "by_location": {
                    k: {"count": v["count"], "value": str(v["value"].quantize(D("0.01")))}
                    for k, v in sorted(by_location.items())
                },
            }
        )
    location_names = {
        r["code"]: r["name"]
        for r in _rows(db, "select code, name from location order by code")
        if places is None or r["code"] in places
    }
    return {
        "as_of": today.isoformat(),
        "locations": list(location_names),
        "location_names": location_names,
        "stages": stages,
    }


def drill(
    db: Session,
    stage: str,
    today: date,
    calendar: BusinessCalendar,
    bucket: str | None,
    location: str | None,
    *,
    min_age: int = 0,
    places: list[str] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item, days, b in aged(db, stage, today, calendar):
        if days < min_age or (bucket and b != bucket):
            continue
        if not _in(item, location, places):
            continue
        rows.append(
            {
                "id": item.id, "label": item.label, "location": item.location, "value": str(item.value.quantize(D("0.01"))),
                "since": item.since.isoformat(), "age_days": days, "bucket": b, "link": item.link,
            }
        )  # fmt: skip
    rows.sort(key=lambda r: (-r["age_days"], str(r["id"])))
    return rows


CASE_STEPS = {
    "request_approval": "Decide on the purchase request",
    "sourcing": "Choose a buying route",
    "rfq_out": "Follow up with suppliers for quotes",
    "award": "Review quotes and decide the award",
    "po_approval": "Review the order and submit or decide it",
    "po_sent": "Send the order or confirm it with the supplier",
    "awaiting_receipt": "Confirm the delivery date and follow up",
    "awaiting_invoice": "Follow up with the supplier for the invoice",
    "invoice_blocked": "Review the reason for the block and resolve it",
    "awaiting_payment": "Review the overdue invoice and schedule payment",
}


CASE_OWNERS = {
    "request_approval": "select r.no, coalesce(a.delegate, a.approver) as owner from request r "
    "left join approval_step a on a.request_no = r.no and a.round = r.approval_round and a.status = 'pending'",
    "sourcing": "select no, owner_code as owner from request",
    "rfq_out": "select no, buyer as owner from rfq",
    "award": "select f.no, coalesce(a.delegate, a.approver, f.buyer) as owner from rfq f "
    "left join award_decision a on a.rfq_no = f.no and a.status = 'waiting'",
    "po_approval": "select p.no, coalesce(a.delegate, a.approver, p.buyer) as owner from po p "
    "left join po_approval_step a on a.po_no = p.no and a.round = p.approval_round and a.status = 'pending'",
    "po_sent": "select no, buyer as owner from po",
    "awaiting_receipt": "select no, buyer as owner from po",
    "awaiting_invoice": "select no, buyer as owner from po",
    "invoice_blocked": "select no, entered_by as owner from invoice",
    "awaiting_payment": "select i.no, p.proposed_by as owner from invoice i left join payment_run p on p.no = i.in_run",
}


CASE_RECORDS = {
    "request_approval": "request",
    "sourcing": "request",
    "rfq_out": "rfq",
    "award": "rfq",
    "po_approval": "po",
    "po_sent": "po",
    "awaiting_receipt": "po",
    "awaiting_invoice": "po",
    "invoice_blocked": "invoice",
    "awaiting_payment": "invoice",
}


def stuck_cases(
    db: Session,
    today: date,
    calendar: BusinessCalendar,
    min_age: int,
    location: str | None,
    user_id: int,
    places: list[str] | None = None,
) -> list[dict[str, Any]]:
    people = People(db)
    reader = track.Reader(db, user_id)
    can_track = "track.view" in reader.grants
    output = []
    for stage, title in STAGES:
        cases = drill(db, stage, today, calendar, None, location, min_age=min_age, places=places)
        if not cases:
            continue
        owners = {
            r["no"]: people.display(people(r["owner"]))
            for r in _rows(
                db,
                f"select * from ({CASE_OWNERS[stage]}) x where no = any(:nos)",  # noqa: S608
                nos=[row["id"] for row in cases],
            )
        }
        for row in cases:
            no = row["id"]
            link = (
                f"#/track/{quote(no, safe='')}?view=document"
                if (can_track and reader.can_read(CASE_RECORDS[stage], no))
                else None
            )
            output.append(
                {**row, "stage": title, "owner": owners.get(no), "next_step": CASE_STEPS[stage], "link": link}
            )
    return output


def approval_summaries(db: Session, stage: str, user_id: int, numbers: list[str]) -> dict[str, dict[str, Any]]:
    """The current approval step for a drill-down, read in one query under the record's permissions."""
    if not numbers or stage not in {"request_approval", "po_approval"}:
        return {}
    request = stage == "request_approval"
    table, steps, foreign = (
        ("request", "approval_step", "request_no") if request else ("po", "po_approval_step", "po_no")
    )
    fields = (
        "s.reminded_at, s.route_reason, null as hold_reason"
        if request
        else "null as reminded_at, null as route_reason, x.hold_reason"
    )
    department = "x.department_code" if request else "null::text"
    actions = (
        ["request.view", "audit.view"]
        if request
        else ["po.approve", "po.create", "po.send", "grn.create", "invoice.view", "audit.view"]
    )
    facts = _rows(
        db,
        f"""
        select x.no, x.status, {fields}, coalesce(d.name, a.name) as owner
        from {table} x
        left join lateral (
            select s.* from {steps} s
            where s.{foreign} = x.no and s.round = x.approval_round and s.status = 'pending'
            order by s.step limit 1
        ) s on true
        left join org_user a on a.code = s.approver
        left join org_user d on d.code = s.delegate
        where x.no = any(:nos) and exists (
            select 1 from user_role ur join role_permission rp on rp.role = ur.role
            where ur.user_id = :user_id and rp.action = any(:actions)
              and (ur.scope_location is null or ur.scope_location = x.ship_to_location)
              and (ur.scope_department is null or ur.scope_department = {department})
        )
        """,  # noqa: S608 - fixed SQL fragments
        nos=numbers,
        user_id=user_id,
        actions=actions,
    )
    return {row.pop("no"): row for row in facts}


# ---- the KPIs ---------------------------------------------------------------------------------

CYCLE_STAGES = [
    ("approval", "Request raised to request approved"),
    ("ordering", "Request approved to order created"),
    ("po_approval", "Order created to order approved"),
    ("dispatch", "Order approved to order sent"),
    ("delivery", "Order sent to goods received"),
    ("invoicing", "Goods received to invoice received"),
    ("payment", "Invoice received to payment"),
    ("total", "Request raised to payment"),
]


def cycle_times(db: Session, calendar: BusinessCalendar) -> dict[str, dict[str, Any]]:
    """Working days spent in each stage, over the requests that have been paid in full."""
    per_stage: dict[str, list[int]] = defaultdict(list)
    cases = _rows(
        db,
        "select r.no, r.created_at, r.decided_at, min(po.created_at) as po_created, max(po.approved_at) as po_approved, "
        "min(po.sent_at) as sent, array_agg(po.no) as pos from request r "
        "join po_request pr on pr.request_no = r.no join po on po.no = pr.po_no "
        "where po.status <> 'cancelled' group by r.no, r.created_at, r.decided_at",
    )
    for c in cases:
        inv = _rows(
            db,
            "select min(i.received_at) as invoiced, max(i.paid_on) as paid, bool_and(i.status = 'paid') as all_paid, count(*) as n "
            "from invoice i where i.type = 'invoice' and i.status <> 'cancelled' and exists "
            "(select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = any(:pos))",
            pos=c["pos"],
        )[0]
        if not inv["n"] or not inv["all_paid"]:
            continue
        received = db.execute(
            text("select min(gate_entry_at) from goods_receipt where po_no = any(:p)"), {"p": c["pos"]}
        ).scalar()
        marks = {
            "created": _d(c["created_at"]), "approved": _d(c["decided_at"]) if c["decided_at"] else None,
            "po_created": _d(c["po_created"]), "po_approved": _d(c["po_approved"]) if c["po_approved"] else None,
            "sent": _d(c["sent"]) if c["sent"] else None, "received": _d(received) if received else None,
            "invoiced": _d(inv["invoiced"]), "paid": inv["paid"],
        }  # fmt: skip
        for name, a, b in (
            ("approval", "created", "approved"), ("ordering", "approved", "po_created"), ("po_approval", "po_created", "po_approved"),
            ("dispatch", "po_approved", "sent"), ("delivery", "sent", "received"), ("invoicing", "received", "invoiced"),
            ("payment", "invoiced", "paid"), ("total", "created", "paid"),
        ):  # fmt: skip
            if marks[a] is not None and marks[b] is not None:
                per_stage[name].append(rules.working_days_between(marks[a], marks[b], calendar))
    return {
        key: {
            "label": label,
            "cases": len(per_stage[key]),
            "median": _s(rules.median(per_stage[key])),
            "p90": _s(rules.percentile_90(per_stage[key])),
        }
        for key, label in CYCLE_STAGES
    }


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def purchasing_figures(
    db: Session,
    locations: list[str] | None,
    start: date,
    end: date,
    *,
    top_suppliers: bool = False,
    breakdown: bool = True,
) -> dict[str, Any]:
    lines = placed_lines(db, locations, start, end)
    orders = sorted({line["no"] for line in lines})
    touchless = (
        set(db.execute(text("select no from po where no = any(:orders) and touchless"), {"orders": orders}).scalars())
        if orders
        else set()
    )
    total = sum((line["taxable"] for line in lines), D(0))
    contract = sum((line["taxable"] for line in lines if line["source"] == "contract"), D(0))
    automated = sum((line["taxable"] for line in lines if line["no"] in touchless), D(0))
    spend: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        spend[line["ordered_on"].strftime("%Y-%m")] += line["taxable"]
    history = scoring.histories(db, end, start=start, locations=locations)
    delivered = sum(h.receipts for h in history.values())
    on_time = sum(h.on_time for h in history.values())
    realised = _rows(
        db,
        """
        with realised as (
            select coalesce(c.name, 'Uncategorised') as category, coalesce(u.name, 'Unassigned') as buyer,
                   to_char(m.on_date, 'YYYY-MM') as month, m.amount
            from price_measure m join po p on p.no = m.po_no
              left join item i on i.code = m.item_code
              left join item_category c on c.code = i.category_code
              left join org_user u on u.code = p.buyer
            where m.measure = 'saving_realised' and m.on_date between :start and :end
              and (cast(:locations as text[]) is null or p.ship_to_location = any(:locations))
        )
        select category, buyer, month, sum(amount) as amount from realised
        group by grouping sets ((category), (buyer), (month)) order by 3, 4 desc, 1, 2
        """,
        start=start,
        end=end,
        locations=locations,
    )
    result: dict[str, Any] = {
        "spend": str(round_money(total)) if lines else None,
        "monthly_spend": [
            {"month": month, "amount": str(round_money(value))} for month, value in sorted(spend.items())
        ],
        "contract_pct": _s(rules.share(contract, total)),
        "orders": len(orders),
        "touchless": len(touchless),
        "touchless_value": str(round_money(automated)) if touchless else None,
        "touchless_pct": _s(rules.share(len(touchless), len(orders))),
        "on_time_pct": _s(rules.share(on_time, delivered)),
        "judged_deliveries": delivered,
        "realised": {
            field: [
                {"label": row[field], "amount": str(round_money(row["amount"]))}
                for row in realised
                if row[field] is not None
            ]
            for field in (("category", "buyer", "month") if breakdown else ("month",))
        },
    }
    if top_suppliers:
        by_supplier: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for line in lines:
            by_supplier[line["supplier_code"], line["supplier_name"]] += line["taxable"]
        scores = scoring.score_all(db, end) if locations is None else {}
        ranked = sorted(by_supplier.items(), key=lambda pair: (-pair[1], pair[0][1], pair[0][0]))
        top = []
        for (code, name), amount in ranked[:5]:
            delivery = history.get(code, scoring.History())
            score = scores.get(code)
            has_evidence = score and (
                score.history.receipts or score.history.acks or score.history.receipt_lines or score.price_items
            )
            top.append(
                {
                    "id": code,
                    "label": name,
                    "amount": str(round_money(amount)),
                    "on_time": _s(rules.share(delivery.on_time, delivery.receipts)),
                    "score": _s(score.total) if score and has_evidence else None,
                }
            )
        result["top_suppliers"] = top
    return result


def stock_cover(db: Session, today: date, places: set[str], item: str | None) -> dict[str, Any]:
    if not places:
        return {"as_of": today, "lines": []}
    usage = replenishment.recent_usage(db, today, places)
    location = next(iter(places)) if len(places) == 1 else None
    standard = (
        db.execute(text("select standard_price from item where code = :item"), {"item": item}).scalar()
        if item
        else None
    )
    positions = []
    for line in stock_levels(db, location=location, item=item):
        if line.location_code not in places:
            continue
        used = usage.get((line.item_code, line.location_code))
        result: dict[str, Any] = {
            "item_code": line.item_code,
            "location_code": line.location_code,
            "days_of_cover": _s(rules.cover_days(line.free, used, USAGE_DAYS)),
        }
        if used is not None and used > 0:
            days = max(D(0), line.free) * USAGE_DAYS / used
            if days <= 14:
                result["runs_out_on"] = today + timedelta(days=ceil(days))
        if item:
            result["projection"] = (
                [
                    {"date": today + timedelta(days=index), "quantity": str(qty)}
                    for index, qty in enumerate(rules.stock_projection(line.free, used, USAGE_DAYS, 14))
                ]
                if used is not None and used > 0
                else []
            )
            result["stock_value"] = (
                str(round_money(line.on_hand * standard)) if standard is not None and standard > 0 else None
            )
        positions.append(result)
    return {"as_of": today, "lines": positions}


def stock_movements(db: Session, today: date, places: set[str], item: str) -> list[dict[str, Any]]:
    data = _rows(
        db,
        """
        select m.id, m.location_code, l.name as location_name, m.date, m.type, m.ref_doc,
               case when m.type in ('receipt', 'transfer_in', 'adjust') then m.qty else -m.qty end as quantity,
               i.base_uom as uom
        from stock_movement m join location l on l.code = m.location_code join item i on i.code = m.item_code
        where m.item_code = :item and m.location_code = any(:places) and m.date <= :today
        order by m.date desc, m.id desc limit 12
        """,
        item=item,
        places=sorted(places),
        today=today,
    )
    return [{**row, "quantity": str(row["quantity"])} for row in data]


def quality_figures(db: Session, today: date, places: set[str]) -> dict[str, Any]:
    data = _rows(
        db,
        """
        select s.code, coalesce(s.trade_name, s.legal_name) as supplier,
               count(*) as inspected, count(*) filter (where g.inspection_status = 'failed') as rejected,
               count(*) filter (where g.accepted_on >= :recent and g.inspection_status = 'passed') as accepted_recent,
               count(*) filter (where g.accepted_on >= :recent) as inspected_recent
        from goods_receipt g join po p on p.no = g.po_no
          join supplier s on s.code = p.supplier_code
        where g.status = 'posted' and g.location_code = any(:places)
          and g.inspected_at is not null and g.inspection_status in ('passed', 'failed')
          and g.accepted_on between :start and :end
        group by s.code, 2 order by 2, s.code
        """,
        places=sorted(places),
        recent=today - timedelta(days=29),
        start=today - timedelta(days=89),
        end=today,
    )
    inspected = sum(row["inspected_recent"] for row in data)
    held = _rows(
        db,
        """
        select count(*) as holds, count(*) filter (where i.standard_price > 0) as priced,
               sum(h.left_qty * i.standard_price) filter (where i.standard_price > 0) as value
        from stock_hold h join item i on i.code = h.item_code
        where h.location_code = any(:places) and h.closed_at is null and h.left_qty > 0
        """,
        places=sorted(places),
    )[0]
    return {
        "accepted_pct": _s(rules.share(sum(row["accepted_recent"] for row in data), inspected)),
        "inspected": inspected,
        "hold_value": _s(round_money(held["value"])) if held["holds"] and held["holds"] == held["priced"] else None,
        "suppliers": [
            {"supplier": row["supplier"], "rejected_pct": _s(rules.share(row["rejected"], row["inspected"]))}
            for row in data
        ],
    }


def kpis(db: Session, calendar: BusinessCalendar) -> dict[str, Any]:
    out: dict[str, Any] = {"cycle_time": cycle_times(db, calendar)}
    # spend under management: order value (before tax) on a contract or an awarded quotation
    managed, contract, total = db.execute(
        text(
            "select coalesce(sum(l.taxable) filter (where l.source in ('contract', 'award')), 0), "
            "coalesce(sum(l.taxable) filter (where l.source = 'contract'), 0), coalesce(sum(l.taxable), 0) "
            "from po_line l join po on po.no = l.po_no where po.status not in ('draft', 'submitted', 'cancelled') and l.status <> 'cancelled'"
        )
    ).one()
    out["spend_under_management"] = {
        "pct": _s(rules.spend_under_management(D(managed), D(total))),
        "contract_pct": _s(rules.share(D(contract), D(total))),
        "total": str(D(total)),
    }
    # savings: potential and realised from the price measures (DF-29, R6.2); never the first quote again
    from p2p.invoices import price_measures  # noqa: PLC0415 - price measures are block 13's

    out["savings"] = price_measures.kpis(db)
    # touchless: reached an order and no person touched the request, its RFQs or its orders
    touched = db.execute(
        text(
            "select count(*) filter (where users = 0), count(*) from (select r.no, (select count(*) from audit_event a where a.actor_type = 'user' and "
            "((a.entity = 'request' and a.entity_id = r.no) or (a.entity = 'po' and a.entity_id in (select po.no from po join po_request pr on pr.po_no = po.no where pr.request_no = r.no)) "
            "or (a.entity = 'rfq' and a.entity_id in (select f.no from rfq f where f.request_no = r.no)))) as users "
            "from request r where exists (select 1 from po_request pr where pr.request_no = r.no "
            "and exists (select 1 from po where po.no = pr.po_no and po.status <> 'cancelled'))) x"
        )
    ).one()
    out["touchless"] = {"requests": int(touched[1]), "pct": _s(rules.share(int(touched[0]), int(touched[1])))}
    # on-time delivery: the first receipt of a line was on or before its promised date
    line_times = _rows(
        db,
        "select (select min("  # noqa: S608 - fixed fragments only
        + IST_DATE % "g.gate_entry_at"
        + ") from gr_line gl join goods_receipt g on g.no = gl.gr_no "
        "where gl.po_no = l.po_no and gl.po_line_no = l.line_no and gl.qty_received > 0) as received, coalesce(l.promised_date, l.need_by) as promised "
        "from po_line l join po on po.no = l.po_no where po.status not in ('draft', 'submitted', 'cancelled')",
    )
    judged = [r for r in line_times if r["received"] is not None and r["promised"] is not None]
    on_time = sum(1 for r in judged if r["received"] <= r["promised"])
    out["on_time_delivery"] = {"lines": len(judged), "pct": _s(rules.share(on_time, len(judged)))}
    # invoice first-pass match: never blocked, not even for a while
    first, matched = db.execute(
        text(
            "select count(*) filter (where not exists (select 1 from match_result m where m.invoice_no = i.no and m.result = 'blocked')), count(*) "
            "from invoice i where i.type = 'invoice' and i.payment_block <> 'duplicate' and exists (select 1 from match_result m where m.invoice_no = i.no)"
        )
    ).one()
    out["first_pass_match"] = {"invoices": int(matched), "pct": _s(rules.share(int(first), int(matched)))}
    # small suppliers paid by the due date
    paid_late = db.execute(
        text(
            "select count(*) filter (where i.paid_on <= i.due_date), count(*) from invoice i join supplier s on s.code = i.supplier_code "
            "where i.type = 'invoice' and i.status = 'paid' and i.paid_on is not null and i.due_date is not null and s.msme_category in ('micro', 'small')"
        )
    ).one()
    out["msme_on_time_payment"] = {
        "invoices": int(paid_late[1]),
        "pct": _s(rules.share(int(paid_late[0]), int(paid_late[1]))),
    }
    out["duplicates_avoided"] = duplicates_avoided(db)
    return out


def duplicates_avoided(db: Session) -> dict[str, Any]:
    """What the duplicate checks stopped: requests that looked like a repeat and were given up (cancelled or rejected) with
    nobody going ahead on a reason, and invoices blocked as a duplicate of one already on file. Count and value of each."""
    req_n, req_value = db.execute(
        text(
            "select count(*), coalesce(sum(r.total_value), 0) from request r where r.status in ('cancelled', 'rejected') "
            "and exists (select 1 from request_check c where c.request_no = r.no and c.kind = 'duplicate') "
            "and not exists (select 1 from request_check c where c.request_no = r.no and c.kind = 'duplicate' and c.override_reason is not null)"
        )
    ).one()
    inv_n, inv_value = db.execute(
        text(
            "select count(*), coalesce(sum(total), 0) from invoice where payment_block = 'duplicate' "
            "and status in ('blocked', 'cancelled')"
        )
    ).one()
    return {
        "requests": {"count": int(req_n), "value": str(D(req_value))},
        "invoices": {"count": int(inv_n), "value": str(D(inv_value))},
        "count": int(req_n) + int(inv_n),
        "value": str(D(req_value) + D(inv_value)),
    }
