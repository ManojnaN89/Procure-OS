"""What the MRP run page reads besides the run's own figures: how the run started, why it waits, the orders it answered
with what each needs bought, a summary written from the figures (no model), and the records its release led to.
Read only. The buy lines' estimates and routes are `buy_preview`."""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot_policy
from p2p.approvals import system_requests
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.words import count
from p2p.mrp import release_guard
from p2p.mrp.buy_preview import Buying, rupees
from p2p.receiving import quality_steps

HELD_PREFIX = "Held for Operations: "


def money(value: Decimal) -> str:
    """'Rs 9,44,442.80', 'Rs 5,00,000' (no paise when there are none)."""
    return "Rs " + format_inr(value, symbol=False).removesuffix(".00")


def day(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%d %b").lstrip("0") if iso else ""


def started(run_by: int | None, by: str) -> dict[str, str]:
    """By hand when a person ran it; automatically when the system did (a run by a background job has no person)."""
    return {"by": by if run_by is not None else "Automatic", "mode": "manual" if run_by is not None else "automatic"}


def hold(guard_status: str | None, guard_reason: str | None, limit: str | None, total: Decimal) -> str | None:
    """Why a held run waits, in words: the value limit says both figures, any other check says what it found."""
    if guard_status != "held" or not guard_reason:
        return None
    if limit is not None and total > Decimal(limit):
        return (
            f"Waits because the estimate, {money(total)}, is above the {money(Decimal(limit))} automatic release limit"
        )
    reason = guard_reason.removeprefix(HELD_PREFIX).rstrip(".")
    return f"Waits because {reason}"


def orders(
    db: Session, parameters: dict[str, Any], lines: list[dict[str, Any]], buying: Buying
) -> list[dict[str, Any]]:
    """Each production order of the run with the parts it needs bought and their estimated value. A part shared by two
    orders is counted for each, its value split by the quantity each order takes."""
    listed = parameters.get("orders") or []
    names: dict[str, str] = dict(
        db.execute(
            text("select code, name from item where code = any(:c)"), {"c": [o["product_code"] for o in listed]}
        ).all()
    )
    parts: dict[str, set[int]] = {o["order_no"]: set() for o in listed}
    values: dict[str, Decimal] = {o["order_no"]: Decimal("0.00") for o in listed}
    late: dict[str, bool] = {o["order_no"]: False for o in listed}
    for line in lines:
        fields = buying.lines.get(line["line_no"])
        if fields is None:
            continue
        shares: dict[str, Decimal] = {}
        for peg in line.get("pegs") or []:
            if peg.get("demand_ref") in parts:
                shares[peg["demand_ref"]] = shares.get(peg["demand_ref"], Decimal(0)) + Decimal(peg["qty"])
        whole = sum(shares.values(), Decimal(0))
        value = Decimal(fields["estimate_value"] or 0)
        left = value
        for n, (ref, qty) in enumerate(shares.items(), start=1):
            share = left if n == len(shares) else round_money(value * qty / whole)
            left -= share
            parts[ref].add(line["line_no"])
            values[ref] += share
            late[ref] = late[ref] or fields["late"]
    return [
        {
            **o,
            "product_name": names.get(o["product_code"]) or o["product_code"],
            "parts": len(parts[o["order_no"]]),
            "value": str(values[o["order_no"]]),
            "late": late[o["order_no"]],
        }
        for o in listed
    ]


def summary(
    place: str, lines: list[dict[str, Any]], buying: Buying, rule_days: int | None, reorder_below: str | None
) -> dict[str, Any]:
    """One paragraph from the figures, and what needs attention by fixed rules: the earliest order-by part (with its
    share of the value when it is a quarter or more), the parts that need an RFQ only because no price was paid
    recently, and any part whose order-by date has passed."""
    by_no = {line["line_no"]: line for line in lines}
    bought = buying.lines
    figures = buying.summary()
    total = Decimal(figures["total"])
    orders = len({p["demand_ref"] for ln in lines for p in ln.get("pegs") or [] if p.get("demand_ref")})
    who = "The order" if orders == 1 else f"The {count(orders, 'order')}"
    text_parts = [
        f"{who} at {place} {'needs' if orders == 1 else 'need'} "
        f"{count(len(bought) + len(buying.in_stock), 'bought part')}: "
        f"{len(buying.in_stock)} in stock and {len(bought)} to buy, estimated at {money(total)}."
    ]
    contract, direct, rfq = figures["contract"], figures["direct"], figures["rfq"]
    if contract["lines"]:
        suppliers = ", ".join(contract["suppliers"]) or "the contract supplier"
        text_parts.append(
            f"{count(contract['lines'], 'part')} ({money(Decimal(contract['value']))}) go to {suppliers} at the "
            "contract price once the request is approved."
        )
    if direct["lines"]:
        text_parts.append(
            f"{count(direct['lines'], 'part')} ({money(Decimal(direct['value']))}) are bought directly, without quotes."
        )
    if rfq["lines"]:
        text_parts.append(
            f"{count(rfq['lines'], 'part')} (estimated at {money(Decimal(rfq['value']))}) go out in "
            f"{count(rfq['count'], 'RFQ')}; the real prices come from the quotes, and the Buyer awards each one."
        )
    late = [no for no, f in bought.items() if f["late"]]
    text_parts.append(
        f"{count(len(late), 'part')} {'is' if len(late) == 1 else 'are'} already past the order-by date."
        if late
        else "Every order can be built on time if each part is ordered by its order-by date. Nothing is late today."
    )
    attention: list[dict[str, str]] = []
    dated = sorted((by_no[no]["order_by"], no) for no in bought if by_no[no].get("order_by"))
    if dated:
        first = by_no[dated[0][1]]
        fields = bought[first["line_no"]]
        value = Decimal(fields["estimate_value"] or 0)
        share = int(value * 100 / total) if total else 0
        lead = f" ({first['lead_days']}-day lead time)" if first.get("lead_days") else ""
        attention.append(
            {
                "title": f"{first['item_name']}: {share}% of the value, first deadline"
                if share >= 25
                else f"{first['item_name']}: first deadline",
                "detail": f"Estimated {money(value)} for {format_qty(fields['purchase_qty'])} {fields['purchase_uom']}. "
                f"Must be ordered by {day(first['order_by'])}{lead}.",
            }
        )
    unpaid = [by_no[no]["item_name"] for no, f in bought.items() if f.get("no_recent_price")]
    if unpaid:
        attention.append(
            {
                "title": f"{count(len(unpaid), 'part')} need an RFQ because no price was paid recently",
                "detail": f"Under {reorder_below or 'the reorder limit'}, but no price was paid in the last "
                f"{rule_days or 90} days, so there is no recent price to reorder at: {', '.join(unpaid)}.",
            }
        )
    if late:
        attention.append(
            {
                "title": f"{count(len(late), 'part')} late",
                "detail": "The order-by date has passed for " + ", ".join(by_no[no]["item_name"] for no in late) + ".",
            }
        )
    return {"text": " ".join(text_parts), "attention": attention}


def downstream(db: Session, material_requests: list[str]) -> dict[str, Any]:
    """The purchase requests the released lines became, the RFQs and orders made from those requests, and what came in
    against those orders and passed the quality check."""
    if not material_requests:
        return {"requests": [], "rfqs": [], "pos": [], "quality": quality_steps.steps([])}
    requests = [
        {"no": str(r[0]), "status": str(r[1]), "value": str(r[2]), "lines": int(r[3])}
        for r in db.execute(
            text("""
            select r.no, r.status, r.total_value, (select count(*) from request_line x where x.request_no = r.no)
            from request r where r.no in (
                select b.request_no from material_request_buy b join material_request_line l on l.id = b.mr_line_id
                where l.mr_no = any(:m)
            ) order by r.no
            """),
            {"m": material_requests},
        )
    ]
    numbers = [r["no"] for r in requests]
    rfqs = [
        {"no": str(r[0]), "status": str(r[1])}
        for r in db.execute(
            text("""
            select distinct q.no, q.status from rfq q left join rfq_line l on l.rfq_no = q.no
            where q.request_no = any(:n) or l.request_no = any(:n) order by q.no
            """),
            {"n": numbers},
        )
    ]
    pos = [
        {"no": str(r[0]), "status": str(r[1])}
        for r in db.execute(
            text("""
            select distinct p.no, p.status from po p join po_line l on l.po_no = p.no
            where l.request_no = any(:n) and p.status <> 'cancelled' order by p.no
            """),
            {"n": numbers},
        )
    ]
    quality = quality_steps.steps(quality_steps.for_requests(db, [str(n) for n in numbers]))
    return {"requests": requests, "rfqs": rfqs, "pos": pos, "quality": quality}


def demand_import(db: Session, import_id: Any) -> dict[str, Any] | None:
    """The demand import the run read last (its file, rows loaded and when)."""
    if not import_id:
        return None
    row = (
        db.execute(text("select source, loaded, imported_at from demand_import where id = :i"), {"i": int(import_id)})
        .mappings()
        .first()
    )
    if row is None:
        return None
    return {"source": str(row["source"]), "loaded": int(row["loaded"]), "at": row["imported_at"].isoformat()}


def controls(db: Session, guard_limit: str | None, on: date, total: Decimal) -> dict[str, Any]:
    """The automatic release switch and limit the run was judged by (and whether the estimate is above it), and what
    Autopilot does after release."""
    settings = release_guard.settings_in_force(db)
    policy = autopilot_policy.policy_in_force(db, on)
    limit = guard_limit or settings[release_guard.VALUE]
    return {
        "auto_release": settings[release_guard.AUTO] == "true",
        "release_limit": str(Decimal(limit)),
        "release_limit_words": rupees(Decimal(limit)),
        "above_limit": total > Decimal(limit),
        "autopilot": bool(policy.enabled),
        "autopilot_limit": str(policy.autopilot_limit),
        "autopilot_limit_words": rupees(Decimal(policy.autopilot_limit)),
        "requests_need_approval": system_requests.need_approval(db),
    }
