"""Project supplier fulfilment from committed goods receipt and demand allocation facts."""

import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, business_now
from p2p.orders import autopilot_followup
from p2p.platform import audit, events
from p2p.platform.sod import Actor
from p2p.receiving import kinds

EVENT = "autopilot.receipt_changed"
ZERO = Decimal(0)


class ReceiptProgressError(ValueError):
    pass


def allocations(db: Session, *, po_no: str | None = None, case_key: str | None = None) -> list[dict[str, Any]]:
    """Use Step 6's request links and the order's source quantities, including historical allocations."""
    if not db.execute(text("select to_regclass('autopilot_demand_link')")).scalar():
        return []
    rows = db.execute(
        text(f"""
        select s.id as source_id, s.po_no, s.po_line_no, p.version as po_version,
               p.ship_to_location, p.status as po_status, s.status as source_status, s.qty as source_qty,
               l.status as line_status, l.short_closed_qty,
               d.case_key, d.requester, d.department_code as department, coalesce(s.need_by, d.need_by) as need_by,
               d.id as demand_id, least(s.qty, x.qty) as required,
               greatest(x.qty, (select max(a.qty) from autopilot_demand_link a
                         where a.demand_id = d.id and a.role = 'request')) as demand_required
        from autopilot_demand_link x join autopilot_demand_line d on d.id = x.demand_id
        join po_line_source s on s.request_no = x.document_ref and cast(s.request_line_no as text) = x.document_line
        join po p on p.no = s.po_no
        join po_line l on l.po_no = s.po_no and l.line_no = s.po_line_no
        {kinds.SERVICE_JOINS}
        where ({kinds.IS_SERVICE}) is not true and x.document_type = 'request' and x.role = 'request' and (cast(:po as text) is null or s.po_no = :po)
          and (cast(:case as text) is null or d.case_key = :case)
        order by coalesce(s.need_by, d.need_by) nulls last, d.case_key, s.id
    """),  # noqa: S608 - existing goods classification
        {"po": po_no, "case": case_key},
    ).mappings()
    return [dict(row) for row in rows]


def attribute(
    requirements: dict[tuple[str, int], Decimal],
    facts: list[dict[str, Any]],
) -> tuple[dict[tuple[str, int], Decimal], dict[tuple[str, int], datetime], dict[tuple[str, int], set[str]]]:
    """Replay acceptance and removals. Removing an earlier receipt removes its own credits."""
    accepted = dict.fromkeys(requirements, ZERO)
    completed: dict[tuple[str, int], datetime] = {}
    credits: dict[str, dict[tuple[str, int], Decimal]] = {}
    surplus: dict[str, Decimal] = defaultdict(Decimal)
    for fact in facts:
        ref, qty = fact["ref"], Decimal(fact["qty"])
        if fact["kind"] == "accept":
            shares = credits.setdefault(ref, {})
            for key, required in requirements.items():
                share = min(qty, required - accepted[key])
                if share <= 0:
                    continue
                accepted[key] += share
                shares[key] = shares.get(key, ZERO) + share
                qty -= share
                if accepted[key] == required:
                    completed[key] = fact["at"]
            surplus[ref] += qty
        else:
            refs = [ref] if ref else list(reversed(credits))
            for receipt in refs:
                unallocated = min(qty, surplus[receipt])
                qty -= unallocated
                surplus[receipt] -= unallocated
                shares = credits.get(receipt, {})
                for key in reversed(shares):
                    removed = min(qty, shares[key])
                    shares[key] -= removed
                    accepted[key] -= removed
                    qty -= removed
                    if removed:
                        completed.pop(key, None)
    refs_by_source: dict[tuple[str, int], set[str]] = defaultdict(set)
    for receipt, shares in credits.items():
        for key, qty in shares.items():
            if qty:
                refs_by_source[key].add(receipt)
    return accepted, completed, refs_by_source


