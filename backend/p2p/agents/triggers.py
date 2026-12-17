"""Planning triggers (task 11.2): the four things that move the plan, found by rule and told to a person.

A delayed incoming order (`po_late`), a plan the ERP changed (`plan_changed`), an item at or below its reorder level with
nothing on the way (`below_level`) and a need date that has already arrived while the material is not covered
(`need_at_risk`) each become one task for the planner, with the engine's figures in it and a plain-words reason.

Nothing here creates demand, reserves stock or touches a price, a quantity or an order (rule 2, D49): a trigger tells a
person and, when the planning capability is on, has the request's grounded explanation written by `agents/planning.py`.
The task is the case (block 11): one open task per signal by `case_key`, its due time and its escalation on the business
calendar, escalated by the one `task_escalate` path every other task uses. A person completes it; the sweep completes it
by itself when the signal has gone.

The work is one job, not one agent per signal: `planning_triggers` sweeps daily at 06:00 India time and keeps itself
running. The switch is the automation decision `planning.trigger` (default: automatic). The event `planning.trigger` is
recorded once per signal and its route hands the request to the planning capability to explain; a signal with no request
behind it (a restock level) has no explanation to write.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, planning
from p2p.formulas.calendar import IST, BusinessCalendar, business_today, today_is_pinned
from p2p.formulas.deliveries import line_due
from p2p.formulas.money import format_qty
from p2p.formulas.words import count
from p2p.platform import audit, events, notifications, reference, routing, settings, tasks, worker
from p2p.requests import demand_cases, replenishment, shortfall

log = logging.getLogger(__name__)
SIGNAL_EVENT = "planning.trigger"  # the event type: one per signal, recorded once by key
KIND = "planning_signal"  # the task kind (one open per signal): the planner's case
DECISION = "planning.trigger"  # the automation switch: automatic, or off (done by hand)
JOB = "planning_triggers"
RUN_AT = time(6, 0)  # India time, after the store check (05:30) and beside replenishment (06:00)
KINDS = ("po_late", "plan_changed", "below_level", "need_at_risk")
LABELS = {
    "po_late": "An order that supplies the plan is late",
    "plan_changed": "The ERP plan changed",
    "below_level": "An item is at its reorder level with nothing on the way",
    "need_at_risk": "A need date has arrived and the material is not covered",
}
STEP = {
    "po_late": "Chase the line with the buyer, re-sequence the order, or tell the planner it will be late",
    "plan_changed": "Look at what moved and run MRP again if the plan needs it",
    "below_level": "Raise the restock request, or say why it should wait",
    "need_at_risk": "Expedite the supply, buy what is short elsewhere, or re-sequence the order",
}
ACT = {  # the permission of the person who acts on the signal
    "po_late": "mrp.run",
    "plan_changed": "mrp.run",
    "below_level": "replenishment.run",
    "need_at_risk": "mrp.run",
}
LINK = {
    "po_late": "#/plan-tracker",
    "plan_changed": "#/demand",
    "below_level": "#/requisitions",
    "need_at_risk": "#/shortages",
}


@dataclass(frozen=True)
class Signal:
    """One thing that moved the plan: what it is, who is told, and the engine's figures it rests on."""

    kind: str
    ref: str  # the subject's own key: a production order, an import, an item at a place
    title: str
    since: date  # when the condition started, for the case's age
    location: str | None = None  # whose calendar the due time is counted on
    mr_no: str | None = None  # a material request to explain, when one is behind the signal
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.ref}"

    @property
    def event_key(self) -> str:
        """What makes this signal a new event: the subject and the date the condition began."""
        return f"{self.key}:{self.since.isoformat()}"

    @property
    def act(self) -> str:
        return ACT[self.kind]

    @property
    def link(self) -> str:
        return LINK[self.kind]

    @property
    def next_step(self) -> str:
        return STEP[self.kind]


