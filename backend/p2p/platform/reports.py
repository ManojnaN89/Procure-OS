"""Read-only management reports. All money and measures come from recorded business data."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from p2p.formulas import kpis, ppv
from p2p.formulas.calendar import business_today
from p2p.formulas.money import round_money
from p2p.formulas.scope import Scope
from p2p.orders.spend import placed_lines
from p2p.platform import observation, reference
from p2p.platform.rows import rows
from p2p.sourcing import price_history, price_review
from p2p.suppliers import scoring

NAMES = ("spend", "savings", "supplier-performance", "cycle-times")
GROUPS = ("category", "supplier", "month")


def report(db: Session, user_id: int, name: str, start: date | None, end: date | None, group: str) -> dict[str, Any]:
    locations = observation.manager_locations(db, user_id, "reports.view")
    if name not in NAMES:
        raise HTTPException(404, "Report not found")
    if group not in GROUPS:
        raise HTTPException(422, "Choose category, supplier or month")
    end = end or business_today()
    start = start or end.replace(day=1)
    if start > end:
        raise HTTPException(422, "Start date must be on or before the end date")
    readers = {
        "spend": lambda: _spend(placed_lines(db, locations, start, end), group),
        "savings": lambda: _savings(db, locations, start, end),
        "supplier-performance": lambda: _performance(db, locations, start, end),
        "cycle-times": lambda: _cycles(db, locations, start, end),
    }
    return {"start": start, "end": end, "group": group, "rows": readers[name]()}


def _spend(lines: list[dict[str, Any]], group: str) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    orders: dict[tuple[str, str], set[str]] = defaultdict(set)
    for line in lines:
        key = (
            {
                "category": (line["category"] or "", line["category_name"] or "Uncategorised"),
                "supplier": (line["supplier_code"], line["supplier_name"]),
                "month": (line["ordered_on"].strftime("%Y-%m"), line["ordered_on"].strftime("%b %Y")),
            }
        )[group]
        buckets[key] += line["taxable"]
        orders[key].add(line["no"])
    keys = sorted(buckets) if group == "month" else sorted(buckets, key=lambda key: (-buckets[key], key[1], key[0]))
    return [{"label": key[1], "amount": round_money(buckets[key]), "orders": len(orders[key])} for key in keys]


def market_price(
    db: Session, item: str, uom: str, location: str | None, category: str | None, on: date
) -> Decimal | None:
    if not location:
        return None
    try:
        rule = price_review.rule_for(db, category, on)
    except price_review.ReviewError:
        return None
    market = price_review.counting_markets(db, item, uom, Scope.of([location]), on, rule.evidence_max_age_days)
    if len(market.prices) < rule.min_sources or not market.prices:
        return None
    return min(price for price, _ in market.prices)


def _savings(db: Session, locations: list[str] | None, start: date, end: date) -> list[dict[str, Any]]:
    totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    compared: dict[tuple[str, str], int] = defaultdict(int)
    baselines: dict[tuple[str, str, str | None, str | None, date], tuple[Decimal | None, Decimal | None]] = {}
    for line in placed_lines(db, locations, start, end):
        item, uom, place, category = (line[k] for k in ("item_code", "uom", "ship_to_location", "category"))
        if not item or not uom:
            continue
        on = line["created_on"]
        day = line["ordered_on"].strftime("%Y-%m")
        key = item, uom, place, category, on
        if key not in baselines:
            last = price_history.last_paid_at(db, item, place, uom, on - timedelta(days=1))
            baselines[key] = (last.price if last else None, market_price(db, item, uom, place, category, on))
        for basis, price in zip(("last_price", "market"), baselines[key], strict=True):
            if price is not None:
                totals[day, basis] += ppv.saving(line["qty"], line["unit_price"], price)
                compared[day, basis] += 1
    for row in rows(
        db,
        """
        select to_char(m.on_date, 'YYYY-MM') as month, sum(m.amount) as amount, count(*) as n
        from price_measure m join po p on p.no = m.po_no
        where m.measure = 'saving_realised' and m.on_date between :start and :end
          and (cast(:locations as text[]) is null or p.ship_to_location = any(:locations))
        group by 1
    """,
        start=start,
        end=end,
        locations=locations,
    ):
        totals[row["month"], "realised"] = row["amount"]
        compared[row["month"], "realised"] = row["n"]
    for row in rows(
        db,
        """
        select to_char(coalesce((d.decided_at at time zone 'Asia/Kolkata')::date, a.awarded_on), 'YYYY-MM') as month,
               sum(a.negotiation_saving) as amount, count(*) as n
        from award a join rfq r on r.no = a.rfq_no
        left join award_decision d on d.id = a.decision_id
        where a.negotiation_saving is not null and a.status in ('final', 'approved') and a.lapsed_at is null
          and coalesce((d.decided_at at time zone 'Asia/Kolkata')::date, a.awarded_on) between :start and :end
          and (cast(:locations as text[]) is null or r.delivery_location = any(:locations))
        group by 1
        """,
        start=start,
        end=end,
        locations=locations,
    ):
        totals[row["month"], "negotiated"] = row["amount"]
        compared[row["month"], "negotiated"] = row["n"]
    labels = {
        "last_price": "Last Price Paid",
        "market": "Market Price",
        "realised": "Realised Savings",
        "negotiated": "Negotiated vs. First Quote",
    }
    return [
        {
            "month": date.fromisoformat(month + "-01").strftime("%b %Y"),
            "basis": labels[basis],
            "amount": round_money(total),
            "lines": compared[month, basis],
        }
        for (month, basis), total in sorted(totals.items())
    ]


def _performance(db: Session, locations: list[str] | None, start: date, end: date) -> list[dict[str, Any]]:
    history = scoring.histories(db, end, start=start, locations=locations)
    prior: dict[tuple[str, str, str, str], tuple[str, Decimal]] = {}
    compared: dict[str, int] = defaultdict(int)
    unchanged: dict[str, int] = defaultdict(int)
    suppliers = set(history)
    lines = placed_lines(db, locations, start, end)
    for line in sorted(lines, key=lambda line: (line["sent_at"], line["no"], line["line_no"])):
        code, item, unit, place = (line[k] for k in ("supplier_code", "item_code", "uom", "ship_to_location"))
        suppliers.add(code)
        if not item or not unit:
            continue
        key = code, item, unit, place
        price = line["unit_price"]
        if key in prior:
            previous_order, previous_price = prior[key]
            if previous_order == line["no"]:
                continue
            compared[code] += 1
            unchanged[code] += price == previous_price
        prior[key] = line["no"], price
    names = rows(
        db,
        """select code, coalesce(trade_name, legal_name) as name from supplier
                         where code = any(:codes) order by name, code""",
        codes=sorted(suppliers),
    )
    result = []
    for row in names:
        code = row["code"]
        facts = history.get(code, scoring.History())
        result.append(
            {
                "supplier": row["name"],
                "on_time": kpis.share(facts.on_time, facts.receipts),
                "quality": kpis.share(facts.accepted_shares, facts.receipt_lines),
                "price_stability": kpis.share(unchanged[code], compared[code]),
            }
        )
    return result


def _cycles(db: Session, locations: list[str] | None, start: date, end: date) -> list[dict[str, Any]]:
    samples = rows(
        db,
        """
        with first_order as (
            select r.no, r.ship_to_location as location, min(p.sent_at) as finished,
                least(r.created_at, min(d.created_at)) as began
            from request r join po_request pr on pr.request_no = r.no join po p on p.no = pr.po_no
            left join material_request_buy b on b.request_no = r.no
            left join material_request_line ml on ml.id = b.mr_line_id
            left join material_request mr on mr.no = ml.mr_no
            left join production_order d on d.order_no = mr.order_no and d.location_code = mr.location_code
              and (cast(:locations as text[]) is null or d.location_code = any(:locations))
            where p.status <> 'cancelled' and
                (cast(:locations as text[]) is null or
                 (r.ship_to_location = any(:locations) and p.ship_to_location = any(:locations)))
            group by r.no
        ), first_receipt as (
            select p.ship_to_location as location, p.sent_at as began, min(g.gate_entry_at) as finished
            from po p join goods_receipt g on g.po_no = p.no
            where p.status <> 'cancelled' and g.status = 'posted' and
                (cast(:locations as text[]) is null or
                 (p.ship_to_location = any(:locations) and g.location_code = any(:locations)))
            group by p.no
        ), paid as (
            select i.no, min(p.ship_to_location) as location, i.received_on as began, i.paid_on as finished
            from invoice i left join invoice_line l on l.invoice_no = i.no left join po p on p.no = l.po_no
            where i.type = 'invoice' and i.status = 'paid' and i.paid_on between :start and :end
            group by i.no
            having cast(:locations as text[]) is null or
                bool_and(coalesce(p.ship_to_location = any(:locations), false))
        ), milestones as (
            select 'Need to PO' as stage, location, (began at time zone 'Asia/Kolkata')::date as began,
                (finished at time zone 'Asia/Kolkata')::date as finished from first_order
            union all
            select 'PO to Receipt', location, (began at time zone 'Asia/Kolkata')::date,
                (finished at time zone 'Asia/Kolkata')::date from first_receipt
            union all select 'Invoice to Payment', location, began, finished from paid
        )
        select * from milestones where began is not null and finished >= began and finished between :start and :end
    """,
        start=start,
        end=end,
        locations=locations,
    )
    values: dict[str, list[int]] = defaultdict(list)
    calendars = {}
    for sample in samples:
        location = sample["location"]
        if location not in calendars:
            calendars[location] = reference.calendar_for_location(db, location)
        values[sample["stage"]].append(
            kpis.working_days_between(sample["began"], sample["finished"], calendars[location])
        )
    return [
        {
            "stage": key,
            "completed": len(values[key]),
            "median_days": kpis.median(values[key]),
            "p90_days": kpis.percentile_90(values[key]),
        }
        for key in ("Need to PO", "PO to Receipt", "Invoice to Payment")
    ]
