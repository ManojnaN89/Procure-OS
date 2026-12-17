"""Project recorded procurement activity into chronological chains."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from p2p.formulas import boards
from p2p.formulas.money import round_money
from p2p.formulas.words import count
from p2p.platform.rows import rows

Record = tuple[str, str]
State = Literal["automatic", "person", "waiting"]

AUDIT_LABELS = {
    "mrp.release": "MRP released",
    "material_request.create": "Demand raised",
    "stock_check.confirm": "Stock checked",
    "request.create": "Request drafted",
    "request.submit": "Submitted",
    "request.approved": "Request approved",
    "sourcing.decide": "Route chosen",
    "rfq.create": "RFQ drafted",
    "rfq.confirm": "Send approved",
    "rfq.send": "RFQ sent",
    "rfq.award": "Quotes awarded",
    "po.create": "Order drafted",
    "po.approved": "Order approved",
    "po.send": "Order sent",
    "autopilot.po_undo": "Order undone",
}
_PERSON_STEPS = {
    "mrp.release",
    "stock_check.confirm",
    "request.approved",
    "rfq.confirm",
    "rfq.send",
    "rfq.award",
    "po.approved",
    "po.send",
    "autopilot.po_undo",
}
_AUDIT = """
    select a.id, a.entity, a.entity_id, a.action, a.at, a.actor_type, a.actor_id, a.after, a.rule_version,
           u.display_name as actor_name
    from audit_event a left join user_profile u on a.actor_type = 'user' and u.user_id::text = a.actor_id
    where a.at >= :start and a.at < :end and a.action = any(:actions)
    order by a.at, a.id
"""
_INVOICE_MATCHES = """
    select a.entity_id as ref, a.at, a.after, a.reason, a.rule_version
    from audit_event a
    where a.at >= :start and a.at < :end and a.entity = 'invoice' and a.action = 'invoice.match'
        and a.actor_type = 'service' and a.actor_id in ('autopilot', 'invoice_reading', 'rematch', 'service_entry')
        and (cast(:plant as text) is null or exists (
            select 1 from invoice_line l join po p on l.po_no = p.no
            where l.invoice_no = a.entity_id and p.ship_to_location = :plant
        ))
    order by a.at, a.id
"""
_RECEIPT_COMPLETIONS = """
    select l.id, min(matched.recorded_at) as completed_at
    from autopilot_log l
    join po p on p.no = l.subject_ref and p.status in ('received', 'closed')
    join autopilot_receipt_event stopped on stopped.event_key = l.attempt_key and stopped.po_no = p.no and stopped.stopped
    join autopilot_receipt_event matched on matched.po_no = p.no and matched.receipt_ref = stopped.receipt_ref
        and not matched.stopped and matched.recorded_at >= stopped.recorded_at
    where l.id = any(:stop_ids)
    group by l.id
"""
_LINKS = """
    with orders as (
        select no, request_no, rfq_no from po where no = any(:orders)
    ), quotations as (
        select no from rfq where no = any(:rfqs)
        union select rfq_no from orders where rfq_no is not null
    ), downstream as (
        select 'rfq' as kind, no as ref, request_no from rfq where no in (select no from quotations)
        union select 'rfq', rfq_no, request_no from rfq_line where rfq_no in (select no from quotations)
        union select 'po', no, request_no from orders
        union select 'po', po_no, request_no from po_request where po_no = any(:orders)
    ), requests as (
        select no, source_ref from request where no = any(:requests)
            or no in (select request_no from downstream)
    ), demand as (
        select r.no as request_no, m.no as mr_no from requests r join material_request m on m.no = r.source_ref
        union
        select b.request_no, l.mr_no from material_request_buy b
        join material_request_line l on l.id = b.mr_line_id
        where b.request_no in (select no from requests)
    )
    select kind, ref, 'request' as parent_kind, request_no as parent from downstream where request_no is not null
    union
    select 'po', o.no, 'rfq', o.rfq_no from orders o where o.rfq_no is not null
        and not exists (select 1 from downstream d where d.kind = 'po' and d.ref = o.no and d.request_no is not null)
    union select 'request', request_no, 'material_request', mr_no from demand
    union select 'stock_check', no, 'material_request', mr_no from stock_check where no = any(:checks)
    union
    select 'material_request', l.mr_no, 'mrp_run', r.no
    from material_request_line l join material_requirement q on q.id = l.requirement_id
    join mrp_run r on r.id = q.mrp_run_id
    where l.mr_no = any(:material) or l.mr_no in (select mr_no from demand)
        or l.mr_no in (select mr_no from stock_check where no = any(:checks))
