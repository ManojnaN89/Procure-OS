"""Supplier workspace figures from issued orders, delivery history and the document register."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.kpis import share
from p2p.formulas.money import round_money
from p2p.orders.spend import placed_lines
from p2p.platform.rows import rows
from p2p.suppliers import scoring


def directory(db: Session, today: date, supplier: str | None) -> dict[str, Any]:
    month_index = today.year * 12 + today.month - 12
    start = date(month_index // 12, month_index % 12 + 1, 1)
    histories = scoring.histories(db, today, start=start)
    scores = scoring.score_all(db, today)
    documents = rows(
        db,
        """
        select supplier_code, min(expires_on) as next_expiry,
               count(*) filter (where expires_on < :today) as expired,
               count(*) filter (where not verified) as unverified
        from supplier_document group by supplier_code
        """,
        today=today,
    )
    by_code = {row["supplier_code"]: row for row in documents}
    register = rows(
        db,
        "select code, msme_category from supplier where cast(:supplier as text) is null or code = :supplier",
        supplier=supplier,
    )
    entries = []
    for row in register:
        code = row["code"]
        score = scores.get(code)
        history = histories.get(code, scoring.History())
        docs = by_code.get(code)
        expiry = docs["next_expiry"] if docs else None
        on_time = share(history.on_time, history.receipts)
        entries.append(
            {
                "id": code,
                "msme": row["msme_category"],
                "score": str(score.total)
                if score
                and (score.history.receipts or score.history.acks or score.history.receipt_lines or score.price_items)
                else None,
                "on_time_pct": str(on_time) if on_time is not None else None,
                "judged": history.receipts,
                "documents": (
                    "expired"
                    if docs and docs["expired"]
                    else "expiring"
                    if expiry and expiry <= today + timedelta(days=30)
                    else "unverified"
                    if docs and docs["unverified"]
                    else "verified"
                    if docs
                    else None
                ),
                "expires_on": expiry,
            }
        )
    spend: dict[str, Decimal] = defaultdict(Decimal)
    if supplier:
        for line in placed_lines(db, None, start, today):
            if line["supplier_code"] == supplier:
                spend[line["ordered_on"].strftime("%Y-%m")] += line["taxable"]
    return {
        "suppliers": entries,
        "spend": [{"month": month, "amount": str(round_money(value))} for month, value in sorted(spend.items())],
    }
