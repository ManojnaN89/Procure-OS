"""Project recorded procurement activity into chronological chains."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from p2p.platform.rows import rows

Record = tuple[str, str]
State = Literal["automatic", "person", "waiting"]

AUDIT_LABELS = {
    "mrp.release": "MRP released",
    "material_request.create": "Demand raised",
    "stock_check.confirm": "Stock checked",
    "request.create": "Request drafted",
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
    select id, entity, entity_id, action, at, actor_type, actor_id, after
    from audit_event
    where at >= :start and at < :end and action = any(:actions)
    order by at, id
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


@dataclass(frozen=True)
class Station:
    label: str
    record: dict[str, Any]
    at: datetime
    state: State = "automatic"

    @property
    def key(self) -> Record:
        return self.record["kind"], self.record["ref"]


def audit_events(db: Session, start: datetime, end: datetime) -> list[dict[str, Any]]:
    return rows(db, _AUDIT, start=start, end=end, actions=list(AUDIT_LABELS))


def audit_record(event: dict[str, Any]) -> Record:
    if event["action"] == "stock_check.confirm" and (event["after"] or {}).get("check"):
        return "stock_check", event["after"]["check"]
    return event["entity"], event["entity_id"]


def audit_station(event: dict[str, Any]) -> Station:
    kind, ref = audit_record(event)
    person = event["actor_type"] == "user" and event["action"] in _PERSON_STEPS
    return Station(
        AUDIT_LABELS[event["action"]],
        {"kind": kind, "ref": ref, "version": None},
        event["at"],
        "person" if person else "automatic",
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
