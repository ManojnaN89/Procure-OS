"""The Purchase Manager's view of the team's purchase work: who has what (workload), what is stuck, how each buyer is
doing, and the nudge ("remind"). Read only except the reminder, which tells a person and is audited.

Items waiting come from two places that already know: the open tasks of each login, and the stuck cases of
`platform/exceptions.py` (a case that is already a task is counted once). Moving a document to another buyer is
`orders/reassign.py`.
"""

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, notify_person, org_code_of
from p2p.formulas import kpis
from p2p.formulas.calendar import IST, BusinessCalendar, business_now
from p2p.formulas.words import count
from p2p.orders import savings
from p2p.platform import audit, exceptions, notifications, permissions
from p2p.platform.manager_reports import request_to_order
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import user

GROUPS = (
    ("buyers", "Buyers"), ("stores", "Stores"), ("requesters", "Requesters"), ("finance", "Finance"),
    ("approvers", "Approvers"),
)  # fmt: skip
# what a person's permissions make them: the first group whose permissions they hold (a buyer who also approves is a buyer)
GROUP_PERMISSIONS = (
    ("buyers", ("po.create", "rfq.create")),
    ("finance", ("invoice.book", "invoice.match", "payment.propose", "payment.record")),
    ("approvers", ("po.approve", "request.approve")),
    ("stores", ("grn.create", "stock.issue", "stock.view")),
    ("requesters", ("request.create",)),
)  # fmt: skip
ROLE_ROWS = "Not with a person"  # the group of items that wait for a role, not a named person
LATE_KINDS = ("supplier", "late_supply", "po_late", "po_ack_overdue")
DOC = re.compile(r"\b(PO|RFQ|PR)-[A-Z0-9]+(?:-[A-Z0-9]+)*")
LINKS = {"PO": "#/purchase-orders/", "RFQ": "#/rfqs/", "PR": "#/requisitions/"}
TASK_WORDS = {
    "approval": "Approval", "award_approval": "Award approval", "payment_failed": "Payment failed",
    "ai_review": "Check a reading", "supplier_change": "Supplier change", "savings_opportunity": "Savings opportunity",
}  # fmt: skip


class TeamError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def _doc(*texts: str | None) -> tuple[str, str] | None:
    """The first purchase order, quotation request or requisition number named in these texts: (kind, number)."""
    for t in texts:
        found = DOC.search(t or "")
        if found:
            return found.group(1), found.group(0)
    return None


def _facts(db: Session, doc: tuple[str, str] | None) -> tuple[str | None, bool]:
    """(the org code of the buyer, whether the document has gone to a supplier) of a purchase order or quotation request."""
    if doc is None or doc[0] == "PR":
        return None, False
    table = "po" if doc[0] == "PO" else "rfq"
    row = db.execute(text(f"select buyer, sent_at from {table} where no = :n"), {"n": doc[1]}).first()  # noqa: S608 - fixed table
    return (row[0], row[1] is not None) if row else (None, False)


def _buyer_of(db: Session, doc: tuple[str, str] | None) -> str | None:
    return _facts(db, doc)[0]


# ---- people ---------------------------------------------------------------------------------------------------------------


def people(db: Session, tenant: str) -> list[dict[str, Any]]:
    """Active people with a login whose permissions put them in a group: code, name, login, group, what they may do."""
    out = []
    for p in _rows(db, "select code, name from org_user where active and email is not null order by name"):
        login = notifications.login_of(db, tenant, p["code"])
        if login is None:
            continue
        granted = set(permissions.granted(db, login))
        group = next((key for key, perms in GROUP_PERMISSIONS if granted & set(perms)), None)
        if group:
            out.append({"code": p["code"], "name": p["name"], "login": login, "group": group, "granted": granted})
    return out


def _held_by(db: Session, row: dict[str, Any], found: exceptions.Stuck) -> str | None:
    """The org code of the person a stuck item is with: the buyer of its order or quotation request, the one person named
    on it, or whoever has its case. None when it waits for a role."""
    code = _facts(db, _doc(row.get("record_no"), row["ref"]))[0]
    if code:
        return code
    if len(found.people) == 1:
        return next(iter(found.people))
    return (row.get("case") or {}).get("assignee")


