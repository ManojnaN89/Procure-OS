"""Every invoice accepted automatically within the price tolerance, however small (owner decision 3 Dec).

Read only, from the audit log: the match writes one `invoice.within_tolerance` row per acceptance, with the reason in
words and the figures (`after`: po, amount, pct, order_value, supplier, tolerance_version).
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST


def accepted(db: Session, on_from: date, on_to: date) -> dict[str, Any]:
    """The acceptances on business dates from `on_from` to `on_to` (both included), newest first, with each month's
    count and total."""
    rows = db.execute(
        text("""
            select a.at, a.entity_id as invoice, a.reason, a.rule_version, a.after,
                   coalesce(s.trade_name, s.legal_name, a.after->>'supplier') as supplier_name
            from audit_event a left join supplier s on s.code = a.after->>'supplier'
            where a.action = 'invoice.within_tolerance' and a.at >= :start and a.at < :end
            order by a.at desc, a.id desc
        """),
        {
            "start": datetime.combine(on_from, time(0), IST),
            "end": datetime.combine(on_to + timedelta(days=1), time(0), IST),
        },
    ).mappings()
    items: list[dict[str, Any]] = []
    months: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "total": Decimal(0)})
    for r in rows:
        after = r["after"] or {}
        day = r["at"].astimezone(IST).date()
        amount = Decimal(str(after.get("amount") or 0))
        items.append(
            {
                "on": day.isoformat(),
                "invoice": r["invoice"],
                "supplier": after.get("supplier"),
                "supplier_name": r["supplier_name"],
                "po": after.get("po") or [],
                "amount": str(amount),
                "pct": after.get("pct"),
                "rule": r["rule_version"],
                "reason": r["reason"],
            }
        )
        month = months[f"{day:%Y-%m}"]
        month["count"] += 1
        month["total"] += amount
    return {
        "from": on_from.isoformat(),
        "to": on_to.isoformat(),
        "items": items,
        "months": [{"month": m, "count": v["count"], "total": str(v["total"])} for m, v in sorted(months.items())],
    }
