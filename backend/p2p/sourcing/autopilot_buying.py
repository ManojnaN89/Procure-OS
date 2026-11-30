"""Portal quote ingestion, stub until step 7 merges."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.orders import quotes
from p2p.platform.sod import Actor


def accept_quote(
    db: Session,
    tenant: str,
    rfq_no: str,
    supplier_code: str,
    *,
    actor: Actor,
    source: str,
    source_ref: str,
    lines: list[dict[str, Any]],
    evidence: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    if source != "portal":
        raise quotes.QuoteError("The local adapter requires a reviewed portal quote")
    inputs = [
        quotes.QuoteLineInput(
            line["line_no"],
            Decimal(line["unit_price"]),
            gst_rate=Decimal(line["gst_rate"]),
            qty=Decimal(line["qty"]),
            delivery_days=line["lead_days"],
        )
        for line in lines
    ]
    number = quotes.enter_portal_quote(
        db,
        rfq_no,
        quotes.QuoteInput(
            supplier_code=supplier_code,
            lines=inputs,
            channel=source,
            contact_id=evidence["contact_id"],
            sender_address=evidence["email"],
            received_on=now.astimezone(IST).date(),
        ),
        actor,
        now=now,
    )
    return {"quote_no": number, "draft_id": evidence["draft_id"], "status": "submitted", "reasons": []}
