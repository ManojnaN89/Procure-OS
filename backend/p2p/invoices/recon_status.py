"""How many of the four reconciliation checks are done for the last month that has ended. Nothing is stored: each
check reads what its own tab shows, and is done only when there is something to check and nothing is left open.

- Supplier statements: a statement covers the month, and no line on any of them is unmatched and unexplained.
- GST credit check: every registered GSTIN has a current GSTR-2B comparison for the month, with no difference left.
- Goods received, no invoice: no order line is received and not invoiced at the month end.
- Bank reconciliation: the bank statement has lines in the month, and none dated by its end is still open.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import reconciliation as rules
from p2p.invoices import reconciliation

CHECKS = (
    ("statements", "Supplier statements"),
    ("gst", "GST credit check"),
    ("goods", "Goods received, no invoice"),
    ("bank", "Bank reconciliation"),
)


def _statements(db: Session, start: date, end: date) -> bool:
    row = db.execute(
        text(
            "select count(distinct v.id), count(l.id) filter (where l.outcome <> 'matched' and l.resolved_by is null) "
            "from vendor_statement v left join vendor_statement_line l on l.statement_id = v.id "
            "where v.period_from <= :e and v.period_to >= :s"
        ),
        {"s": start, "e": end},
    ).one()
    return bool(row[0]) and not row[1]


def _gst(db: Session, period: str) -> bool:
    registered = db.execute(text("select count(*) from gst_registration")).scalar_one()
    if not registered:
        return False
    imports = (
        db.execute(text("select outcomes from gstr2b_import where period = :p and current"), {"p": period})
        .scalars()
        .all()
    )
    if len(imports) < registered:
        return False
    return all(sum(v for k, v in (o or {}).items() if k != "matched") == 0 for o in imports)


def _goods(db: Session, end: date) -> bool:
    return not any(line["not_invoiced"] for line in reconciliation.received_vs_invoiced(db, end)["lines"])


def _bank(db: Session, start: date, end: date) -> bool:
    row = db.execute(
        text(
            "select count(*) filter (where value_date between :s and :e), "
            "count(*) filter (where status = 'open' and value_date <= :e) from bank_statement_line"
        ),
        {"s": start, "e": end},
    ).one()
    return bool(row[0]) and not row[1]


def status(db: Session, today: date) -> dict[str, Any]:
    period, start, end = rules.last_ended_month(today)
    done = {
        "statements": _statements(db, start, end), "gst": _gst(db, period),
        "goods": _goods(db, end), "bank": _bank(db, start, end),
    }  # fmt: skip
    return {
        "period": period,
        "checks": [{"key": key, "label": label, "done": done[key]} for key, label in CHECKS],
        "done": sum(done.values()),
        "total": len(CHECKS),
    }