def _facts(db: Session, po_no: str, line_no: int) -> list[dict[str, Any]]:
    rows = db.execute(
        text("""
        with receipts as (
            select g.gr_no, g.qty_accepted - coalesce(g.qty_excess, 0) as qty,
                   case when i.at is not null then r.inspected_at else r.gate_entry_at end as accepted_at,
                   coalesce(i.at, p.at, r.created_at) as recorded_at, r.status, r.reversed_on
            from gr_line g join goods_receipt r on r.no = g.gr_no
            left join lateral (
                select at from audit_event a where a.action = 'grn.inspect' and a.entity_id = r.no
                  and (a.after -> 'accepted') ? g.po_line_no::text order by id desc limit 1
            ) i on true
            left join lateral (
                select at from audit_event where action = 'grn.post' and entity_id = r.no order by id limit 1
            ) p on true
            where g.po_no = :po and g.po_line_no = :line and g.qty_accepted > coalesce(g.qty_excess, 0)
        )
        select 'accept' as kind, gr_no as ref, qty, accepted_at as at, recorded_at from receipts
        union all
        select 'accept', e.gr_no, e.qty, e.decided_at, e.decided_at from receipt_excess e
        where e.po_no = :po and e.po_line_no = :line and e.status = 'accepted' and e.decided_at is not null
        union all
        select 'reverse', g.gr_no, g.qty + coalesce((
            select sum(e.qty) from receipt_excess e where e.gr_no = g.gr_no and e.po_line_no = :line
              and e.status = 'accepted'
        ), 0), coalesce(a.at, greatest(g.reversed_on::timestamptz, g.accepted_at)),
               coalesce(a.at, greatest(g.reversed_on::timestamptz, g.recorded_at))
        from receipts g left join lateral (
            select at from audit_event where action = 'grn.reverse' and entity_id = g.gr_no order by id desc limit 1
        ) a on true where g.status = 'reversed'
        union all
        select 'return', l.gr_no, l.qty, coalesce(a.at, greatest(r.dispatched_on::timestamptz, r.created_at)),
               coalesce(a.at, greatest(r.dispatched_on::timestamptz, r.created_at))
        from supplier_return_line l join supplier_return r on r.no = l.return_no
        left join lateral (
            select at from audit_event where action = 'return.dispatch' and entity_id = r.no order by id desc limit 1
        ) a on true
        where l.po_no = :po and l.po_line_no = :line and l.counted and r.status = 'dispatched'
        order by recorded_at, kind, ref
    """),
        {"po": po_no, "line": line_no},
    ).mappings()
    return [dict(row) for row in rows]


def _quality(db: Session, po_no: str, line_no: int) -> tuple[Decimal, Decimal, list[str], str | None]:
    row = db.execute(
        text("""
        select coalesce(sum(g.qty_received) filter (where g.qty_accepted is null and r.inspection_status = 'pending'), 0),
               coalesce(sum(g.qty_rejected), 0), array_agg(g.gr_no order by g.gr_no),
               max(g.reject_reason) filter (where g.qty_rejected > 0)
        from gr_line g join goods_receipt r on r.no = g.gr_no
        where g.po_no = :po and g.po_line_no = :line and r.status <> 'reversed'
    """),
        {"po": po_no, "line": line_no},
    ).one()
    return Decimal(row[0]), Decimal(row[1]), list(row[2] or []), row[3]


