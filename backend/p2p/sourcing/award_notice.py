"""Telling the suppliers who quoted and won nothing (an operational RFQ, when the buyer ticks the box at the award).

One short polite email each, fixed words (sourcing/templates.py): no price, no winner, no reason. A supplier that won any
part of any line gets none. Queued in the award's transaction through the email outbox and audited with the Message-ID,
which the RFQ's activity shows. Nothing is sent twice for the same RFQ and supplier. No model writes the words.
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.orders.quotes import LIVE
from p2p.platform import audit, email_layout, outbox
from p2p.platform.sod import Actor
from p2p.sourcing import templates
from p2p.sourcing.award_letters import _contact, _names

ACTION = "rfq.suppliers_told"


def losers(db: Session, rfq_no: str) -> list[str]:
    """Suppliers with a quote on the RFQ and no live award on any of its lines, not told before."""
    return [
        str(r[0])
        for r in db.execute(
            text(
                "select distinct q.supplier_code from quote q where q.rfq_no = :n "  # noqa: S608 - LIVE is a fixed fragment
                "and q.supplier_code not in (select supplier_code from award where rfq_no = :n "
                f"and lapsed_at is null and {LIVE}) "  # a lapsed award is not a win
                "and not exists (select 1 from audit_event e where e.action = :a and e.entity = 'rfq' "
                "and e.entity_id = :n and jsonb_exists(e.after -> 'sent', q.supplier_code)) order by 1"
            ),
            {"n": rfq_no, "a": ACTION},
        )
    ]


def tell_others(db: Session, actor: Actor, rfq_no: str) -> dict[str, str]:
    """Queue the note to each losing supplier that has an email address; returns supplier to Message-ID. The audit row
    also lists who was skipped and why. Does not commit."""
    company, _ = _names(db)
    subject = f"Your quotation for {rfq_no}"
    sent: dict[str, str] = {}
    skipped: dict[str, str] = {}
    for supplier in losers(db, rfq_no):
        contact, email = _contact(db, supplier)
        if not email:
            skipped[supplier] = "no email address on file"
            continue
        body = templates.render(
            templates.NOT_AWARDED, {"contact": contact or "Sir or Madam", "company": company, "reference": rfq_no}
        )
        sent[supplier] = outbox.queue_email(
            db, to=email, subject=subject, body=body, html=email_layout.text_email(subject, body),
            linked_type="award", linked_ref=rfq_no, supplier_code=supplier,
        )  # fmt: skip
    if sent or skipped:
        audit.record(
            db, actor, ACTION, "rfq", rfq_no, after={"sent": sent, "skipped": skipped},
            reason="the buyer chose to tell the suppliers that won nothing",
        )  # fmt: skip
    return sent
