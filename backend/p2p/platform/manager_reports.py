"""The Purchase Manager's reports: spend, suppliers, time from request to order, contract compliance. Read only.

Every figure is counted from issued orders, receipts and requests (nothing is estimated); the period and the plant come
from the caller, and a manager sees only the places their role covers (`observation.manager_locations`). Savings are in
`orders/savings.py`, the team's work in `platform/team_work.py`.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import kpis
from p2p.formulas.fy import fy_bounds
from p2p.formulas.report_shapes import month_key, months_between, top_with_other
from p2p.orders.spend import placed_lines
from p2p.platform import observation, permissions, reference, settings
from p2p.platform.rows import rows as _rows
from p2p.suppliers import scoring

PERIODS = ("fy", "90", "custom")
ZERO = Decimal("0.00")


class ReportError(Exception):
    status = 422


def window(period: str, start: date | None, end: date | None, today: date) -> tuple[date, date]:
    """This financial year to today, the last 90 days, or a custom range (both dates, start on or before end)."""
    if period == "fy":
        return fy_bounds(today)[0], today
    if period == "90":
        return today - timedelta(days=89), today
    if period != "custom" or start is None or end is None:
        raise ReportError("Choose this financial year, the last 90 days, or a custom range with both dates.")
    if start > end:
        raise ReportError("The start date must be on or before the end date.")
    return start, end


def allowed_places(db: Session, user_id: int) -> list[str] | None:
    """The plants this login's roles let them read reports for: None for all. A plant head, purchase manager or director
    is placed by their tier (`observation.manager_locations`); a login whose role is named only in the company's role list
    (the demo's Manager) by the places its roles are scoped to."""
    try:
        return observation.manager_locations(db, user_id, "reports.view")
    except HTTPException:
        pass
    scopes = set(
        db.execute(
            text(
                "select r.scope_location from user_role r join role_permission p on p.role = r.role "
                "where r.user_id = :u and p.action = 'reports.view' and r.scope_department is null"
            ),
            {"u": user_id},
        ).scalars()
    )
    if not scopes:
        raise permissions.refused("reports.view")
    return None if None in scopes else sorted(code for code in scopes if code is not None)


def places(allowed: list[str] | None, plant: str | None) -> list[str] | None:
    """The plants a report counts: the one asked for (only when the manager's role covers it), else all they may see."""
    if not plant:
        return allowed
    if allowed is not None and plant not in allowed:
        raise ReportError("That plant is outside your role.")
    return [plant]


def plants(db: Session, allowed: list[str] | None) -> list[dict[str, str]]:
    found = _rows(
        db,
        "select code, name from location where is_stock_location or code in (select ship_to_location from po) order by name",
    )
    return [{"code": r["code"], "name": r["name"]} for r in found if allowed is None or r["code"] in allowed]


# ---- spend ----------------------------------------------------------------------------------------------------------------


def spend(db: Session, locations: list[str] | None, start: date, end: date) -> dict[str, Any]:
    """Order value before GST by supplier and by category: the ten biggest of each, then "Other"."""
    lines = placed_lines(db, locations, start, end)
    by_supplier: dict[str, Decimal] = defaultdict(Decimal)
    by_category: dict[str, Decimal] = defaultdict(Decimal)
    for line in lines:
        by_supplier[line["supplier_name"]] += Decimal(line["taxable"])
        by_category[line["category_name"] or "Uncategorised"] += Decimal(line["taxable"])

    def shape(totals: dict[str, Decimal], one: str, many: str) -> list[dict[str, Any]]:
        rows = top_with_other(list(totals.items()))
        for row in rows:
            row["amount"] = str(Decimal(str(row["amount"])).quantize(ZERO))
            row["share"] = None if row["share"] is None else str(row["share"])
            if row["label"] == "Other":
                row["label"] = f"Other ({row['count']} {one if row['count'] == 1 else many})"
        return rows

    return {
        "total": str(sum(by_supplier.values(), ZERO).quantize(ZERO)),
        "suppliers": shape(by_supplier, "supplier", "suppliers"),
        "categories": shape(by_category, "category", "categories"),
    }


# ---- suppliers ------------------------------------------------------------------------------------------------------------


def suppliers(db: Session, locations: list[str] | None, start: date, end: date) -> dict[str, Any]:
    """On-time and rejection share per supplier over the period, worst on-time first, against the target line."""
    target = settings.number(db, "supplier_on_time_target_pct", "95")
    history = scoring.histories(db, end, start=start, locations=locations)
    names = {
        r["code"]: r["name"]
        for r in _rows(
            db,
            "select code, coalesce(trade_name, legal_name) as name from supplier where code = any(:c)",
            c=sorted(history),
        )
    }
    out = []
    for code, h in history.items():
        on_time = kpis.share(h.on_time, h.receipts)
        quality = kpis.share(h.accepted_shares, h.receipt_lines)
        if on_time is None and quality is None:
            continue
        out.append(
            {
                "code": code, "name": names.get(code, code),
                "on_time": None if on_time is None else str(on_time),
                "rejection": None if quality is None else str(Decimal(100) - quality),
                "deliveries": h.receipts, "late": h.receipts - h.on_time,
            }
        )  # fmt: skip
    out.sort(key=lambda r: (r["on_time"] is None, Decimal(r["on_time"] or 0), r["name"]))
    return {"target": str(target), "rows": out}


# ---- time from request to order ---------------------------------------------------------------------------------------------


def request_to_order(
    db: Session, locations: list[str] | None, start: date, end: date, *, buyer: str | None = None
) -> list[dict[str, Any]]:
    """For each order sent in the period: working days from the request being submitted (the earliest of the requests
    it serves) to the order being sent, counted on the order's own place's calendar."""
    found = _rows(
        db,
        """
        select p.no, p.buyer, p.ship_to_location as place, (p.sent_at at time zone 'Asia/Kolkata')::date as sent_on,
               (min(r.submitted_at) at time zone 'Asia/Kolkata')::date as began
        from po p join po_request pr on pr.po_no = p.no join request r on r.no = pr.request_no
        where p.sent_at is not null and p.status <> 'cancelled' and r.submitted_at is not null
          and (p.sent_at at time zone 'Asia/Kolkata')::date between :start and :end
          and (cast(:locations as text[]) is null or p.ship_to_location = any(:locations))
          and (cast(:buyer as text) is null or p.buyer = :buyer)
        group by p.no, p.buyer, p.ship_to_location, p.sent_at order by p.sent_at, p.no
        """,
        start=start,
        end=end,
        locations=locations,
        buyer=buyer,
    )
    calendars: dict[str, Any] = {}
    out = []
    for r in found:
        place = r["place"]
        if place not in calendars:
            calendars[place] = reference.calendar_for_location(db, place)
        out.append({"po_no": r["no"], "buyer": r["buyer"], "sent_on": r["sent_on"],
                    "days": kpis.working_days_between(r["began"], r["sent_on"], calendars[place])})  # fmt: skip
    return out


def cycle(db: Session, locations: list[str] | None, start: date, end: date) -> dict[str, Any]:
    """The monthly median of working days from request submitted to order sent, and the median of the whole period."""
    samples = request_to_order(db, locations, start, end)
    by_month: dict[str, list[int]] = defaultdict(list)
    for s in samples:
        by_month[month_key(s["sent_on"])].append(s["days"])
    months = []
    for month in months_between(start, end):
        median = kpis.median(by_month[month])
        months.append(
            {"month": month, "median": None if median is None else str(median), "orders": len(by_month[month])}
        )
    overall = kpis.median([s["days"] for s in samples])
    return {"months": months, "median": None if overall is None else str(overall), "orders": len(samples)}


# ---- contract compliance ----------------------------------------------------------------------------------------------------


def compliance(db: Session, locations: list[str] | None, start: date, end: date) -> dict[str, Any]:
    """Order value before GST per month, on a contract (the line took its price from one) and off it."""
    on: dict[str, Decimal] = dict.fromkeys(months_between(start, end), ZERO)
    off: dict[str, Decimal] = dict.fromkeys(months_between(start, end), ZERO)
    for line in placed_lines(db, locations, start, end):
        bucket = on if line["source"] == "contract" else off
        bucket[month_key(line["ordered_on"])] += Decimal(line["taxable"])
    months = []
    for month in on:
        total = on[month] + off[month]
        months.append({"month": month, "on": str(on[month].quantize(ZERO)), "off": str(off[month].quantize(ZERO)),
                       "share": None if not total else str(kpis.share(on[month], total))})  # fmt: skip
    all_on, all_off = sum(on.values(), ZERO), sum(off.values(), ZERO)
    return {
        "months": months,
        "on": str(all_on.quantize(ZERO)),
        "off": str(all_off.quantize(ZERO)),
        "share": None if not (all_on + all_off) else str(kpis.share(all_on, all_on + all_off)),
    }