def _project(db: Session, po_no: str, rows: list[dict[str, Any]], event_key: str, now: datetime) -> None:
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[row["po_line_no"]].append(row)
    for line_no, group in groups.items():
        sources = [
            dict(row)
            for row in db.execute(
                text("""
            select id, qty, need_by from po_line_source where po_no = :p and po_line_no = :line
        """),
                {"p": po_no, "line": line_no},
            ).mappings()
        ]
        remaining_source = {row["id"]: Decimal(row["qty"]) for row in sources}
        by_order = []
        for row in group:
            source_id = row["source_id"]
            qty = min(remaining_source[source_id], Decimal(row["required"]))
            remaining_source[source_id] -= qty
            row["required"] = qty
            by_order.append((row["need_by"] or date.max, row["case_key"], source_id, qty))
        for src in sources:
            if remaining_source[src["id"]]:
                by_order.append((src["need_by"] or date.max, "", src["id"], remaining_source[src["id"]]))
        requirements = {(key, source_id): qty for _, key, source_id, qty in sorted(by_order)}
        accepted, completed, credited_refs = attribute(requirements, _facts(db, po_no, line_no))
        pending, rejected, physical_refs, rejection = _quality(db, po_no, line_no)
        for row in group:
            key = row["case_key"], row["source_id"]
            remaining = requirements[key] - accepted[key]
            held = min(pending, remaining)
            refused = min(rejected, requirements[key])
            pending -= held
            rejected -= refused
            terminal = row["po_status"] in ("cancelled", "closed") and row["line_status"] != "short_closed"
            state = (
                "received"
                if not remaining
                else "closed_unfulfilled"
                if terminal
                else "inspection_pending"
                if held
                else "partial"
                if accepted[key]
                else "awaiting_receipt"
            )
            reason = (
                None
                if not remaining
                else "waiting for replacement"
                if row["line_status"] == "short_closed"
                else "inspection pending"
                if held == remaining
                else rejection
                if refused
                else None
            )
            refs = sorted(credited_refs[key] | (set(physical_refs) if held or refused else set()))
            db.execute(
                text("""
                insert into autopilot_receipt_state
                    (case_key, source_id, po_no, po_version, po_line_no, demand_id, demand_required, required, accepted, pending_inspection,
                     rejected, remaining, status, open_reason, receipt_refs, updated_at, completed_at, last_event_key)
                values (:case_key, :source_id, :po_no, :po_version, :po_line_no, :demand_id, :demand_required, :required, :accepted, :pending,
                        :rejected, :remaining, :status, :reason, cast(:refs as jsonb), :now, :completed, :event)
                on conflict (case_key, source_id) do update set
                    po_version = excluded.po_version, demand_required = excluded.demand_required, required = excluded.required, accepted = excluded.accepted,
                    pending_inspection = excluded.pending_inspection, rejected = excluded.rejected,
                    remaining = excluded.remaining, status = excluded.status, open_reason = excluded.open_reason,
                    receipt_refs = excluded.receipt_refs, updated_at = excluded.updated_at,
                    completed_at = excluded.completed_at, last_event_key = excluded.last_event_key
            """),
                {
                    **row,
                    "accepted": accepted[key],
                    "pending": held,
                    "rejected": refused,
                    "remaining": remaining,
                    "status": state,
                    "reason": reason,
                    "refs": json.dumps(refs),
                    "now": now,
                    "completed": completed.get(key),
                    "event": event_key,
                },
            )


def progress(
    db: Session, case_key: str, *, visible_sources: set[int] | None = None, cleared_po: str | None = None
) -> dict[str, Any]:
    rows = [
        dict(row)
        for row in db.execute(
            text("select * from autopilot_receipt_state where case_key = :case order by po_no, po_line_no, source_id"),
            {"case": case_key},
        ).mappings()
    ]
    saved = {row["source_id"] for row in rows}
    for row in allocations(db, case_key=case_key):
        if row["source_id"] not in saved:
            rows.append(
                {
                    **row,
                    "accepted": ZERO,
                    "pending_inspection": ZERO,
                    "rejected": ZERO,
                    "remaining": row["required"],
                    "status": "awaiting_receipt",
                    "open_reason": None,
                    "completed_at": None,
                    "receipt_refs": [],
                }
            )
    state = "awaiting_receipt"
    current = [r for r in rows if r["open_reason"] != "waiting for replacement"]
    original = [r for r in rows if r["open_reason"] == "waiting for replacement"]
    coverage: dict[int, Decimal] = defaultdict(Decimal)
    target: dict[int, Decimal] = defaultdict(Decimal)
    for r in rows:
        coverage[r["demand_id"]] += r["accepted"]
        target[r["demand_id"]] = max(target[r["demand_id"]], r["demand_required"])
    fulfilled = all(coverage[key] >= qty for key, qty in target.items())
    if rows and fulfilled and all(r["status"] == "received" for r in current):
        state = "received"
    elif rows and not original and all(r["status"] in ("received", "closed_unfulfilled") for r in rows):
        state = "closed_unfulfilled"
    elif any(r["pending_inspection"] for r in rows):
        state = "inspection_pending"
    elif any(r["accepted"] for r in rows):
        state = "partial"
    when = max((r["completed_at"] for r in rows if r["completed_at"]), default=None) if state == "received" else None
    visible = [r for r in rows if visible_sources is None or r["source_id"] in visible_sources]
    lines = [
        {
            "po_no": r["po_no"],
            "version": r["po_version"],
            "line_no": r["po_line_no"],
            "open_reason": r["open_reason"],
            **{key: str(r[key]) for key in ("required", "accepted", "pending_inspection", "rejected", "remaining")},
        }
        for r in visible
    ]
    refs = sorted({ref for r in visible for ref in r["receipt_refs"]})
    stops = {r["open_reason"] for r in visible if r["open_reason"]}
    pos = sorted({r["po_no"] for r in visible if r["po_no"] != cleared_po})
    if pos:
        for held in db.execute(
            text("""
            select distinct on (po_no) stopped, result from autopilot_receipt_event
            where po_no = any(:pos) order by po_no, recorded_at desc, event_key desc
        """),
            {"pos": pos},
        ).all():
            if held.stopped:
                stops.update(held.result.get("stops", {}).get(case_key, []))
    return {
        "case_key": case_key,
        "state": state,
        "completed_at": when.isoformat() if when else None,
        "lines": lines,
        "receipt_refs": refs,
        "stops": sorted(stops),
    }


