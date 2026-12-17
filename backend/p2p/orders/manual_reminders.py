"""A buyer's own reminder to a supplier, sent by the platform at once: "Follow up" (goods due or late) and "Remind"
(order not yet confirmed). One per order per day; the email, its audit row and the history line come from the same write."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import supplier_comms
from p2p.formulas import deliveries
from p2p.formulas.calendar import IST, business_now
from p2p.masters import suppliers as supplier_records
from p2p.orders import delivery_reminders, dispatch, supplier_links
from p2p.platform import audit, emails
from p2p.platform.sod import Actor

ACTION = "po.reminder_sent"
KINDS = ("delivery", "order")


class ReminderError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def last_sent(db: Session, po_numbers: list[str]) -> dict[str, datetime]:
    """When a person last sent each order a reminder."""
    rows = db.execute(
        text("select entity_id, max(at) from audit_event where action = :a and entity_id = any(:n) group by entity_id"),
        {"a": ACTION, "n": po_numbers},
    )
    return {str(no): at for no, at in rows}


def history(db: Session, po_no: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select at, actor_id, after->>'to' as sent_to, after->>'kind' as kind from audit_event "
            "where action = :a and entity_id = :n order by id"
        ),
        {"a": ACTION, "n": po_no},
    ).mappings()
    return [dict(row) for row in rows]


def _delivery_text(db: Session, po: dict[str, Any], contact: tuple[str, str | None], today: date) -> tuple[str, str]:
    lines = [line for line in delivery_reminders.open_lines(db) if line["po_no"] == po["no"]]
    dues = [due for line in lines if (due := deliveries.line_due(line["promised_date"], line["need_by"])[0])]
    if not dues:
        raise ReminderError(f"{po['no']} has nothing outstanding to follow up")
    when = min(dues)
    kind = "overdue" if when < today else "before"
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "Our company"
    subject = (
        f"Overdue delivery: purchase order {po['no']}"
        if kind == "overdue"
        else f"Delivery due {when:%d %b %Y}: purchase order {po['no']}"
    )
    return subject, delivery_reminders._body(po["no"], when, kind, 1, lines, contact[1], str(company), None)


def _order_text(db: Session, tenant: str, po: dict[str, Any], contact: tuple[str, str | None]) -> tuple[str, str]:
    if not dispatch.waiting_ack(po):
        raise ReminderError(f"{po['no']} is not waiting for the supplier's confirmation")
    version = int(po["version"])
    link = supplier_links.url(supplier_links.issue(db, tenant, po["no"], "respond", sent_to=contact[0]))
    body = supplier_comms._chaser_text(db, po["no"], contact[1], version, link, kind="ack")
    return f"Reminder: please accept purchase order {po['no']}" + (f" (version {version})" if version > 1 else ""), body


def send(db: Session, tenant: str, actor: Actor, po_no: str, kind: str) -> str:
    """Email the reminder to the supplier's order contact and return the address. Refused when the order is not in a state
    to chase, the supplier has no contact email, or a reminder already went today."""
    if kind not in KINDS:
        raise ReminderError("kind must be delivery or order", 422)
    row = db.execute(text("select * from po where no = :n for update"), {"n": po_no}).mappings().first()
    if row is None:
        raise ReminderError(f"{po_no} does not exist", 404)
    po = dict(row)
    if po["status"] not in ("sent", "acknowledged", "part_received"):
        raise ReminderError(f"{po_no} is {po['status']}; a reminder goes only to a supplier holding the order")
    today = business_now().astimezone(IST).date()
    if db.execute(
        text("select 1 from audit_event where action = :a and entity_id = :n and after->>'day' = :d limit 1"),
        {"a": ACTION, "n": po_no, "d": today.isoformat()},
    ).first():
        raise ReminderError(f"A reminder for {po_no} was already sent today; the next can go tomorrow")
    contact = supplier_records.order_contact(db, str(po["supplier_code"]))
    if contact is None:
        raise ReminderError("This supplier has no contact email on file. Add one on the supplier page first.")
    subject, body = (
        _delivery_text(db, po, contact, today) if kind == "delivery" else _order_text(db, tenant, po, contact)
    )
    message_id = emails.send_linked_email(
        db, contact[0], subject, body, linked_type="po", linked_ref=po_no, supplier_code=po["supplier_code"]
    )
    audit.record(
        db,
        actor,
        ACTION,
        "po",
        po_no,
        after={"kind": kind, "to": contact[0], "message": message_id, "day": today.isoformat()},
    )
    emails.commit_and_send(db)
    return contact[0]
