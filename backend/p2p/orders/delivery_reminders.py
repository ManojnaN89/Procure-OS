"""Reminders and buyer handoff for each version and delivery date group."""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.formulas import deliveries
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_qty
from p2p.masters import suppliers as supplier_records
from p2p.orders import autopilot_followup, dispatch_notes, supplier_links
from p2p.platform import audit, emails, outbox, reference, routing, tasks, worker
from p2p.platform.sod import Actor
from p2p.receiving import kinds

log = logging.getLogger(__name__)
JOB = "delivery_reminders"
RUN_AT = time(9, 15)  # India time
ACTOR = Actor("service", "delivery-reminders")


@dataclass
class ReminderResult:
    sent: list[tuple[str, str, int]] = field(default_factory=list)  # (po_no, kind, number)
    failed: list[tuple[str, str]] = field(default_factory=list)
    stopped: str | None = None
    stops: list[tuple[str, str]] = field(default_factory=list)


def open_lines(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            f"""
        select l.po_no, p.version, p.ship_to_location, p.supplier_code, l.line_no, l.item_code,
               l.description, l.uom, l.qty, l.received_qty, l.promised_date, l.need_by,
               greatest(l.qty - l.received_qty - coalesce(l.short_closed_qty, 0), 0) as remaining,
               coalesce(shipping.qty, 0) as shipped, coalesce(shipping.covered, 0) as covered, shipping.eta,
               coalesce(pending.qty, 0) as pending_inspection
        from po_line l join po p on p.no = l.po_no
        {kinds.SERVICE_JOINS}
        {dispatch_notes.SHIPMENT_JOIN}
        left join lateral (
            select sum(g.qty_received) as qty from gr_line g join goods_receipt r on r.no = g.gr_no
            where g.po_no = l.po_no and g.po_line_no = l.line_no and r.status <> 'reversed'
              and g.qty_accepted is null and r.inspection_status = 'pending'
        ) pending on true
        where p.status in ('sent', 'acknowledged', 'part_received')
          and l.status in ('open', 'part_received') and l.received_qty < l.qty
          and coalesce(l.promised_date, l.need_by) is not null and ({kinds.IS_SERVICE}) is not true
        order by l.po_no, l.line_no
        """  # noqa: S608 - fixed service classification
        )
    ).mappings()
    return [dict(row) for row in rows]


def _sent(db: Session, po_no: str, version: int, kind: str, due: date) -> tuple[list[datetime], bool]:
    rows = db.execute(
        text("""
        select r.sent_at, e.status from delivery_reminder r
        left join email_message e on e.message_id = r.message_id
        where r.po_no = :p and r.po_version = :v and r.kind = :k and r.promised_date = :d
        order by r.number
    """),
        {"p": po_no, "v": version, "k": kind, "d": due},
    ).all()
    return [when for when, _ in rows], any(status == "queued" for _, status in rows)


def due_reminders(
    db: Session, as_of: date, *, legacy: bool = False
) -> list[tuple[str, date, str, int, list[dict[str, Any]]]]:
    policy = autopilot_followup.policy_in_force(db, as_of)
    groups: dict[tuple[str, int, date], list[dict[str, Any]]] = {}
    for line in open_lines(db):
        when, _ = deliveries.line_due(line["promised_date"], line["need_by"])
        if when is not None and line["remaining"] > line["pending_inspection"]:
            groups.setdefault((line["po_no"], line["version"], when), []).append(line)
    due: list[tuple[str, date, str, int, list[dict[str, Any]]]] = []
    for (po_no, version, when), lines in groups.items():
        calendar = reference.calendar_for_location(db, lines[0]["ship_to_location"])
        if not calendar.is_working_day(as_of):
            continue
        unshipped = [ln for ln in lines if ln["covered"] < ln["received_qty"] + ln["remaining"]]
        if unshipped and deliveries.before_reminder_due(when, policy["delivery_reminder_before_days"], as_of, calendar):
            if not _sent(db, po_no, version, "before", when)[0]:
                due.append((po_no, when, "before", 1, unshipped))
        if legacy and any(ln["received_qty"] for ln in lines):
            continue
        sent, pending = _sent(db, po_no, version, "overdue", when)
        if pending:
            continue
        every = policy["delivery_overdue_every_days"]
        slot = deliveries.overdue_reminder_on(
            when, len(sent) + 1, max(1, policy["delivery_overdue_after_days"]), every, calendar
        )
        if sent:
            slot = max(slot, calendar.add_working_days(sent[-1].astimezone(IST).date(), every))
        if as_of >= slot:
            kind = "stop" if len(sent) >= policy["delivery_overdue_max"] else "overdue"
            if not legacy or kind != "stop":
                due.append((po_no, when, kind, len(sent) + 1, lines))
    return due


def _body(
    po_no: str, when: date, kind: str, number: int, lines: list[dict[str, Any]], contact: str | None, company: str,
    link: str | None,
) -> str:  # fmt: skip
    rows = "\n".join(
        f"  {ln['line_no']}. {ln['description']}: {format_qty(Decimal(ln['remaining']) - Decimal(ln['pending_inspection']))} {ln['uom'] or ''}".rstrip()
        for ln in lines
    )
    if kind == "before":
        head = f"This is a reminder that the goods below on purchase order {po_no} are due on {when:%d %b %Y}."
        ask = "Please make sure they reach us by then, or tell us at once if they will be late."
    else:
        head = f"The goods below on purchase order {po_no} were due on {when:%d %b %Y} and have not arrived" + (
            f" (reminder {number})." if number > 1 else "."
        )
        ask = "Please tell us by return when they will be delivered."
    record = f"\n\nWhen you ship, please record the dispatch here:\n{link}" if link else ""
    return (
        f"Dear {contact or 'Sir or Madam'},\n\n{head}\n\n{rows}\n\n{ask}{record}\n\nRegards,\nProcurement, {company}\n"
    )