"""

_RECORDS = {
    "request": """
        select r.no, r.status, r.total_value as amount, d.name as subtitle,
            (select coalesce(i.name, l.free_text) from request_line l left join item i on i.code = l.item_code
             where l.request_no = r.no order by l.line_no limit 1) as title,
            exists (select 1 from rfq_line l join rfq f on f.no = l.rfq_no
                where l.request_no = r.no and f.status in ('draft', 'sent')) as in_rfq
        from request r left join department d on d.code = r.department_code
        where r.no = any(:refs)
    """,
    "po": """
        select p.no, p.status, p.version, p.taxable as amount, coalesce(s.trade_name, s.legal_name) as subtitle,
            (select l.description from po_line l where l.po_no = p.no order by l.line_no limit 1) as title,
            case when p.acknowledged_version = p.version then p.acknowledged_at end as accepted_at,
            (select min(coalesce(l.promised_date, l.need_by)) from po_line l
             where l.po_no = p.no and l.status in ('open', 'part_received') and l.received_qty < l.qty) as due,
            r.drafted_at, r.available_at, r.state as release_state
        from po p join supplier s on s.code = p.supplier_code
        left join autopilot_po_release r on r.po_no = p.no and r.version = p.version where p.no = any(:refs)
    """,
    "rfq": """
        select f.no, f.status, f.due_date as due,
            (select coalesce(l.description, i.name) from rfq_line l left join item i on i.code = l.item_code
             where l.rfq_no = f.no order by l.line_no limit 1) as title,
            (select sum(round(l.qty * r.est_price, 2)) from rfq_line l
             left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
             where l.rfq_no = f.no having bool_and(r.est_price is not null)) as amount,
            (select count(distinct q.supplier_code) from quote q where q.rfq_no = f.no) as quotes,
            (select count(*) from rfq_supplier s where s.rfq_no = f.no) as asked,
            (select count(*) from rfq_supplier s where s.rfq_no = f.no
             and (s.responded_at is not null or s.declined)) as answered
        from rfq f where f.no = any(:refs)
    """,
    "invoice": """
        select i.no, i.status, i.total as amount, coalesce(s.trade_name, s.legal_name) as subtitle,
            (select l.description from invoice_line l where l.invoice_no = i.no order by l.line_no limit 1) as title,
            exists (select 1 from match_result m where m.invoice_no = i.no and m.resolved_at is null
                and 'price_variance' = any(coalesce(m.reasons, array[m.reason_codes]))) as price_variance
        from invoice i join supplier s on s.code = i.supplier_code where i.no = any(:refs)
    """,
}


@dataclass(frozen=True)
class Station:
    label: str
    record: dict[str, Any]
    at: datetime
    state: State = "automatic"
    reason: str | None = None
    short_reason: str | None = None
    handoff: bool = False

    @property
    def key(self) -> Record:
        return self.record["kind"], self.record["ref"]


def audit_events(db: Session, start: datetime, end: datetime) -> list[dict[str, Any]]:
    return rows(db, _AUDIT, start=start, end=end, actions=list(AUDIT_LABELS))


def invoice_matches(db: Session, start: datetime, end: datetime, plant: str | None) -> list[dict[str, Any]]:
    return rows(db, _INVOICE_MATCHES, start=start, end=end, plant=plant)


def receipt_completions(db: Session, stop_ids: list[int]) -> dict[int, datetime]:
    if not stop_ids:
        return {}
    return {row["id"]: row["completed_at"] for row in rows(db, _RECEIPT_COMPLETIONS, stop_ids=stop_ids)}


def facts(db: Session, records: set[Record]) -> dict[Record, dict[str, Any]]:
    by_kind: dict[str, list[str]] = defaultdict(list)
    for kind, ref in records:
        by_kind[kind].append(ref)
    return {
        (kind, row["no"]): row
        for kind, sql in _RECORDS.items()
        if by_kind[kind]
        for row in rows(db, sql, refs=by_kind[kind])
    }


def current(kind: str, row: dict[str, Any], today: date) -> tuple[str, str, str | None, list[dict[str, Any]]]:
    """Live status, a person action if any, and milestones after the logged decision."""
    status = str(row["status"])
    word = status.replace("_", " ").capitalize()
    if kind == "request" and status == "approved" and row["in_rfq"]:
        return "In RFQ", "sent", None, [_step("Sourcing", "partial", "In RFQ")]
    if kind == "po" and status in (*boards.DELIVERY_ORDER_STATES, "received"):
        return _po_current(row, today)
    if kind == "rfq" and status in {"sent", "awarded"}:
        asked, quotes = row["asked"], row["quotes"]
        label = f"{quotes} of {asked} quotes in" if asked else count(quotes, "quote")
        ready = boards.ready_to_award(quotes, row["answered"], asked, row["due"], today)
        progress = "done" if status == "awarded" or (asked and quotes >= asked) else "partial" if quotes else "next"
        steps = [
            _step("Quotes in", progress, label, due=row["due"]),
            _step("Award", "done" if status == "awarded" else "next"),
        ]
        if status == "sent":
            return label, "approved" if progress == "done" else "waiting", "Award" if ready else None, steps
        return "Awarded", "approved", None, steps
    if kind == "invoice" and status == "blocked":
        return (
            ("Held: price variance", "held", "Accept or reject variance", [])
            if row["price_variance"]
            else ("Held", "held", "Review invoice hold", [])
        )
    tone = "approved" if status in {"approved", "received", "matched", "paid", "closed"} else "draft"
    return word, tone, None, []


def _step(label: str, progress: str, reason: str | None = None, **facts: Any) -> dict[str, Any]:
    return {"label": label, "progress": progress, "reason": reason, **facts}


def _po_current(row: dict[str, Any], today: date) -> tuple[str, str, str | None, list[dict[str, Any]]]:
    accepted, due = row["accepted_at"], row["due"]
    status = row["status"]
    late = status != "received" and due is not None and due < today
    receipt = {"received": "done", "part_received": "partial"}.get(status, "next")
    steps = []
    if accepted or status not in {"received", "part_received"}:
        steps.append(
            _step("Supplier accepted" if accepted else "Supplier accepts", "done" if accepted else "next", at=accepted)
        )
    steps.append(
        _step(
            "Received" if status == "received" else "Receive",
            receipt,
            due=due,
            reason="Delivery late" if late else None,
        )
    )
    if late:
        return "Delivery late", "rejected", "Send reminder", steps
    if status == "received":
        return "Received", "received", None, steps
    if status == "part_received":
        return "Part received", "waiting", None, steps
    if accepted:
        return "Accepted by supplier", "approved", None, steps
    return "Sent, awaiting answer", "sent", None, steps


def record_amount(row: dict[str, Any]) -> str | None:
    value = row.get("amount")
    return str(round_money(value)) if value is not None else None


def subtitle(kind: str, row: dict[str, Any]) -> str | None:
    if kind == "rfq" and row["asked"]:
        return count(row["asked"], "supplier")
    detail = row.get("subtitle")
    return str(detail) if detail else None


def record_trails(
    stations: list[Station], parents: dict[Record, set[Record]], anchors: set[Record]
) -> dict[Record, list[dict[str, Any]]]:
    by_record: dict[Record, list[Station]] = defaultdict(list)
    for station in stations:
        by_record[station.key].append(station)

    def upstream(key: Record) -> set[Record]:
        return {key} | {ancestor for parent in parents.get(key, ()) for ancestor in upstream(parent)}

    return {
        key: [
            _step(
                "Person took over" if station.handoff and station.state == "person" else station.label,
                "next" if station.state == "waiting" else "done",
                station.reason,
                at=station.at,
                short_reason=station.short_reason,
                handoff=station.handoff and station.state == "person",
            )
            for station in sorted(
                (
                    item
                    for record in sorted(upstream(key))
                    for item in by_record[record]
                    if record == key or item.state != "waiting"
                ),
                key=lambda item: item.at,
            )
        ]
        for key in anchors
    }


def audit_record(event: dict[str, Any]) -> Record:
    if event["action"] == "stock_check.confirm" and (event["after"] or {}).get("check"):
        return "stock_check", event["after"]["check"]
    return event["entity"], event["entity_id"]


def audit_station(event: dict[str, Any]) -> Station:
    kind, ref = audit_record(event)
    person = event["actor_type"] == "user" and event["action"] in _PERSON_STEPS
    after = event["after"] or {}
    reason = event["actor_name"] or event["rule_version"]
    if event["action"] == "po.send" and after.get("version"):
        reason = f"Emailed PDF v{after['version']}"
    elif event["action"] == "sourcing.decide" and after.get("routes"):
        rules = sorted({str(line["rule"]) for line in after["routes"].values() if line.get("rule")})
        reason = " · ".join(rules) or reason
    elif event["action"] == "request.submit" and after.get("rule") and after.get("version"):
        reason = " · ".join(filter(None, [reason, f"Rule {after['rule']} v{after['version']}"]))
    return Station(
        AUDIT_LABELS[event["action"]],
        {"kind": kind, "ref": ref, "version": None},
        event["at"],
        "person" if person else "automatic",
        reason,
    )


def links(db: Session, records: set[Record], may_read: Callable[[Record], bool]) -> dict[Record, set[Record]]:
    by_kind: dict[str, list[str]] = defaultdict(list)
    for kind, ref in records:
        by_kind[kind].append(ref)
    parents: dict[Record, set[Record]] = defaultdict(set)
    for row in rows(
        db,
        _LINKS,
        rfqs=by_kind["rfq"],
        orders=by_kind["po"],
        requests=by_kind["request"],
        material=by_kind["material_request"],
        checks=by_kind["stock_check"],
    ):
        child = row["kind"], row["ref"]
        parent = row["parent_kind"], row["parent"]
        if parent in records or may_read(parent):
            parents[child].add(parent)
    return parents


def _trigger(key: Record, stations: list[Station]) -> dict[str, Any]:
    kind, ref = key
    preferred = {"request": AUDIT_LABELS["request.approved"], "mrp_run": AUDIT_LABELS["mrp.release"]}
    own = [station for station in stations if station.key == key]
    event = next((station for station in own if station.label == preferred.get(kind)), None)
    event = event or (own[0] if own else None)
    return {"kind": kind, "ref": ref, "label": event.label if event else None, "at": event.at if event else None}


def build(
    stations: list[Station],
    parents: dict[Record, set[Record]],
    anchors: set[Record],
) -> list[dict[str, Any]]:
    """Follow each document upstream only, even if it serves multiple requests."""

    def roots(key: Record) -> set[Record]:
        upstream = parents.get(key, set())
        if key[0] == "request":
            # A material request is the bridge from a released MRP run to its purchase request.
            upstream = {parent for parent in upstream if parents.get(parent)}
        return {root for parent in upstream for root in roots(parent)} or {key}

    active = {root for key in anchors for root in roots(key)}
    grouped: dict[Record, list[Station]] = defaultdict(list)
    for station in sorted(stations, key=lambda item: item.at):
        for root in sorted(roots(station.key) & active):
            if root[0] != "request" or station.label != AUDIT_LABELS["request.create"]:
                grouped[root].append(station)

    return [
        {"trigger": _trigger(key, items), "stations": [asdict(station) for station in items]}
        for key, items in sorted(grouped.items(), key=lambda entry: (entry[1][0].at, entry[0]), reverse=True)
    ]