def reconcile_receipt(
    db: Session,
    tenant: str,
    po_no: str,
    *,
    receipt_ref: str,
    event_key: str,
    now: datetime,
) -> dict[str, Any]:
    return _reconcile(db, tenant, po_no, receipt_ref=receipt_ref, event_key=event_key, now=now)


def receipt_order(db: Session, ref: str, allowed: set[str]) -> str:
    orders = (
        db.execute(
            text("""
        select distinct po_no from goods_receipt
        where (no = :ref or external_ref = :ref) and po_no = any(:orders)
    """),
            {"ref": ref, "orders": sorted(allowed)},
        )
        .scalars()
        .all()
    )
    if len(orders) != 1:
        raise ReceiptProgressError("Select a recorded receipt for an order you supervise.")
    return str(orders[0])


def review(
    db: Session,
    tenant: str,
    po_no: str,
    *,
    receipt_ref: str,
    event_key: str,
    now: datetime,
    actor: Actor,
    reason: str,
) -> dict[str, Any]:
    if not reason.strip():
        raise ReceiptProgressError("Enter a reason for reviewing the receipt.")
    return _reconcile(db, tenant, po_no, receipt_ref=receipt_ref, event_key=event_key, now=now, review=(actor, reason))


def _reconcile(
    db: Session,
    tenant: str,
    po_no: str,
    *,
    receipt_ref: str,
    event_key: str,
    now: datetime,
    review: tuple[Actor, str] | None = None,
) -> dict[str, Any]:
    po = db.execute(text("select * from po where no = :po for update"), {"po": po_no}).mappings().first()
    if (
        po is None
        or not db.execute(
            text("""
        select 1 from goods_receipt where po_no = :po and (no = :ref or external_ref = :ref)
        union all
        select 1 from po_short_close where po_no = :po and status = 'closed'
          and :ref = 'short-close:' || id::text
        union all
        select 1 from supplier_return_line l join supplier_return r on r.no = l.return_no
        where l.po_no = :po and l.return_no = :ref and l.counted and r.status = 'dispatched'
    """),
            {"po": po_no, "ref": receipt_ref},
        ).first()
    ):
        raise ReceiptProgressError("The recorded receipt does not belong to this order.")
    old = db.execute(text("select * from autopilot_receipt_event where event_key = :key"), {"key": event_key}).first()
    if old:
        if (old.po_no, old.receipt_ref) != (po_no, receipt_ref):
            raise ReceiptProgressError("The event key belongs to another receipt.")
        return {k: old.result[k] for k in ("event_key", "cases")}
    rows = allocations(db, po_no=po_no)
    keys = sorted({r["case_key"] for r in rows})
    db.execute(text("select pg_advisory_xact_lock(hashtext('autopilot_receipt_state'))"))
    before = {key: progress(db, key) for key in keys}
    if not keys:
        return {"event_key": event_key, "cases": []}
    if review is None:
        erp = (
            db.execute(
                text("""
            select 1 from goods_receipt where po_no = :po and (no = :ref or external_ref = :ref)
              and source = 'erp'
        """),
                {"po": po_no, "ref": receipt_ref},
            ).first()
            is not None
        )
        holds: dict[str, list[str]] = {}
        for key in keys:
            decision = autopilot_followup.gate(
                db,
                tenant,
                "receipt.reconcile",
                dict(po),
                now=now,
                attempt_key=event_key,
                facts={
                    "authenticated": True,
                    "receipt_ref": receipt_ref,
                    **({"erp_entities": ["goods_receipts"]} if erp else {}),
                },
                case_key=key,
            )
            external = decision.get("outcome") == "external"
            if external and erp:
                from p2p.agents import autopilot

                clean = all(
                    (check["status"] if isinstance(check, dict) else check.status) != "fail"
                    for check in decision.get("checks", ())
                )
                external = clean and not autopilot.policy_in_force(db, now.astimezone(IST).date()).trial_mode
            if not decision["allowed"] and not (external and erp):
                holds[key] = [str(decision["reason_code"])]
        if holds:
            result = {
                "event_key": event_key,
                "cases": [
                    {**before[key], "stops": sorted(set(before[key]["stops"] + holds.get(key, [])))} for key in keys
                ],
            }
            _save_event(db, po_no, receipt_ref, event_key, {**result, "stops": holds}, audit.SYSTEM, None)
            return result
    _project(db, po_no, rows, event_key, now)
    cases = [progress(db, key, cleared_po=po_no) for key in keys]
    actor, reason = review or (audit.SYSTEM, None)
    for case in cases:
        key = case["case_key"]
        if case["state"] == "received" and before[key]["state"] != "received":
            events.record(
                db,
                "autopilot.received",
                f"{key}:{event_key}",
                source=EVENT,
                payload=case,
                occurred_at=datetime.fromisoformat(case["completed_at"]),
            )
        elif before[key]["state"] == "received" and case["state"] != "received":
            events.record(
                db,
                "autopilot.receipt_reopened",
                f"{key}:{event_key}",
                source=EVENT,
                payload={**case, "receipt_ref": receipt_ref, "reason": event_key.split(":", 1)[0]},
                occurred_at=now,
            )
    result = {"event_key": event_key, "cases": cases}
    _save_event(db, po_no, receipt_ref, event_key, result, actor, reason)
    return result