def _day(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


# ---- the four signals: read only, the caller's company only -------------------------------------------------------

_PO_LATE = """
    select m.order_no, m.no as mr_no, m.location_code, m.need_by as mr_need_by, pl.po_no, pl.line_no, pl.item_code,
           coalesce(i.name, pl.item_code) as item, pl.uom, pl.promised_date, pl.need_by as line_need_by,
           (pl.qty - pl.received_qty - coalesce(pl.short_closed_qty, 0)) * coalesce(pl.base_qty, pl.qty) / pl.qty
               as still_to_come,
           coalesce(s.trade_name, s.legal_name) as supplier
    from material_request_buy b
    join material_request_line ml on ml.id = b.mr_line_id
    join material_request m on m.no = ml.mr_no
    join po_line pl on pl.request_no = b.request_no and pl.request_line_no = b.request_line_no
    join po p on p.no = pl.po_no
    left join item i on i.code = pl.item_code
    left join supplier s on s.code = p.supplier_code
    where ml.status = 'open' and m.status = 'open' and pl.status in ('open', 'part_received')
      and p.status in ('sent', 'acknowledged', 'part_received')
      and pl.qty > pl.received_qty + coalesce(pl.short_closed_qty, 0)
    order by m.order_no, pl.po_no, pl.line_no
"""


def _po_late(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Signal]:
    """An order line that supplies an open material request is past the date it was promised (or needed) and its goods
    are still to come: the production order it feeds will not have them."""
    orders: dict[str, dict[str, Any]] = {}
    for r in db.execute(text(_PO_LATE)).mappings():
        due, _source = line_due(r["promised_date"], r["line_need_by"])
        if due is None or due >= today:
            continue
        order = str(r["order_no"])
        held = orders.setdefault(
            order,
            {
                "mr_no": r["mr_no"],
                "location": r["location_code"],
                "need_by": r["mr_need_by"],
                "lines": [],
                "since": due,
            },
        )
        held["lines"].append(
            {
                "po_no": r["po_no"], "line_no": int(r["line_no"]), "item_code": r["item_code"], "item": r["item"],
                "uom": r["uom"], "still_to_come": format_qty(r["still_to_come"]), "due": due.isoformat(),
                "supplier": r["supplier"], "mr_no": r["mr_no"],
            }
        )  # fmt: skip
        held["since"] = min(held["since"], due)
    for order, held in orders.items():
        lines = held["lines"]
        first = lines[0]
        more = f" and {count(len(lines) - 1, 'other line')}" if len(lines) > 1 else ""
        title = (
            f"{order} cannot start on {_day(held['need_by'])}: {first['po_no']} line {first['line_no']} "
            f"({first['item']}, {first['still_to_come']} {first['uom'] or ''}) was due {_day(date.fromisoformat(first['due']))}"
            f" and has not come{more}"
        ).replace("  ", " ")
        yield Signal(
            "po_late", order, title[:200], held["since"], location=held["location"], mr_no=str(held["mr_no"]),
            payload={"order": order, "mr_no": held["mr_no"], "lines": lines, "next_step": STEP["po_late"]},
        )  # fmt: skip


_PLAN_CHANGED = """
    select d.import_id, d.doc_no, d.what, d.mr_no, d.applied_at, m.location_code,
           (d.applied_at at time zone 'Asia/Kolkata')::date as applied_on
    from demand_change d left join material_request m on m.no = d.mr_no
    where (d.applied_at at time zone 'Asia/Kolkata')::date >= :since
    order by d.import_id, d.id
"""


def _plan_changed(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Signal]:
    """The ERP sent the plan again with other values: one signal per import, naming what moved and on which request."""
    days = int(settings.number(db, "plan_change_days", "2"))
    since = today - timedelta(days=days)
    imports: dict[int, dict[str, Any]] = {}
    for r in db.execute(text(_PLAN_CHANGED), {"since": since}).mappings():
        held = imports.setdefault(
            int(r["import_id"]),
            {"docs": [], "what": set(), "since": r["applied_on"], "mr_no": None, "location": None},
        )
        if len(held["docs"]) < 5 and str(r["doc_no"]) not in held["docs"]:
            held["docs"].append(str(r["doc_no"]))
        held["what"].update(str(x) for x in (r["what"] or []))
        if r["mr_no"] and held["mr_no"] is None:
            held["mr_no"] = str(r["mr_no"])
            held["location"] = r["location_code"]
        held["since"] = min(held["since"], r["applied_on"])
    for import_id, held in sorted(imports.items()):
        moved = ", ".join(sorted(held["what"])) or "other values"
        docs = ", ".join(held["docs"]) + (" and more" if len(held["docs"]) >= 5 else "")
        title = f"The ERP plan changed ({moved}) for {docs}: check the cover and the orders that are already placed"
        yield Signal(
            "plan_changed", f"import-{import_id}", title[:200], held["since"], location=held["location"],
            mr_no=held["mr_no"],
            payload={"import_id": import_id, "documents": held["docs"], "what": sorted(held["what"]),
                     "mr_no": held["mr_no"], "next_step": STEP["plan_changed"]},
        )  # fmt: skip


def _below_level(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Signal]:
    """An item at or below its reorder level, with no open request or order bringing it: what the restock would raise.
    The figures are the engine's (`requests/replenishment.plan`), read without writing anything."""
    drafts, _skipped = replenishment.plan(db, today)
    for req in drafts:
        for line in req.lines:
            yield Signal(
                "below_level", f"{line.item_code}@{req.location_code}",
                f"{line.item_name} at {req.location_code}: {line.reason}"[:200], today, location=req.location_code,
                payload={"item_code": line.item_code, "location": req.location_code, "qty": format_qty(line.qty),
                         "uom": line.uom, "reason": line.reason, "next_step": STEP["below_level"]},
            )  # fmt: skip


_OPEN_PLAN_REQUESTS = """
    select m.no, m.order_no, m.location_code, m.need_by from material_request m
    where m.status = 'open' and m.source_kind = 'production_order' order by m.need_by, m.no
"""

_COVER = """
    select c.id, c.mr_no, c.line_no, c.item_code, c.need_by, c.need_qty, c.issued_qty, c.reserved_qty, c.uom
    from material_request_cover c where c.mr_no = any(:n) and c.status = 'open' order by c.mr_no, c.line_no
"""


def _need_at_risk(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Signal]:
    """A material request line whose need date has arrived and which the stock and the supply do not cover: the plan
    cannot run to its date. The cover, the causes and the shortfall are the engine's (`requests/shortfall.py`)."""
    heads = {str(r["no"]): dict(r) for r in db.execute(text(_OPEN_PLAN_REQUESTS)).mappings() if r["need_by"] <= today}
    if not heads:
        return
    figured = shortfall.figures(db, sorted(heads), today)
    lines: dict[str, list[dict[str, Any]]] = {}
    for r in db.execute(text(_COVER), {"n": sorted(heads)}).mappings():
        found = figured.get(int(r["id"]))
        if found is None:
            continue
        cover = found["cover"]
        if cover.at_risk <= 0 and cover.short <= 0:
            continue
        lines.setdefault(str(r["mr_no"]), []).append(
            {
                "line_no": int(r["line_no"]), "item_code": r["item_code"], "uom": r["uom"],
                "need_by": r["need_by"].isoformat(), "at_risk": format_qty(cover.at_risk),
                "short": format_qty(cover.short), "causes": list(found["causes"]),
                "latest_arrival": found["latest_arrival"].isoformat(),
            }
        )  # fmt: skip
    for mr_no, held in lines.items():
        head = heads[mr_no]
        first = held[0]
        more = f" and {count(len(held) - 1, 'other line')}" if len(held) > 1 else ""
        title = (
            f"{head['order_no']} needed {first['item_code']} on {_day(date.fromisoformat(first['need_by']))}: "
            f"{first['at_risk']} is covered only by later supply and {first['short']} is short{more}"
        )
        yield Signal(
            "need_at_risk", str(head["order_no"]), title[:200], date.fromisoformat(first["need_by"]),
            location=head["location_code"], mr_no=mr_no,
            payload={"order": head["order_no"], "mr_no": mr_no, "lines": held, "next_step": STEP["need_at_risk"]},
        )  # fmt: skip


DETECTORS = (_po_late, _plan_changed, _below_level, _need_at_risk)


def signals(db: Session, today: date | None = None, calendar: BusinessCalendar | None = None) -> list[Signal]:
    """Every signal of the company today, each kind once per subject. Read only."""
    today = today or business_today()
    calendar = calendar or reference.calendar_for(db)
    out: list[Signal] = []
    for detect in DETECTORS:
        try:
            out.extend(detect(db, today, calendar))
        except Exception:  # noqa: BLE001 - one detector failing must not stop the others
            db.rollback()
            log.warning("planning trigger %s failed", detect.__name__, exc_info=True)
    return out


# ---- the tasks: one case per signal -------------------------------------------------------------------------------


def _now() -> datetime:
    """Noon on a pinned business date, so due dates come out the same whatever the clock says."""
    if today_is_pinned():
        return datetime.combine(business_today(), time(12), tzinfo=IST)
    return datetime.now(IST)


def _first_with(db: Session, action: str) -> int | None:
    found = db.execute(
        text(
            "select min(ur.user_id) from user_role ur join role_permission rp on rp.role = ur.role where rp.action = :a"
        ),
        {"a": action},
    ).scalar()
    if found is not None:
        return int(found)
    return db.execute(text("select min(user_id) from user_profile")).scalar()


# who does the work, by the company's own designations: the planner re-plans, the buyer restocks
TITLES = {"mrp.run": ("Planner",), "replenishment.run": ("Buyer",)}


def _assignee(db: Session, tenant: str, signal: Signal) -> int | None:
    """Who is told: the person whose designation does the work (the planner, or the buyer for a restock level), else the
    first login that may, else an administrator."""
    for title in TITLES.get(signal.act, ()):
        for code in db.execute(
            text("select code from org_user where active and lower(designation) = lower(:t) order by code"),
            {"t": title},
        ).scalars():
            login = notifications.login_of(db, tenant, str(code))
            if login is not None:
                return login
    for action in (signal.act, "mrp.run", "replenishment.run"):
        who = _first_with(db, action)
        if who is not None:
            return who
    return None


def open_signals(db: Session) -> list[dict[str, Any]]:
    """The open signal tasks, as the exceptions screen reads them. Read only."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select t.id, t.case_key, t.title, t.assignee, t.payload, t.due_at, t.created_at, "
                "i.name as item_name, l.name as location_name from task t "
                "left join item i on i.code = t.payload->>'item_code' "
                "left join location l on l.code = t.payload->>'location' "
                "where t.kind = :k and t.status in ('open', 'overdue') order by t.due_at, t.id"
            ),
            {"k": KIND},
        ).mappings()
    ]


def _open_task(db: Session, key: str) -> int | None:
    found = db.execute(
        text("select id from task where case_key = :k and status in ('open', 'overdue') limit 1"), {"k": key}
    ).scalar()
    return None if found is None else int(found)


def _acknowledged(db: Session, signal: Signal) -> bool:
    """A person already finished this very signal (its task is done on or after the day the condition began): it is not
    raised again while it lasts, so a plan signal never nags someone who has dealt with it."""
    return (
        db.execute(
            text(
                "select 1 from task where case_key = :k and status = 'done' "
                "and (completed_at at time zone 'Asia/Kolkata')::date >= :since limit 1"
            ),
            {"k": signal.key, "since": signal.since},
        ).first()
        is not None
    )


def _signal_run(db: Session, signal: Signal) -> tuple[int, str] | None:
    if not signal.mr_no:
        return None
    row = db.execute(
        text("""
            select min(r.mrp_run_id), min(m.status)
            from material_request_line l
            left join material_requirement r on r.id = l.requirement_id
            left join mrp_run m on m.id = r.mrp_run_id
            where l.mr_no = :no and l.status <> 'cancelled'
            having count(*) = count(r.mrp_run_id) and count(distinct r.mrp_run_id) = 1
        """),
        {"no": signal.mr_no},
    ).first()
    return (int(row[0]), str(row[1])) if row else None


def sweep(db: Session, tenant: str, now: datetime | None = None) -> dict[str, int]:
    """Find today's signals, open one task for each and complete the tasks of the signals that have gone. Commits."""
    now = now or _now()
    today = now.astimezone(IST).date()
    calendar = reference.calendar_for(db)
    found = signals(db, today, calendar)
    verdict = autonomy.gate(db, DECISION, value=None, confidence=1.0, now=now)
    counts = {"signals": len(found), "opened": 0, "closed": 0, "announced": 0, "stopped": 0}
    if not verdict.allowed:
        counts["stopped"] = len(found)
        audit.record(
            db, audit.SYSTEM, "planning.trigger.stopped", "planning_trigger", tenant,
            after={"signals": len(found)}, reason=verdict.reason,
        )  # fmt: skip
        db.commit()
        return counts
    days = settings.number(db, "planning_signal_days", "1")
    for signal in sorted(found, key=lambda s: s.key):
        if _open_task(db, signal.key) is not None or _acknowledged(db, signal):
            continue
        run = _signal_run(db, signal)
        if run and run[1] == "superseded":
            continue
        who = _assignee(db, tenant, signal)
        if who is None:
            continue
        place = reference.calendar_for_location(db, signal.location) if signal.location else calendar
        tasks.create_task(
            db, tenant, kind=KIND, title=signal.title, assignee=who, sla_hours=days * place.hours_per_day,
            escalation_chain=demand_cases.chain(db, tenant, who),
            payload={**signal.payload, **({"mrp_run_id": run[0]} if run else {}),
                     "signal": signal.kind, "ref": signal.ref, "link": signal.link,
                     "since": signal.since.isoformat(), "calendar_location": signal.location, "act": signal.act},
            calendar=place, email_note=signal.next_step, now=now.astimezone(UTC), case_key=signal.key,
            step=LABELS[signal.kind],
        )  # fmt: skip
        counts["opened"] += 1
    wanted = {s.key for s in found}
    for row in open_signals(db):
        if row["case_key"] in wanted:
            continue
        tasks.complete_task(
            db,
            int(row["id"]),
            None,
            now=now.astimezone(UTC),
            reason="The condition that raised this planning signal has cleared.",
            commit=False,
        )
        counts["closed"] += 1
    for signal in found:
        events.emit(
            db, SIGNAL_EVENT, signal.event_key, source="planning_trigger",
            payload={"signal": signal.kind, "ref": signal.ref, "mr_no": signal.mr_no, "location": signal.location,
                     "since": signal.since.isoformat()},
        )  # fmt: skip
        counts["announced"] += 1
    db.commit()
    return counts


@events.route(SIGNAL_EVENT)
def _route(db: Session, tenant: str, ev: events.EventRow) -> None:
    """A signal was found: the planning capability explains the request behind it (grounded, and only when it is on).
    The person has their task already; nothing else happens here."""
    mr_no = ev.payload.get("mr_no")
    if mr_no:
        planning.queue_changed(db, tenant, [str(mr_no)])


# ---- the daily job ------------------------------------------------------------------------------------------------


def next_run(now: datetime) -> datetime:
    tomorrow: date = now.astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(tomorrow, RUN_AT, tzinfo=IST).astimezone(UTC)


def schedule(tenant: str, run_at: datetime | None = None) -> int | None:
    """Queue the daily trigger sweep for a company unless one is already waiting."""
    return worker.enqueue_unique(tenant, JOB, {}, run_at or datetime.now(UTC))


@worker.register(JOB)
def _daily(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        sweep(db, ctx.tenant, ctx.now)
    worker.enqueue_unique(ctx.tenant, JOB, {}, next_run(ctx.now), exclude_id=ctx.id)