# ---- items waiting ----------------------------------------------------------------------------------------------------------


def _task_items(
    db: Session, today: date, calendar: BusinessCalendar, by_login: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    now = business_now()
    out = []
    for t in _rows(
        db,
        "select id, kind, title, assignee, status, due_at, created_at, payload from task "
        "where status in ('open', 'overdue') order by created_at, id",
    ):
        who = by_login.get(int(t["assignee"]))
        if who is None:
            continue
        payload = t["payload"] or {}
        doc = _doc(payload.get("po_no"), payload.get("rfq_no"), payload.get("request_no"), t["title"])
        since = t["created_at"].astimezone(IST).date()
        out.append(
            {
                "person": who["code"], "task_id": t["id"], "ref": doc[1] if doc else f"Task {t['id']}",
                "what": t["title"], "stage": TASK_WORDS.get(t["kind"], str(t["kind"]).replace("_", " ").capitalize()),
                "since": since.isoformat(), "age": kpis.working_days_between(since, today, calendar),
                "overdue": t["status"] == "overdue" or t["due_at"] < now,
                "link": payload.get("link") or (LINKS[doc[0]] + doc[1] if doc else None),
            }
        )  # fmt: skip
    return out


def _case_items(
    db: Session,
    pairs: list[tuple[dict[str, Any], exceptions.Stuck]],
    by_code: dict[str, dict[str, Any]],
    taken: set[int],
) -> list[dict[str, Any]]:
    """Stuck cases that are not a task already: with the person they name, else waiting for a role."""
    out = []
    for r, found in pairs:
        if r.get("task_id") in taken:
            continue
        doc = _doc(r.get("record_no"), r["ref"])
        code = _held_by(db, r, found)
        person = code if code in by_code else f"role:{r.get('owner_role') or r['owner']}"
        out.append(
            {
                "person": person, "task_id": None, "ref": doc[1] if doc else r["ref"], "what": r["reason"],
                "stage": r["kind_title"], "since": r["since"], "age": r["age_days"],
                "overdue": bool((r.get("case") or {}).get("overdue")) or r["kind"] in LATE_KINDS,
                "link": LINKS[doc[0]] + doc[1] if doc else r["link"],
            }
        )  # fmt: skip
    return out


def items(
    db: Session, tenant: str, today: date, calendar: BusinessCalendar
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(people, items): everyone with a login in a purchase group, and every item waiting: with a person or a role."""
    crew = people(db, tenant)
    by_login = {p["login"]: p for p in crew}
    by_code = {p["code"]: p for p in crew}
    task_items = _task_items(db, today, calendar, by_login)
    taken = {int(i["task_id"]) for i in task_items if i["task_id"]}
    return crew, task_items + _case_items(db, exceptions.with_cases(db, today, calendar), by_code, taken)


def _figures(theirs: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "waiting": len(theirs), "overdue": sum(1 for i in theirs if i["overdue"]),
        "oldest": max((i["age"] for i in theirs), default=0),
    }  # fmt: skip


def workload(db: Session, tenant: str, today: date, calendar: BusinessCalendar) -> dict[str, Any]:
    """Per group, per person: items waiting, how many are overdue and the oldest in working days. A buyer with nothing
    waiting is listed (so a manager sees who is free); items that wait for a role, not a person, are the last group,
    so the total is every open item and nothing is left out."""
    crew, all_items = items(db, tenant, today, calendar)
    mine: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i in all_items:
        mine[i["person"]].append(i)
    groups: list[dict[str, Any]] = []
    for key, label in GROUPS:
        members = [
            {"code": p["code"], "name": p["name"], "role": label.removesuffix("s"), **_figures(mine[p["code"]])}
            for p in crew
            if p["group"] == key and (mine[p["code"]] or key == "buyers")
        ]
        if members:
            groups.append({"key": key, "label": label, "people": members})
    by_role = sorted(code for code in mine if code.startswith("role:"))
    if by_role:
        groups.append({
            "key": "roles", "label": ROLE_ROWS,
            "people": [{"code": code, "name": code.removeprefix("role:"), "role": "—", **_figures(mine[code])} for code in by_role],
        })  # fmt: skip
    everyone = [m for g in groups for m in g["people"]]
    return {
        "groups": groups,
        "total": {
            "waiting": sum(m["waiting"] for m in everyone), "overdue": sum(m["overdue"] for m in everyone),
            "oldest": max((m["oldest"] for m in everyone), default=0),
        },
    }  # fmt: skip


def person_items(db: Session, tenant: str, code: str, today: date, calendar: BusinessCalendar) -> dict[str, Any]:
    """One person's (or one role's) items, oldest first, for the side panel."""
    crew, all_items = items(db, tenant, today, calendar)
    if code.startswith("role:"):
        name, group = code.removeprefix("role:"), ROLE_ROWS
    else:
        who = next((p for p in crew if p["code"] == code), None)
        if who is None:
            raise TeamError("No such person.", 404)
        name, group = who["name"], dict(GROUPS)[who["group"]]
    theirs = sorted((i for i in all_items if i["person"] == code), key=lambda i: (-i["age"], i["ref"]))
    return {"code": code, "name": name, "group": group, "items": theirs, **_figures(theirs)}


# ---- stuck ----------------------------------------------------------------------------------------------------------------


def stuck(db: Session, today: date, calendar: BusinessCalendar) -> list[dict[str, Any]]:
    """Everything stuck, oldest first: the document, what is stuck, with whom, their role, age, next step, and the one
    action that fits (Reassign for a buyer's order or quotation request that can still move, else Remind)."""
    return [_stuck_row(db, r, found) for r, found in exceptions.with_cases(db, today, calendar)]


def _stuck_row(db: Session, r: dict[str, Any], found: exceptions.Stuck) -> dict[str, Any]:
    doc = _doc(r.get("record_no"), r["ref"])
    code, sent = _facts(db, doc)
    holder = code or _held_by(db, r, found)
    person = name_of(db, holder) if holder else r.get("owner_name")
    role = "Buyer" if code else (r.get("owner_role") or r["owner"])
    movable = doc is not None and doc[0] in ("PO", "RFQ") and code is not None
    return {
        "kind": r["kind"], "ref": r["ref"], "doc": doc[1] if doc else r.get("record_no") or r["ref"],
        "doc_kind": doc[0].lower() if doc else None, "what": r["reason"], "with": person or r["owner"], "role": role,
        "age": r["age_days"], "next": r["next_step"], "since": r["since"],
        "link": LINKS[doc[0]] + doc[1] if doc else r["link"], "action": "reassign" if movable else "remind",
        "buyer": code, "sent": sent, "late": r["kind"] in LATE_KINDS,
    }  # fmt: skip


def remind(
    db: Session, tenant: str, kind: str, ref: str, by: int, today: date, calendar: BusinessCalendar
) -> dict[str, Any]:
    """Tell whoever holds a stuck item that it waits (in the app and by email), once per item per business day."""
    pair = next(
        ((r, s) for r, s in exceptions.with_cases(db, today, calendar) if r["kind"] == kind and r["ref"] == ref), None
    )
    if pair is None:
        raise TeamError("This item is no longer stuck.", 404)
    row, found = _stuck_row(db, *pair), pair[1]
    entity = f"{kind}:{ref}"
    already = db.execute(
        text("select 1 from audit_event where action = 'team.remind' and entity_id = :e and after->>'on' = :d"),
        {"e": entity, "d": today.isoformat()},
    ).first()
    if already:
        raise TeamError("A reminder for this item went out today.")
    told = _recipients(db, tenant, pair[0], found, by)
    if not told:
        raise TeamError("There is nobody to remind about this item.")
    by_name = name_of(db, org_code_of(db, by))
    for code in told:
        notify_person(db, tenant, code, "case", f"Reminder: {row['doc']} is waiting",
                      f"{by_name} asks you to look at {row['doc']}: {row['what']}", link=row["link"])  # fmt: skip
    audit.record(
        db, user(by), "team.remind", "stuck", entity, after={"on": today.isoformat(), "told": told},
        reason="reminder from the Purchase Manager",
    )  # fmt: skip
    db.commit()
    return {"told": [name_of(db, c) for c in told]}


def _recipients(db: Session, tenant: str, row: dict[str, Any], found: exceptions.Stuck, by: int) -> list[str]:
    """The person the item is with; else the people who may act on it (those holding the permission that acts)."""
    holder = _held_by(db, row, found)
    if holder and notifications.login_of(db, tenant, holder) is not None:
        return [holder]
    if not found.act:
        return []
    me = org_code_of(db, by)
    return [p["code"] for p in people(db, tenant) if found.act in p["granted"] and p["code"] != me]


# ---- buyer performance -------------------------------------------------------------------------------------------------------

ON_TIME_SQL = """
select p.buyer, p.no, bool_and((g.gate_entry_at at time zone 'Asia/Kolkata')::date <= l.promised_date) as on_time
from gr_line gl join goods_receipt g on g.no = gl.gr_no and g.status = 'posted'
join po p on p.no = gl.po_no join po_line l on l.po_no = gl.po_no and l.line_no = gl.po_line_no
where l.promised_date is not null and (g.gate_entry_at at time zone 'Asia/Kolkata')::date between :start and :end
  and (cast(:locations as text[]) is null or (p.ship_to_location = any(:locations) and g.location_code = any(:locations)))
group by p.buyer, p.no
"""
QUOTES_SQL = """
select f.buyer, f.no, (select count(distinct q.supplier_code) from quote q where q.rfq_no = f.no) as quotes
from rfq f where f.sent_at is not null and (f.sent_at at time zone 'Asia/Kolkata')::date between :start and :end
  and (cast(:locations as text[]) is null or f.delivery_location = any(:locations))
"""


def _mean(values: list[int]) -> Decimal | None:
    return (Decimal(sum(values)) / len(values)).quantize(Decimal("0.1")) if values else None


def buyer_performance(db: Session, tenant: str, locations: list[str] | None, start: date, end: date) -> dict[str, Any]:
    """Per buyer, for the period: orders issued, median working days from request to order, net savings, the share of
    orders whose goods came on time, and quotes per quotation request; and the same for the whole team."""
    crew = [p for p in people(db, tenant) if p["group"] == "buyers"]
    samples = request_to_order(db, locations, start, end)
    on_time = _rows(db, ON_TIME_SQL, start=start, end=end, locations=locations)
    quotes = _rows(db, QUOTES_SQL, start=start, end=end, locations=locations)
    sent = _rows(
        db,
        "select buyer, count(*) as n from po where sent_at is not null and status <> 'cancelled' "
        "and (sent_at at time zone 'Asia/Kolkata')::date between :start and :end "
        "and (cast(:locations as text[]) is null or ship_to_location = any(:locations)) group by buyer",
        start=start, end=end, locations=locations,
    )  # fmt: skip
    issued = {r["buyer"]: int(r["n"]) for r in sent}

    def figures(code: str | None) -> dict[str, Any]:
        def mine(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [r for r in rows if code is None or r["buyer"] == code]

        days = [s["days"] for s in mine(samples)]
        judged = mine(on_time)
        median = kpis.median(days)
        net = savings.net_savings(db, locations, start, end, buyer=code)["net"]
        rate = kpis.share(sum(1 for r in judged if r["on_time"]), len(judged))
        return {
            "issued": sum(issued.values()) if code is None else issued.get(code, 0),
            "median_days": None if median is None else str(median),
            "savings": str(net),
            "on_time": None if rate is None else str(rate),
            "quotes": None if (q := _mean([int(r["quotes"]) for r in mine(quotes)])) is None else str(q),
        }  # fmt: skip

    rows = [{"code": p["code"], "name": p["name"], **figures(p["code"])} for p in crew]
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": rows, "team": figures(None),
            "label": f"Last {count((end - start).days + 1, 'day')}"}  # fmt: skip