def _save_event(
    db: Session,
    po_no: str,
    receipt_ref: str,
    event_key: str,
    result: dict[str, Any],
    actor: Actor,
    reason: str | None,
) -> None:
    db.execute(
        text("""
        insert into autopilot_receipt_event (event_key, po_no, receipt_ref, stopped, result)
        values (:key, :po, :ref, :stopped, cast(:result as jsonb))
    """),
        {
            "key": event_key,
            "po": po_no,
            "ref": receipt_ref,
            "stopped": bool(result.get("stops")),
            "result": json.dumps(result, default=str),
        },
    )
    audit.record(db, actor, "autopilot.receipt_reconcile", "po", po_no, after=result, reason=reason)


def short_closed(db: Session, po_no: str, close_id: int, *, on: date) -> None:
    queue(db, po_no, f"short-close:{close_id}", "short_close", on=on)


def queue(db: Session, po_no: str, receipt_ref: str, change: str, *, on: date) -> None:
    """Queue in the receipt transaction. The worker reads the committed domain record."""
    if allocations(db, po_no=po_no):
        identity = sha256(f"{po_no}:{receipt_ref}:{change}".encode()).hexdigest()
        events.emit(
            db,
            EVENT,
            f"{change.split(':', 1)[0]}:{identity}",
            source=EVENT,
            payload={"po_no": po_no, "receipt_ref": receipt_ref, "business_date": on.isoformat()},
        )


@events.route(EVENT)
def _route(db: Session, tenant: str, event: events.EventRow) -> None:
    reconcile_receipt(
        db,
        tenant,
        event.payload["po_no"],
        receipt_ref=event.payload["receipt_ref"],
        event_key=event.key,
        now=business_now(),
    )