def run(
    db: Session, tenant: str | None = None, *, as_of: date, now: datetime | None = None, dry_run: bool = False
) -> ReminderResult:
    """Send every reminder due on the date. With a tenant, each email carries a link to record the dispatch."""
    result = ReminderResult()
    if autonomy.switch_is_on(db):
        result.stopped = "the kill switch is on"
        return result
    tenant = tenant or outbox.tenant_of(db)
    if not dry_run:
        autopilot_followup.close_superseded_tasks(db)
    now = datetime.combine(as_of, (now or datetime.now(UTC)).astimezone(IST).timetz())
    policy = autopilot_followup.policy_in_force(db, as_of)
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "Our company"
    legacy = not autopilot_followup.managed(db, as_of)
    for po_no, when, kind, number, lines in due_reminders(db, as_of, legacy=legacy):
        if dry_run:
            result.sent.append((po_no, kind, number))
            continue
        version = int(lines[0]["version"])
        po = dict(db.execute(text("select * from po where no = :p for update"), {"p": po_no}).mappings().one())
        if int(po["version"]) != version:
            continue
        current = next(
            (group for group in due_reminders(db, as_of, legacy=legacy) if group[:4] == (po_no, when, kind, number)),
            None,
        )
        if current is None:
            continue
        lines = current[4]
        autopilot_followup.close_delivery_tasks(db, po_no, version)
        if kind == "stop":
            if tenant and _handoff(db, tenant, po, when, now):
                result.stops.append((po_no, "late_delivery"))
            continue
        obligation = f"{po_no}:{when}:{kind}"
        decision = None
        if not legacy:
            decision = autopilot_followup.gate(
                db,
                tenant,
                "delivery.remind",
                po,
                now=now,
                obligation=obligation,
                attempt_key=f"delivery:{po_no}:{version}:{when}:{kind}:{number}:{as_of}",
                facts={"authenticated": True, "policy_revision": policy["revision"], "due_on": when},
            )
            if not decision["allowed"]:
                result.stops.append((po_no, str(decision["reason_code"])))
                db.commit()
                continue
        supplier = po["supplier_code"]
        contact = supplier_records.order_contact(db, str(supplier))
        if contact is None:
            result.failed.append((po_no, kind))
            continue
        inserted = db.execute(
            text(
                "insert into delivery_reminder (po_no, kind, promised_date, number, sent_to, sent_at, po_version, policy_revision) "
                "values (:p, :k, :d, :n, :t, :at, :v, :r) on conflict do nothing returning id"
            ),
            {
                "p": po_no,
                "k": kind,
                "d": when,
                "n": number,
                "t": contact[0],
                "at": now,
                "v": version,
                "r": policy["revision"],
            },
        ).first()
        if inserted is None:  # another run sent it first
            db.rollback()
            continue
        link = supplier_links.url(supplier_links.issue(db, tenant, po_no, "dispatch")) if tenant else None
        subject = (
            f"Delivery due {when:%d %b %Y}: purchase order {po_no}"
            if kind == "before"
            else f"Overdue delivery: purchase order {po_no}"
        )
        audit.record(
            db, ACTOR, "po.delivery_reminder", "po", po_no,
            after={"kind": kind, "number": number, "date": when, "to": contact[0]},
        )  # fmt: skip
        message_id = emails.send_linked_email(
            db, contact[0], subject, _body(po_no, when, kind, number, lines, contact[1], str(company), link),
            linked_type="po", linked_ref=po_no, supplier_code=po["supplier_code"],
        )  # fmt: skip
        db.execute(
            text("update delivery_reminder set message_id = :m where id = :i"), {"m": message_id, "i": inserted[0]}
        )
        if decision is not None:
            autopilot_followup.queue_mail(db, tenant, po, decision, message_id, now=now, obligation=obligation)
        emails.commit_and_send(db)  # the reminder row and its mail together; a refused mail is retried by the job
        result.sent.append((po_no, kind, number))
    db.commit()
    return result


def _handoff(db: Session, tenant: str, po: dict[str, Any], due: date, now: datetime) -> bool:
    from p2p.orders import confirmation

    key = f"late_delivery:{po['no']}:{po['version']}:{due}"
    if db.execute(text("select 1 from task where case_key = :key"), {"key": key}).first():
        return False
    tasks.create_task(
        db,
        tenant,
        kind="late_delivery",
        title=f"Follow up on the overdue delivery for {po['no']}",
        assignee=confirmation._buyer_login(db, tenant, po),
        sla_hours=reference.calendar_for_location(db, po["ship_to_location"]).hours_per_day,
        payload={"po_no": po["no"], "version": po["version"], "due_on": due},
        actor=ACTOR,
        now=now,
        case_key=key,
    )
    return True


def next_run(now: datetime) -> datetime:
    tomorrow = now.astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(tomorrow, RUN_AT, tzinfo=IST).astimezone(UTC)


def schedule(tenant: str, run_at: datetime | None = None) -> int | None:
    """Queue the daily run for a company unless one is already waiting (called when an order is sent)."""
    return worker.enqueue_unique(tenant, JOB, {}, run_at or next_run(datetime.now(UTC)))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        run(db, ctx.tenant, as_of=ctx.now.astimezone(IST).date(), now=ctx.now)
    worker.enqueue_unique(ctx.tenant, JOB, {}, next_run(ctx.now), exclude_id=ctx.id)
