"""The store check as a proposal the storekeeper answers (D-4, brief 5.4).

A check reads the stock once and writes down what it saw: usable, quarantine, blocked, safety, free, the supply that is
usable in time and the supply that comes late, what it would set aside and what would still be short. Nothing is reserved
and no purchase request is raised until a person confirms it. Confirming revalidates under the same per item-location
locks: if anything moved since the proposal (another request took stock, a receipt, a cancellation), the check is
superseded and a fresh one is proposed instead, so two confirmations can never set the same stock aside twice.

Supply counts for the need only under D-5, the one rule MRP nets with too: an order line counts from the day its goods
can be used, its promise plus the receiving and inspection buffer of working days (`formulas/material.in_time`). Which
order line covers which material request line is recorded when the check is confirmed (`supply_peg`), so MRP and a later
check never count the same incoming twice.

Three guards apply to a confirmation. Stock that is older than the company's `stock_freshness_days` blocks it, naming the
age and the threshold. The person who asked for the material (its creator, or the head of the department it is planned
for) cannot confirm it: segregation of duties, as on an approval. Demand from production orders, joiner plans and
released MRP plans is nobody's own ask, so whoever released it may confirm it.

A correction may only lower the usable quantity, with a reason (the owner's decision O-6). The count service posts a
small difference automatically and sends larger differences to a second person.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_jobs
from p2p.approvals import deputies, workflow
from p2p.approvals.rules import ApprovalRuleError
from p2p.approvals.workflow import ApprovalError, org_code_of
from p2p.formulas import material as rules
from p2p.formulas.calendar import IST, business_now, business_today
from p2p.formulas.money import format_qty
from p2p.invoices.track import Reader
from p2p.platform import audit, input_policy, notifications, permissions, settings, task_lifecycle, tasks, tenants
from p2p.platform.sod import Actor
from p2p.receiving import batches
from p2p.requests import demand_changes, demand_sources, drafts, material, reservation, shortage_cases, supply_dates

ZERO = Decimal(0)
RULE_VERSION = "stock check v2 (D-5)"
FRESHNESS_DEFAULT = "90"  # days a stock figure may be old before a confirmation is refused
KIND_DISCREPANCY = "stock_discrepancy"

AUTOPILOT_IDENTITY = "service:autopilot"  # agents.autopilot.ACTOR, which builds on this module
log = logging.getLogger(__name__)


class StockCheckError(Exception):
    """The check cannot be proposed, confirmed or corrected as asked."""


class Stale(StockCheckError):
    """The stock changed since the proposal: it is superseded and a fresh one is ready."""

    def __init__(self, message: str, replacement: str | None) -> None:
        super().__init__(message)
        self.replacement = replacement


def _after_change(replacement: str | None, flagged: bool) -> str:
    """What happens next when the stock moved under a check: its replacement, the shortage case a person now has, or nothing."""
    if replacement:
        return f"Review {replacement} before confirming."
    if flagged:
        return "A new check could not be made; the lines still short are on the Exceptions list for the planner."
    return "Nothing is left to confirm."


@dataclass
class Planned:
    """What a check would do to one line, before anything is written."""

    row: dict[str, Any]
    usable: Decimal
    quarantine: Decimal
    blocked: Decimal
    safety: Decimal
    free: Decimal
    timely: Decimal
    late: Decimal
    from_stock: Decimal
    uncovered: Decimal
    from_incoming: Decimal = ZERO  # cover standing on a purchase order the supplier has promised (D-5)
    ordered: list[rules.Part] = field(default_factory=list)  # those order lines, to peg on confirmation
    stock_as_of: date | None = None  # the day the stock last moved at the place
    excluded: Decimal = ZERO  # usable stock whose batch cannot serve this line's need (expired, too short a shelf life)
    excluded_reason: str | None = None


def _quality(db: Session, items: list[str]) -> dict[tuple[str, str, str], Decimal]:
    """Stock on hand per item, location and quality: the ledger view the Stock screen reads, where a return to the
    supplier, a scrap and a reversed receipt leave."""
    if not items:
        return {}
    rows = db.execute(
        text("select item_code, location_code, quality, qty from stock_quality_level where item_code = any(:i)"),
        {"i": sorted(set(items))},
    )
    return {(str(i), str(loc), str(q)): Decimal(v or 0) for i, loc, q, v in rows}


def _usable(db: Session, items: list[str]) -> dict[tuple[str, str], Decimal]:
    if not items:
        return {}
    rows = db.execute(
        text("select item_code, location_code, on_hand from stock_level where item_code = any(:i)"),
        {"i": sorted(set(items))},
    )
    return {(str(i), str(loc)): Decimal(v or 0) for i, loc, v in rows}


def _last_movement(db: Session, places: list[reservation.Place]) -> dict[reservation.Place, date]:
    """The day stock last moved at each item-location: how old the figure a check is confirmed on is."""
    if not places:
        return {}
    rows = db.execute(
        text(
            "select item_code, location_code, max(date) from stock_movement "
            "where item_code = any(:i) group by item_code, location_code"
        ),
        {"i": sorted({i for i, _ in places})},
    )
    found = {(str(i), str(loc)): d for i, loc, d in rows}
    return {p: found[p] for p in places if p in found}


def freshness_days(db: Session) -> int:
    """How old a stock figure may be before a check may not be confirmed (a company setting)."""
    return int(settings.number(db, "stock_freshness_days", FRESHNESS_DEFAULT))


def _tenant_of(db: Session, tenant: str | None) -> str | None:
    """The company this session is on: what a case or a notification needs, when the caller did not name it."""
    if tenant:
        return tenant
    try:
        return tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    except Exception:  # noqa: BLE001 - a session on a database the control table does not name
        return None


class _Undo(Exception):
    """Raised inside the savepoint that works the check out, to leave the database as it was."""


def _snapshot(db: Session, actor: Actor, rows: list[dict[str, Any]], as_of: date) -> list[Planned]:
    """What the check would do to these lines, worked out by the one allocation the reservation service uses and then
    undone (a savepoint): no stock is set aside and no request is cut by reading a check."""
    if not rows:
        return []
    gross = [r for r in rows if r.get("basis") != "net"]
    quality = _quality(db, [r["item_code"] for r in rows])
    usable = _usable(db, [r["item_code"] for r in rows])
    places = sorted({(r["item_code"], r["location_code"]) for r in rows})
    safety = reservation.safety_stock(db, places)
    moved = _last_movement(db, places)
    copies = [dict(r) for r in rows]
    taken: dict[int, Decimal] = {}
    free: dict[tuple[str, str], Decimal] = {}
    try:
        with db.begin_nested():
            free = reservation.lock(db, copies)
            taken, _ = reservation.reserve(db, actor, copies, free, today=as_of)
            dated = supply_dates.cover_by_date(db, gross, as_of) if gross else {}
            raise _Undo
    except _Undo:
        pass
    planned: list[Planned] = []
    by_copy = {c["id"]: c for c in copies}
    for row in rows:
        place = (row["item_code"], row["location_code"])
        cover = dated.get(row["id"])
        after = by_copy[row["id"]]
        got = taken.get(row["id"], ZERO)
        coming = cover.timely + cover.late if cover is not None else after["requested_qty"]
        uncovered = rules.still_short(after["need_qty"], after["issued_qty"], after["reserved_qty"], coming)
        excluded, excluded_reason = batches.exclusions(
            db, row["item_code"], row["location_code"], need_by=row["need_by"] or as_of, today=as_of
        )
        planned.append(
            Planned(
                row=row,
                usable=usable.get(place, ZERO),
                quarantine=quality.get((*place, "quarantine"), ZERO),
                blocked=quality.get((*place, "blocked"), ZERO),
                safety=safety.get(place, ZERO),
                free=free.get(place, ZERO),
                timely=cover.timely if cover else ZERO,
                late=cover.late if cover else ZERO,
                from_stock=got,
                uncovered=uncovered,
                from_incoming=sum((p.qty for p in cover.ordered), ZERO) if cover else ZERO,
                ordered=list(cover.ordered) if cover else [],
                stock_as_of=moved.get(place),
                excluded=excluded,
                excluded_reason=excluded_reason,
            )
        )
    return planned


def _open_rows(
    db: Session,
    *,
    places: list[reservation.Place] | None,
    location: str | None,
    only_mr: str | None,
    mr_nos: list[str] | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    wanted = set(places or ())
    named = set(mr_nos or ())
    items = sorted({i for i, _ in wanted}) if wanted and not named else None
    rows = reservation.open_lines(db, location=location, items=items, today=today)
    return [
        r
        for r in rows
        if (
            r["mr_no"] in named or (r["item_code"], r["location_code"]) in wanted or (places is None and mr_nos is None)
        )
        and (only_mr is None or r["mr_no"] == only_mr)
    ]


def _unanswered_lines(
    db: Session, rows: list[dict[str, Any]], *, location: str | None, today: date
) -> list[dict[str, Any]]:
    """A request that already has a proposal waiting gets its fresh one for every open line, not just the lines at the
    places that moved: the new proposal replaces the old, so lines left out would lose their check altogether."""
    waiting = {
        str(r[0])
        for r in db.execute(
            text("select distinct mr_no from stock_check where status = 'proposed' and mr_no = any(:m)"),
            {"m": sorted({r["mr_no"] for r in rows})},
        )
    }
    have = {r["id"] for r in rows}
    return [
        r
        for r in _open_rows(db, places=None, location=location, only_mr=None, today=today)
        if r["mr_no"] in waiting and r["id"] not in have
    ]


def _unchanged(db: Session, mr_no: str, lines: list[Planned], submit: bool | None) -> str | None:
    """The proposal waiting for this request already says what a fresh one would: the same lines, needs, stock taken,
    incoming counted, shortage and the age of the stock. Confirming checks exactly these figures again, so replacing it would only make the
    storekeeper review a check with nothing new in it. Returns its number."""
    waiting = db.execute(
        text(
            "select l.mr_line_id, l.need_qty, l.need_by, l.from_stock, l.uncovered, l.from_incoming, l.stock_as_of, "
            "c.submit_after, c.no "
            "from stock_check c join stock_check_line l on l.check_id = c.id "
            "where c.mr_no = :m and c.status = 'proposed'"
        ),
        {"m": mr_no},
    ).all()
    if not waiting or (submit is not None and any(w.submit_after != submit for w in waiting)):
        return None
    old = {(w[0], w[1], w[2], w[3], w[4], w[5], w[6]) for w in waiting}
    fresh = {
        (p.row["id"], p.row["need_qty"], p.row["need_by"], p.from_stock, p.uncovered, p.from_incoming, p.stock_as_of)
        for p in lines
    }
    return str(waiting[0].no) if old == fresh and len(waiting) == len(lines) else None


def _store(
    db: Session, actor: Actor, mr_no: str, planned: list[Planned], *, as_of: date, trigger: str, submit: bool | None
) -> str:
    """Write one proposal for a material request, superseding the one it replaces. Returns its number."""
    replaced = (
        db.execute(
            text("update stock_check set status = 'superseded' where mr_no = :m and status = 'proposed' returning no"),
            {"m": mr_no},
        )
        .scalars()
        .all()
    )
    check_id = int(
        db.execute(
            text(
                "insert into stock_check (no, mr_no, as_of, trigger, rule_version, submit_after) "
                "values ('SC-' || lpad(nextval('stock_check_no')::text, 6, '0'), :m, :d, :t, :v, :s) returning id"
            ),
            {"m": mr_no, "d": as_of, "t": trigger, "v": RULE_VERSION, "s": submit},
        ).scalar_one()
    )
    no = str(db.execute(text("select no from stock_check where id = :i"), {"i": check_id}).scalar_one())
    for old_no in replaced:
        audit.record(db, actor, "stock_check.supersede", "stock_check", old_no, after={"replacement": no})
    shortage_cases.close(db, shortage_cases.DROPPED, {"mr_no": mr_no}, f"{no} is proposed")
    for p in planned:
        db.execute(
            text(
                "insert into stock_check_line (check_id, mr_line_id, item_code, location_code, uom, need_by, need_qty, "
                "issued_qty, reserved_qty, usable, quarantine, blocked, safety, free, timely, late, from_stock, "
                "from_incoming, stock_as_of, uncovered, excluded_qty, excluded_reason) values "
                "(:c, :l, :i, :loc, :u, :n, :need, :iss, :res, :use, :q, :b, :s, :f, :t, :late, :from_stock, "
                ":from_incoming, :as_of, :uncovered, :excluded, :excluded_reason)"
            ),
            {
                "c": check_id,
                "l": p.row["id"],
                "i": p.row["item_code"],
                "loc": p.row["location_code"],
                "u": p.row["uom"],
                "n": p.row["need_by"],
                "need": p.row["need_qty"],
                "iss": p.row["issued_qty"],
                "res": p.row["reserved_qty"],
                "use": p.usable,
                "q": p.quarantine,
                "b": p.blocked,
                "s": p.safety,
                "f": p.free,
                "t": p.timely,
                "late": p.late,
                "from_stock": p.from_stock,
                "from_incoming": p.from_incoming,
                "as_of": p.stock_as_of,
                "uncovered": p.uncovered,
                "excluded": p.excluded,
                "excluded_reason": p.excluded_reason,
            },
        )
    return no


def propose(
    db: Session,
    actor: Actor = audit.SYSTEM,
    *,
    tenant: str | None = None,
    places: list[reservation.Place] | None = None,
    location: str | None = None,
    today: date | None = None,
    trigger: str = "check",
    only_mr: str | None = None,
    submit: bool | None = None,
    commit: bool = True,
    mr_nos: list[str] | None = None,
    skip_pending: bool = False,
    resume_check: str | None = None,
) -> material.CheckResult:
    """Propose checks for open lines at the requested places or on named material requests.

    A regular run leaves pending checks in place. A known change can replace a pending snapshot for the affected
    request. Nothing is reserved or bought here.
    """
    as_of = today or business_today()
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    rows = _open_rows(db, places=places, location=location, only_mr=only_mr, mr_nos=mr_nos, today=as_of)
    blocked = (
        set(
            db.execute(
                text("""
                select latest.mr_no from (
                    select distinct on (mr_no) mr_no, no, status from stock_check
                    where mr_no = any(:mrs) order by mr_no, id desc
                ) latest
                where latest.status = 'confirming' or (
                    latest.status = 'superseded' and latest.no is distinct from :resume
                    and exists (
                        select 1 from audit_event a where a.entity = 'stock_check' and a.entity_id = latest.no
                        and a.action in ('stock_check.send_back', 'stock_check.reject')
                    )
                )
                """),
                {"mrs": sorted({r["mr_no"] for r in rows}), "resume": resume_check},
            ).scalars()
        )
        if rows
        else set()
    )
    rows = [r for r in rows if r["mr_no"] not in blocked]
    result = material.CheckResult(as_of)
    checked_before: set[str] = set()
    if skip_pending and rows:
        existing = (
            db.execute(
                text("""
                select c.no, c.mr_no, m.order_no, c.status,
                       case when c.status = 'proposed' then (
                           select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0
                       ) end as short
                from stock_check c join material_request m on m.no = c.mr_no
                where c.mr_no = any(:m) and c.status in ('proposed', 'confirming', 'confirmed', 'corrected')
                order by c.no
            """),
                {"m": sorted({r["mr_no"] for r in rows})},
            )
            .mappings()
            .all()
        )
        pending = {r["mr_no"] for r in existing if r["status"] in {"proposed", "confirming"}}
        checked_before = {r["mr_no"] for r in existing if r["status"] in {"confirmed", "corrected"}}
        result.pending_checks = [
            {k: r[k] for k in ("no", "mr_no", "order_no", "short")} for r in existing if r["status"] == "proposed"
        ]
        rows = [r for r in rows if r["mr_no"] not in pending]
    if not rows:
        if commit:
            db.commit()
        return result
    if not skip_pending:
        rows += _unanswered_lines(db, rows, location=location, today=as_of)
    planned = _snapshot(db, actor, rows, as_of)
    by_mr: dict[str, list[Planned]] = {}
    for p in planned:
        by_mr.setdefault(p.row["mr_no"], []).append(p)
    for mr_no, lines in by_mr.items():
        if mr_no in checked_before and not any(p.from_stock or p.from_incoming or p.uncovered for p in lines):
            continue
        kept = None if skip_pending else _unchanged(db, mr_no, lines, submit)
        # nothing moved for this request: its waiting check stays, as the storekeeper last saw it
        no = kept or _store(db, actor, mr_no, lines, as_of=as_of, trigger=trigger, submit=submit)
        checked = material.Checked(mr_no, lines[0].row["order_no"], department=lines[0].row.get("department_code"))
        for p in lines:
            checked.lines.append(
                material.LineView(
                    p.row["id"], p.row["line_no"], p.row["item_code"], p.row["uom"], p.row["need_qty"],
                    p.row["reserved_qty"], p.row["issued_qty"], p.row["requested_qty"],
                )
            )  # fmt: skip
        result.requests.append(checked)
        result.checks.append(
            {
                "no": no,
                "mr_no": mr_no,
                "order_no": lines[0].row["order_no"],
                "short": sum(1 for p in lines if p.uncovered > 0),
            }
        )
        if kept:
            continue
        audit.record(
            db,
            actor,
            "stock_check.propose",
            "material_request",
            mr_no,
            after={
                "check": no,
                "trigger": trigger,
                "as_of": as_of.isoformat(),
                "lines": len(lines),
                "short": {p.row["item_code"]: str(p.uncovered) for p in lines if p.uncovered},
                "from_stock": {p.row["item_code"]: str(p.from_stock) for p in lines if p.from_stock},
            },
        )
    if result.checks:
        ai_jobs.monitor_after(db, as_of)
    if commit:
        db.commit()
    return result


def propose_one(
    db: Session,
    actor: Actor = audit.SYSTEM,
    mr_no: str = "",
    *,
    tenant: str | None = None,
    today: date | None = None,
    trigger: str = "manual",
) -> str | None:
    """Propose the check for one material request and return its number: the hook a manual material request calls after
    it is made (the request is not stock-checked until a storekeeper sees a proposal). Nothing is reserved."""
    result = propose(db, actor, tenant=tenant, today=today, trigger=trigger, only_mr=mr_no)
    return str(result.checks[0]["no"]) if result.checks else None


def _load(db: Session, check_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    head = db.execute(text("select * from stock_check where id = :i for update"), {"i": check_id}).mappings().first()
    if head is None:
        raise StockCheckError("there is no such stock check")
    lines = [
        dict(r)
        for r in db.execute(
            text("select * from stock_check_line where check_id = :c order by need_by, id"), {"c": check_id}
        ).mappings()
    ]
    return dict(head), lines


def _store_may_answer(db: Session, actor: Actor, head: dict[str, Any], tenant: str | None, on: date) -> str | None:
    """Check that this person may answer this check at the place it is at, and say whose deputy they act as.

    A store role can be limited to one place (WP3), and a storekeeper on leave can name a deputy for the store check
    (approvals/deputies.py): the deputy acts with the delegator's roles, and the audit row keeps the person it was for. A
    system or agent actor is not checked here: the route and the job that propose a check already decided that.
    """
    if actor.kind != "user" or tenant is None:
        return None
    location = db.execute(
        text("select location_code from material_request where no = :n"), {"n": head["mr_no"]}
    ).scalar()
    return deputies.authorise(
        db,
        tenant,
        int(actor.id),
        "material.manage",
        cover=deputies.STOCK_CHECK,
        location=str(location) if location else None,
        on=on,
    )


def _still_open(db: Session, line_ids: list[int]) -> set[int]:
    """Of these material request lines, the ones still open on an open request (a cancelled demand is not a shortage)."""
    return {
        int(i)
        for i in db.execute(
            text(
                "select l.id from material_request_line l join material_request m on m.no = l.mr_no "
                "where l.id = any(:ids) and l.status = 'open' and m.status = 'open'"
            ),
            {"ids": line_ids},
        ).scalars()
    }


def _first_need(lines: list[dict[str, Any]]) -> str | None:
    """The earliest need-by date of a check's short lines, in words."""
    days = [x["need_by"] for x in lines if Decimal(x["uncovered"]) > 0 and x.get("need_by")]
    return f"{min(days):%d %b %Y}" if days else None


def _head_of_department(db: Session, department: str | None) -> str | None:
    return drafts.department_head(db, department)


def _refuse_self(db: Session, actor: Actor, mr_no: str, mr: dict[str, Any], on_behalf: str | None) -> None:
    """Segregation of duties (G13): the person who asked for the material cannot confirm the check on their own demand.
    It binds people (and an agent standing in for one), never the system: a system confirmation goes through the
    autonomy gate (`confirm_without_person`)."""
    if actor.kind != "user" and not actor.acts_as:
        return
    mine = {actor.identity}
    if actor.kind == "user" and actor.id.isdigit():
        mine.add(f"user:{actor.id}")
        org = org_code_of(db, int(actor.id))
        if org:
            mine.add(org)
    if on_behalf:
        mine.add(on_behalf)
    if not mr["external_demand"] and (mr["created_by"] in mine or mr["requested_by"] in mine):
        raise StockCheckError(
            f"{mr_no} was raised by you: someone else in the store confirms its stock check (segregation of duties)"
        )
    head = _head_of_department(db, mr.get("department_code"))
    if head and head in mine:
        raise StockCheckError(
            f"you head the department {mr_no} is planned for: someone else in the store confirms its stock check "
            "(segregation of duties)"
        )


def _refuse_stale(db: Session, head: dict[str, Any], lines: list[dict[str, Any]], as_of: date) -> None:
    """A stock figure too old to be trusted may not be confirmed (the message names the age and the company threshold)."""
    days = freshness_days(db)
    stale: list[tuple[str, str, int]] = []
    for line in lines:
        raw = line.get("stock_as_of")
        if raw is None:
            continue
        stock_date = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        if not rules.fresh_enough(stock_date, as_of, days):
            age = rules.stock_age(stock_date, as_of)
            stale.append((str(line["item_code"]), str(line["location_code"]), int(age or 0)))
    if stale:
        item, place, age = stale[0]
        more = f" and {len(stale) - 1} more line{'s' if len(stale) > 2 else ''}" if len(stale) > 1 else ""
        raise StockCheckError(
            f"{head['no']} cannot be confirmed: the stock of {item} at {place} was last moved {age} days ago, more than "
            f"the {days} days this company allows{more}. Count the stock or refresh the stock data, then check again"
        )


def _pegs(db: Session, actor: Actor, mr_no: str, planned: dict[int, Planned], as_of: date) -> dict[str, Decimal]:
    """Record the order lines a confirmed line relies on, line by line, so no other check or MRP run counts them again
    (D-5, G2). Returns what was pegged, per order line."""
    pegged: dict[str, Decimal] = {}
    for line_id, p in planned.items():
        for part in p.ordered:
            ref = part.ref or {}
            db.execute(
                text(
                    "insert into supply_peg (po_no, po_line_no, item_code, location_code, mr_no, mr_line_id, qty, "
                    "pegged_by, pegged_at) values (:po, :line, :i, :loc, :mr, :ml, :q, :by, :at) "
                    "on conflict (po_no, po_line_no, mr_line_id) do update set qty = supply_peg.qty + excluded.qty"
                ),
                {
                    "po": ref.get("doc_no"),
                    "line": int(ref.get("line_no") or 0),
                    "i": p.row["item_code"],
                    "loc": p.row["location_code"],
                    "mr": mr_no,
                    "ml": line_id,
                    "q": part.qty,
                    "by": actor.identity,
                    "at": as_of,
                },
            )
            key = f"{ref.get('doc_no')}/{ref.get('line_no')}"
            pegged[key] = pegged.get(key, ZERO) + part.qty
    return pegged


def confirm(
    db: Session,
    actor: Actor,
    check_id: int,
    *,
    tenant: str | None = None,
    today: date | None = None,
    submit: bool | None = None,
    automatic: bool = False,
) -> dict[str, Any]:
    """Confirm a proposal: revalidate it, set the stock aside, peg the incoming it counted, raise the draft purchase
    request for what is still short and tell its owner. A proposal whose figures moved is superseded and replaced; it is
    not confirmed. `automatic` marks a confirmation the autonomy gate allowed (never in Phase 1: the gate is off)."""
    as_of = today or business_today()
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    head, lines = _load(db, check_id)
    if head["status"] != "proposed":
        if head["status"] == "superseded":
            replacement = db.scalar(
                text("""
                    select after->>'replacement' from audit_event
                    where entity = 'stock_check' and entity_id = :no and action = 'stock_check.supersede'
                    """),
                {"no": head["no"]},
            )
            if replacement:
                raise Stale(f"{head['no']} was replaced. Review {replacement} before confirming.", str(replacement))
        raise StockCheckError(f"{head['no']} is {head['status']}, not waiting for a person")
    on_behalf = _answer_permission(db, actor, head, tenant, as_of)
    _refuse_stale(db, head, lines, as_of)
    try:
        return _confirmed(
            db, actor, head, lines, as_of, tenant=tenant, submit=submit, automatic=automatic, on_behalf=on_behalf
        )
    except BaseException:
        db.rollback()
        raise


def _answer_permission(db: Session, actor: Actor, head: dict[str, Any], tenant: str | None, on: date) -> str | None:
    on_behalf = _store_may_answer(db, actor, head, tenant, on)
    mr_no = str(head["mr_no"])
    mr = (
        db.execute(
            text(
                "select m.created_by, m.requested_by, m.department_code, "
                # a released MRP plan is demand from the production orders, not the releaser's own ask
                "(m.source_kind in ('production_order', 'joiner', 'mrp')) as external_demand "
                "from material_request m where m.no = :m"
            ),
            {"m": mr_no},
        )
        .mappings()
        .first()
    )
    if mr is not None:
        _refuse_self(db, actor, mr_no, dict(mr), on_behalf)
    return on_behalf


def _planner_scope(db: Session, mr_no: str) -> dict[str, Any]:
    return dict(
        db.execute(
            text(
                "select location_code as location, department_code as department from material_request where no = :no"
            ),
            {"no": mr_no},
        )
        .mappings()
        .one()
    )


def can_plan(db: Session, user_id: int, mr_no: str) -> bool:
    return permissions.can(db, user_id, "mrp.release", **_planner_scope(db, mr_no))


def _planner(db: Session, mr_no: str) -> tuple[int, str] | None:
    """Prefer the planner who ran MRP or loaded the demand, then a planner with scope for the request."""
    planner = db.execute(
        text("""
            select p.user_id, p.display_name
            from user_profile p
            where exists (
                select 1 from user_role ur join role_permission rp on rp.role = ur.role
                where ur.user_id = p.user_id and rp.action = 'mrp.release'
                and (ur.scope_location is null or ur.scope_location = :location)
                and (ur.scope_department is null or ur.scope_department = :department)
            )
            order by exists (
                select 1 from material_request_line l join material_requirement q on q.id = l.requirement_id
                left join mrp_run r on r.id = q.mrp_run_id join demand_import i on i.id = q.import_id
                where l.mr_no = :no and (p.user_id = r.run_by or i.imported_by = 'user:' || p.user_id::text)
            ) desc, p.user_id
            limit 1
            """),
        {"no": mr_no, **_planner_scope(db, mr_no)},
    ).first()
    return (int(planner.user_id), str(planner.display_name)) if planner else None


def decide(
    db: Session,
    actor: Actor,
    check_id: int,
    action: Literal["send_back", "reject"],
    reason: str,
    *,
    tenant: str,
    today: date | None = None,
) -> dict[str, Any]:
    reason = reason.strip()
    if not reason:
        raise StockCheckError("Enter a reason.")
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    head, _ = _load(db, check_id)
    if head["status"] != "proposed":
        raise StockCheckError(f"{head['no']} has already moved on.")
    on_behalf = _answer_permission(db, actor, head, tenant, today or business_today())
    mr_no, no = str(head["mr_no"]), str(head["no"])
    status = "sent_back" if action == "send_back" else "rejected"
    planner = _planner(db, mr_no)
    if action == "send_back" and planner is None:
        raise StockCheckError("Assign a planner for this location before sending the check back.")
    # The snapshot is closed. Its more specific outcome and reason live in the decision's audit row.
    db.execute(text("update stock_check set status = 'superseded' where id = :i"), {"i": check_id})
    result = {
        "check": no,
        "mr_no": mr_no,
        "status": status,
        "reason": reason,
        "planner": planner[1] if planner else None,
    }
    audit.record(
        db,
        actor,
        f"stock_check.{action}",
        "stock_check",
        no,
        before={"status": "proposed"},
        after={**result, **({"on_behalf_of": on_behalf} if on_behalf else {})},
        reason=reason,
    )
    if planner:
        label = "sent back" if action == "send_back" else "rejected"
        notifications.notify(
            db,
            tenant,
            planner[0],
            "request",
            f"Stock check {no} {label}",
            reason,
            link=f"#/store-check/{no}",
            commit=False,
        )
    db.commit()
    return result


def planner_lines(db: Session, mr_no: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            text("""
                select q.*, l.id as mr_line_id, i.name as item_name, i.base_uom, i.attributes
                from material_request_line l join material_requirement q on q.id = l.requirement_id
                join material_request m on m.no = l.mr_no
                join item i on i.code = q.item_code
                where l.mr_no = :no and m.status = 'open' and l.status = 'open' order by l.line_no
                """),
            {"no": mr_no},
        ).mappings()
    ]


def _correct_demand(
    db: Session,
    tenant: str,
    actor: Actor,
    mr_no: str,
    edits: dict[int, tuple[Decimal | None, date | None]],
    today: date,
) -> demand_changes.Applier | None:
    if not edits:
        return None
    from p2p.requests.demand import reference_for_import  # noqa: PLC0415 - demand imports also propose stock checks

    reservation.lock(db, [{**row, "id": row["mr_line_id"]} for row in planner_lines(db, mr_no)])
    lines = {line["mr_line_id"]: line for line in planner_lines(db, mr_no)}
    ref = reference_for_import(db)
    policy = input_policy.load(db)
    changes = []
    for line_id, (qty, need_by) in edits.items():
        if line_id not in lines:
            raise StockCheckError("A line was closed. Reload the stock check.")
        old = lines[line_id]
        new = dict(old)
        what = []
        if qty is not None and qty != old["qty"]:
            item = str(old["item_code"])
            unit = str(old["unit"])
            problem = ref.check_material(old)
            if problem:
                raise StockCheckError(problem)
            attrs = old["attributes"] if unit == old["base_uom"] else None
            policy.quantity(qty, unit, f"Quantity of {old['item_name']}", attributes=attrs)
            base = ref.base_qty(item, unit, qty)
            policy.stock_quantity(base, old["base_uom"], f"Stock quantity of {old['item_name']}", old["attributes"])
            new.update(qty=qty, base_qty=base)
            what.append("qty_up" if qty > old["qty"] else "qty_down")
        if need_by is not None and need_by != old["need_by"]:
            policy.need_by(need_by, today)
            new["need_by"] = need_by
            what.append("earlier" if need_by < old["need_by"] else "later")
        if what:
            changes.append(
                demand_changes.Change(
                    kind="manual",
                    doc_no=old["source_doc_no"],
                    line_key=old["line_key"],
                    item_code=old["item_code"],
                    location_code=old["location_code"],
                    what=what,
                    label=mr_no,
                    pairs=[(old, new)],
                    before={"qty": str(old["qty"]), "need_by": old["need_by"].isoformat()},
                    after={"qty": str(new["qty"]), "need_by": new["need_by"].isoformat()},
                    requirement_id=old["id"],
                )
            )
    if not changes:
        return None
    import_id = demand_sources.opening(db, actor, f"{mr_no} corrected after stock check")
    applier = demand_changes.Applier(db, tenant, actor, import_id)
    for change in changes:
        applier.apply(change)
    return applier


def resend(
    db: Session,
    actor: Actor,
    check_id: int,
    note: str,
    *,
    tenant: str,
    edits: dict[int, tuple[Decimal | None, date | None]],
    today: date | None = None,
) -> dict[str, Any]:
    """Send a fresh check from the current plan or demand after a planner reviews a return."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    head, _ = _load(db, check_id)
    mr_no, no = str(head["mr_no"]), str(head["no"])
    permissions.need(db, int(actor.id), "mrp.release", **_planner_scope(db, mr_no))
    available = db.scalar(
        text("""
            select 1 from audit_event a where a.entity = 'stock_check' and a.entity_id = :no
            and a.action = 'stock_check.send_back'
            and not exists (select 1 from stock_check where mr_no = :mr and id > :id)
            """),
        {"no": no, "id": check_id, "mr": mr_no},
    )
    if not available:
        raise StockCheckError(f"{no} is no longer waiting for the planner.")
    changes = _correct_demand(db, tenant, actor, mr_no, edits, today or business_today())
    result = propose(
        db,
        actor,
        only_mr=mr_no,
        today=today,
        trigger="change",
        submit=head["submit_after"],
        commit=False,
        resume_check=no,
    )
    if not result.checks:
        raise StockCheckError("This material demand has no open lines to check.")
    replacement = str(result.checks[0]["no"])
    audit.record(
        db,
        actor,
        "stock_check.resend",
        "stock_check",
        no,
        after={"replacement": replacement, "mr_no": mr_no, "lines_changed": len(changes.changes) if changes else 0},
        reason=note.strip() or None,
    )
    db.commit()
    if changes:
        changes.finish()
    return {"check": replacement, "mr_no": mr_no, "status": "proposed"}


def _confirmed(
    db: Session,
    actor: Actor,
    head: dict[str, Any],
    lines: list[dict[str, Any]],
    as_of: date,
    *,
    tenant: str | None,
    submit: bool | None,
    automatic: bool,
    on_behalf: str | None,
) -> dict[str, Any]:
    """Confirm under the check's row lock and commit the result with its stock and buying changes."""
    check_id = int(head["id"])
    mr_no = str(head["mr_no"])
    rows = _open_rows(db, places=None, location=None, only_mr=mr_no, today=as_of)
    wanted_ids = {int(line["mr_line_id"]) for line in lines}
    rows = [r for r in rows if r["id"] in wanted_ids]
    reservation.lock(db, rows)
    rows = [r for r in _open_rows(db, places=None, location=None, only_mr=mr_no, today=as_of) if r["id"] in wanted_ids]
    planned = {p.row["id"]: p for p in _snapshot(db, actor, rows, as_of)}
    moved: list[str] = []
    caps: dict[int, Decimal] = {}
    for line in lines:
        line_id = int(line["mr_line_id"])
        p = planned.get(line_id)
        if p is None:
            moved.append(str(line["item_code"]))
            continue
        if line["counted_qty"] is not None:  # the storekeeper's correction caps what this line may take
            cap = max(Decimal(line["counted_qty"]) - Decimal(line["reserved_qty"]) - Decimal(line["safety"]), ZERO)
            from_stock = min(p.from_stock, cap)
            uncovered = p.uncovered + (p.from_stock - from_stock)
            caps[line_id] = from_stock
        else:
            from_stock, uncovered = p.from_stock, p.uncovered
        if (
            from_stock != Decimal(line["from_stock"])
            or uncovered != Decimal(line["uncovered"])
            or p.row["need_qty"] != line["need_qty"]
            or p.row["need_by"] != line["need_by"]
        ):
            moved.append(str(line["item_code"]))
    if moved:
        db.execute(text("update stock_check set status = 'superseded' where id = :i"), {"i": check_id})
        fresh = propose(
            db,
            actor,
            tenant=tenant,
            today=as_of,
            trigger="event",
            only_mr=mr_no,
            submit=head["submit_after"],
            commit=False,
        )
        replacement = str(fresh.checks[0]["no"]) if fresh.checks else None
        audit.record(db, actor, "stock_check.supersede", "stock_check", head["no"], after={"replacement": replacement})
        db.commit()
        flagged = False
        if replacement is None:  # nothing took over: whoever is still short must not be forgotten
            still_open = _still_open(db, [int(x["mr_line_id"]) for x in lines])
            short = [
                str(x["item_code"]) for x in lines if Decimal(x["uncovered"]) > 0 and x["mr_line_id"] in still_open
            ]
            if short and (slug := _tenant_of(db, tenant)):
                shortage_cases.dropped(db, slug, mr_no, short, need_by=_first_need(lines))
                flagged = True
        changed = ", ".join(sorted(set(moved)))
        raise Stale(
            f"Stock changed for {head['no']} ({changed}). " + _after_change(replacement, flagged),
            replacement,
        )
    places = sorted({(r["item_code"], r["location_code"]) for r in rows})
    explicit = submit if submit is not None else head["submit_after"]
    policy = settings.value(db, material.AUTO_SUBMIT_STOCK_CHECK_REQUESTS, "")
    auto_to_approval = explicit is not False and policy == "true"
    manual_requester = db.scalar(
        text("select requested_by from material_request where no = :no and source_kind = 'manual'"), {"no": mr_no}
    )
    # a check Autopilot confirmed sends what it made into approval: under Autopilot no shortfall waits as a draft
    # (requests/autoflow.py); the approval rules and Autopilot's own request checks still decide what happens there
    by_autopilot = automatic and actor.identity == AUTOPILOT_IDENTITY
    submit_setting = (
        explicit
        if explicit is not None
        else auto_to_approval
        or by_autopilot
        or ((manual_requester is not None or policy == "") and material.submit_setting(db))
    )
    cuts: list[reservation.Cut] = []
    result = material._reserve_and_buy(  # noqa: SLF001 - the one service that sets stock aside and buys
        db,
        actor,
        tenant=tenant,
        today=as_of,
        submit=False,
        places=places,
        only_mr=mr_no,
        line_ids=wanted_ids,
        caps=caps or None,
        pending_cuts=cuts,
        submitting_requester=manual_requester if submit_setting else None,
        # a check the system proposed does not buy again what a person rejected; a person who pressed the button may
        automatic=head["trigger"] != "manual",
    )
    taken: dict[str, Decimal] = {}
    for checked in result.requests:
        for allocated in checked.lines:
            if allocated.reserved_now:
                taken[allocated.item_code] = taken.get(allocated.item_code, ZERO) + allocated.reserved_now
    new_requests = {req.no for req in result.purchase_requests if req.no is not None}
    combined_requests = {no for checked in result.requests for no in checked.combined.values()}
    requests_made = sorted(new_requests | combined_requests)
    purchases = (
        [
            {"request_no": row.request_no, "item_code": row.item_code, "qty": str(row.qty), "uom": row.uom}
            for row in db.execute(
                text("""
            select b.request_no, m.item_code, b.qty, m.uom from material_request_buy b
            join material_request_line m on m.id = b.mr_line_id
            where m.mr_no = :mr and b.request_no = any(:requests) and b.qty > 0
            order by m.line_no
            """),
                {"mr": mr_no, "requests": sorted(new_requests)},
            )
        ]
        if new_requests
        else []
    )
    purchases.extend(
        {
            "request_no": checked.combined[line.item_code],
            "item_code": line.item_code,
            "qty": str(checked.joined[line.id]),
            "uom": line.uom,
        }
        for checked in result.requests
        for line in checked.lines
        if line.id in checked.joined and line.item_code in checked.combined
    )
    pegged = _pegs(db, actor, mr_no, {line_id: p for line_id, p in planned.items()}, as_of)
    status = "corrected" if any(line["counted_qty"] is not None for line in lines) else "confirmed"
    db.execute(
        text("update stock_check set status = :st, confirmed_by = :by, confirmed_at = now() where id = :i"),
        {"st": status, "by": actor.identity, "i": check_id},
    )
    task_lifecycle.reconcile(db, actor, subject_type="stock_check", ref=str(head["no"]))
    audit.record(
        db,
        actor,
        "stock_check.confirm",
        "material_request",
        mr_no,
        after={
            "check": head["no"],
            "set_aside": {k: str(v) for k, v in taken.items() if v},
            "incoming_pegged": {k: str(v) for k, v in pegged.items() if v},
            "requests": requests_made,
            "created_requests": sorted(new_requests),
            "purchases": purchases,
            "automatic": automatic,
            "auto_submit_stock_check_requests": auto_to_approval,
            "submitted_by_autopilot": by_autopilot and bool(submit_setting),
            **({"on_behalf_of": on_behalf} if on_behalf else {}),
        },
    )
    db.commit()
    reservation.settle(db, tenant, cuts)
    if tenant:
        material._after_check(db, tenant, result, places, as_of)  # noqa: SLF001 - confirmed stock changes supply cover
    submission_errors: dict[str, str] = {}
    submitted_requests: dict[str, str] = {}
    if tenant and submit_setting:
        now = datetime.combine(as_of, business_now().astimezone(IST).timetz())
        # A pre-existing draft may include a restock or another check's need.
        for no in sorted(new_requests) if auto_to_approval or by_autopilot or manual_requester else requests_made:
            try:
                if manual_requester:
                    submitted_requests[no] = workflow.submit(
                        db, tenant, no, audit.SYSTEM, today=as_of, now=now, require_human=auto_to_approval
                    ).status
                else:
                    submitted_requests[no] = drafts.submit_shortfall(
                        db, tenant, no, audit.SYSTEM, now=now, require_human=auto_to_approval
                    )
            except (ApprovalError, ApprovalRuleError) as exc:
                db.rollback()
                current = db.scalar(text("select status from request where no = :n"), {"n": no})
                if current in ("draft", "returned"):
                    submission_errors[no] = str(exc)
    if status == "corrected":
        ai_jobs.monitor_after(db, head["as_of"], discrepancy=True)
    handoffs = drafts.draft_handoffs(db, requests_made, as_of)
    if tenant:
        _notify_draft_owners(db, tenant, head["no"], mr_no, handoffs, submission_errors, manual_requester)
        if manual_requester and (login := notifications.login_of(db, tenant, manual_requester)) is not None:
            reader = Reader(db, login)
            for no in requests_made:
                if no in handoffs and handoffs[no]["owner_code"] == manual_requester:
                    continue  # The draft owner already got the linked handoff.
                status_words = {"submitted": "sent for approval", "approved": "approved"}
                outcome = status_words.get(submitted_requests.get(no, ""), "ready to review")
                href = (
                    f"#/requisitions/{no}"
                    if reader.can_read("request", no)
                    else f"#/requisitions/{mr_no}?kind=material"
                )
                notifications.notify(
                    db, tenant, login, "stock_check_request", f"Request {no} {outcome}",
                    f"Stock check {head['no']} confirmed the shortage on {mr_no}.",
                    link=href, email=False,
                )  # fmt: skip
            if not requests_made and any(taken.values()):
                notifications.notify(
                    db, tenant, login, "stock_check_request", f"Stock set aside for {mr_no}",
                    f"Stores confirmed stock check {head['no']}.",
                    link=f"#/requisitions/{mr_no}?kind=material", email=False,
                )  # fmt: skip
    return {
        "check": head["no"],
        "mr_no": mr_no,
        "status": status,
        "requests": requests_made,
        "created_requests": sorted(new_requests),
        "purchases": purchases,
        "submitted_requests": submitted_requests,
        "submission_errors": submission_errors,
        "draft_handoffs": _public_handoffs(handoffs),
        "set_aside": {k: str(v) for k, v in taken.items() if v},
        **({"on_behalf_of": on_behalf} if on_behalf else {}),
        "incoming_pegged": {k: str(v) for k, v in pegged.items() if v},
    }


def _public_handoffs(handoffs: dict[str, dict[str, str | None]]) -> dict[str, dict[str, str | None]]:
    return {
        no: {key: value for key, value in draft.items() if key not in {"owner_code", "estimate"}}
        for no, draft in handoffs.items()
    }


def _notify_draft_owners(
    db: Session,
    tenant: str,
    check_no: str,
    mr_no: str,
    handoffs: dict[str, dict[str, str | None]],
    errors: dict[str, str],
    requester: str | None,
) -> None:
    for no, draft in handoffs.items():
        user_id = notifications.login_of(db, tenant, draft["owner_code"])
        if user_id is None:
            continue
        department = f" You handle requests for {draft['department']}." if draft["department"] else ""
        approver = f" Approval goes to {draft['approver']}." if draft.get("approver") else ""
        action = "Review and submit it for approval." if no not in errors else f"Review the draft. {errors[no]}"
        notifications.notify(
            db, tenant, user_id, "stock_check_request" if draft["owner_code"] == requester else "request",
            f"Request {no} needs your review",
            f"Stock check {check_no} confirmed a shortage on {mr_no}. Purchase estimate {draft['estimate']}."
            f"{department} {action}{approver}",
            link=f"#/requisitions/{no}", email=False,
        )  # fmt: skip


def correct(
    db: Session,
    actor: Actor,
    check_id: int,
    mr_line_id: int,
    counted: Decimal,
    reason: str,
    *,
    tenant: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Correct a proposal line downwards, with a reason. The rest of the check is worked out again for that line only.
    The count service posts or proposes the adjustment using the same limit as a standalone count."""
    from p2p.receiving import stock  # noqa: PLC0415 - shared count service

    if not reason.strip():
        raise StockCheckError("a correction needs a reason")
    head, lines = _load(db, check_id)
    if head["status"] != "proposed":
        raise StockCheckError(f"{head['no']} is {head['status']}, not waiting for a person")
    as_of = today or business_today()
    on_behalf = _store_may_answer(db, actor, head, tenant, as_of)
    line = next((ln for ln in lines if int(ln["mr_line_id"]) == mr_line_id), None)
    if line is None:
        raise StockCheckError("that line is not on this check")
    usable = Decimal(line["usable"])
    current = Decimal(line["counted_qty"]) if line["counted_qty"] is not None else usable
    if counted < 0:
        raise StockCheckError("a counted quantity cannot be less than zero")
    if counted > usable:
        raise StockCheckError(
            f"a check can only lower what is usable ({format_qty(usable)}): more stock is a stock count, not this screen"
        )
    if counted > current:
        raise StockCheckError(f"this line is already counted at {format_qty(current)}: a correction only lowers it")
    item, location = str(line["item_code"]), str(line["location_code"])
    stock.lock_place(db, item, location)
    if stock.on_hand(db, item, location) not in (usable, current):
        raise StockCheckError("Stock changed since this check. Open a fresh check and count the shelf again.")
    try:
        count = stock.assess_count(
            db, actor, item, location, counted, reason, today=as_of,
            check_id=check_id, mr_no=str(head["mr_no"]), mr_line_id=mr_line_id,
        )  # fmt: skip
    except stock.StockError as exc:
        raise StockCheckError(str(exc)) from None
    proposal = count.proposal_id
    before = Decimal(line["from_stock"])
    ceiling = max(counted - Decimal(line["reserved_qty"]) - Decimal(line["safety"]), ZERO)
    after = min(before, ceiling)
    uncovered = Decimal(line["uncovered"]) + (before - after)
    db.execute(
        text(
            "update stock_check_line set counted_qty = :c, correction_reason = :r, from_stock = :f, "
            "uncovered = :g where id = :i"
        ),
        {"c": counted, "r": reason, "f": after, "g": uncovered, "i": line["id"]},
    )
    db.execute(
        text("update stock_check set correction_reason = :r, status = 'proposed' where id = :i"),
        {"r": reason, "i": check_id},
    )
    audit.record(
        db,
        actor,
        "stock_check.correct",
        "material_request",
        str(head["mr_no"]),
        before={"usable": str(usable), "from_stock": str(before)},
        after={
            "usable": str(counted),
            "from_stock": str(after),
            "uncovered": str(uncovered),
            **({"on_behalf_of": on_behalf} if on_behalf else {}),
        },
        reason=reason,
    )
    db.commit()
    site = _tenant_of(db, tenant)
    case_id = _open_discrepancy(db, site, actor, head, line, counted, usable, reason) if site and proposal else None
    return {
        "check": head["no"],
        "line": mr_line_id,
        "usable": str(counted),
        "from_stock": str(after),
        "uncovered": str(uncovered),
        "count_proposal": proposal,
        "movement": count.movement,
        "case": case_id,
        **({"on_behalf_of": on_behalf} if on_behalf else {}),
    }


def _open_discrepancy(
    db: Session, tenant: str, actor: Actor, head: dict[str, Any], line: dict[str, Any], counted: Decimal,
    books: Decimal, reason: str,
) -> int | None:  # fmt: skip
    """A case for the buyer: the shelf holds less than the books, so the shortage is bought on figures a person corrected."""
    from p2p.requests import demand_cases  # noqa: PLC0415 - the buyer lookup is shared with the demand cases

    item, place = str(line["item_code"]), str(line["location_code"])
    title = f"{item} at {place} is counted {format_qty(counted)} against {format_qty(books)} on the books"
    try:
        login = demand_cases.buyer_login(db, tenant, [None, None])
        if not login:
            return None
        task_id = tasks.create_task(
            db, tenant, kind=KIND_DISCREPANCY, title=title[:200], assignee=login, sla_hours=2 * 24,
            payload={"item_code": item, "location_code": place, "mr_no": str(head["mr_no"]),
                     "check": str(head["no"]), "next_step": "Approve the stock count, or send the storekeeper back to "
                     "count the shelf again", "reason": reason},
            case_key=f"{KIND_DISCREPANCY}:{item}:{place}", email_note="A stock check correction needs your decision",
        )  # fmt: skip
        audit.record(
            db, actor, "stock_check.discrepancy", "task", task_id,
            after={"item": item, "location": place, "counted": str(counted), "books": str(books)},
            reason=reason,
        )  # fmt: skip
        db.commit()
    except Exception:  # noqa: BLE001 - the correction already happened; the case is the second pair of eyes
        log.warning("could not open the discrepancy case for %s at %s", item, place, exc_info=True)
        db.rollback()
        return None
    return task_id


def proposed_shortfall(db: Session, item_code: str) -> tuple[str, Decimal] | None:
    """The check waiting for a storekeeper on this item, with the shortfall it itself shows, or None. What a notice to a
    requester should quote: a check is only a proposal until a storekeeper confirms it (D-4)."""
    row = db.execute(
        text(
            "select c.no, coalesce(sum(l.uncovered), 0) from stock_check c "
            "join stock_check_line l on l.check_id = c.id join material_request m on m.no = c.mr_no "
            "where c.status = 'proposed' and l.item_code = :i and m.status = 'open' "
            "group by c.no order by c.no desc limit 1"
        ),
        {"i": item_code},
    ).first()
    return None if row is None else (str(row[0]), Decimal(row[1]))


def count_proposals(db: Session, *, status: str = "proposed") -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select p.*, i.name as item_name, loc.name as location_name from stock_count_proposal p "
            "left join item i on i.code = p.item_code left join location loc on loc.code = p.location_code "
            "where p.status = :s order by p.proposed_at, p.id"
        ),
        {"s": status},
    ).mappings()
    return [
        {k: (format_qty(v) if isinstance(v, Decimal) else v.isoformat() if hasattr(v, "isoformat") else v)
         for k, v in r.items()}
        for r in rows
    ]  # fmt: skip


def decide_count(
    db: Session, actor: Actor, proposal_id: int, decision: str, note: str | None = None,
    *, today: date | None = None, tenant: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A second person decides a count proposal. Approval and the movement commit together."""
    from p2p.receiving import stock  # noqa: PLC0415 - shared count service

    place = db.execute(
        text("select item_code, location_code from stock_count_proposal where id = :i"), {"i": proposal_id}
    ).first()
    if place is None:
        raise StockCheckError(f"there is no stock count proposal {proposal_id}")
    stock.lock_place(db, place.item_code, place.location_code)
    row = (
        db.execute(text("select * from stock_count_proposal where id = :i for update"), {"i": proposal_id})
        .mappings()
        .first()
    )
    if row is None:
        raise StockCheckError(f"there is no stock count proposal {proposal_id}")
    if row["status"] != "proposed":
        raise StockCheckError(f"count proposal {proposal_id} is {row['status']}, not waiting for a person")
    if actor.identity == row["proposed_by"]:
        raise StockCheckError("the person who counted the shelf cannot approve it: a second person decides")
    if actor.kind != "user" or not actor.id.isdigit():
        raise StockCheckError("only a person can decide a stock count")
    item, location = str(row["item_code"]), str(row["location_code"])
    if tenant is not None:
        permissions.need(db, int(actor.id), "material.manage", location=location)
    if decision not in ("approve", "reject"):
        raise StockCheckError("say whether the count is approved or rejected")
    movement = None
    if decision == "approve":
        movement = stock.apply_count(
            db, actor, item, location, Decimal(row["counted_qty"]),
            str(row["reason"]), today=today, expected_books=Decimal(row["books_qty"]),
        )  # fmt: skip
    status = "approved" if decision == "approve" else "rejected"
    db.execute(
        text(
            "update stock_count_proposal set status = :s, decided_by = :by, decided_at = now(), decision_note = :n "
            "where id = :i"
        ),
        {"s": status, "by": actor.identity, "n": note, "i": proposal_id},
    )
    audit.record(
        db, actor, f"stock.count_{status}", "stock", f"{row['item_code']}@{row['location_code']}",
        before={"books": str(row["books_qty"])},
        after={"counted": str(row["counted_qty"]), "movement": movement, "proposal": proposal_id}, reason=note,
    )  # fmt: skip
    db.commit()
    if tenant and movement and row["check_id"] is None:
        reservation.stock_rose(db, tenant, [(item, location)], why=f"Approved stock count of {item} at {location}")
    return {"id": proposal_id, "status": status, "movement": movement}


def confirm_without_person(db: Session, check_id: int, *, today: date | None = None) -> str:
    """May this check be confirmed with nobody touching it? No: `stock_check.confirm` is one of the decisions a person
    always makes (G12, Phase 1), so the gate refuses whatever the automation table says. The other tests say why an
    exception-free check would still not be eligible if Phase 2 ever lets the gate through. Nothing calls this to
    confirm a check in Phase 1."""
    from p2p.agents import autonomy  # noqa: PLC0415 - the gate reads the automation settings

    as_of = today or business_today()
    head, lines = _load(db, check_id)
    if head["status"] != "proposed":
        return f"{head['no']} is {head['status']}, not waiting for a person"
    decision = autonomy.gate(db, "stock_check.confirm", value=None, confidence=None)
    if not decision.allowed:
        return decision.reason
    if any(line["counted_qty"] is not None for line in lines):
        return f"{head['no']} was corrected by a person: a discrepancy is always decided by people"
    if not all(
        line["stock_as_of"] is None or rules.fresh_enough(line["stock_as_of"], as_of, freshness_days(db))
        for line in lines
    ):
        return f"{head['no']} rests on stale stock: count it first"
    return "allowed"


def _stock_facts(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a stock check's lines say about the shelf, for the Autopilot decision."""
    zero = Decimal(0)
    return [
        {
            "item": line["item_code"],
            "location": line["location_code"],
            "need": Decimal(line["need_qty"]),
            "free": Decimal(line["free"] or zero),
            "quality_hold": Decimal(line["quarantine"] or zero) + Decimal(line["blocked"] or zero),
            "reserved": max(
                Decimal(line["usable"] or zero) - Decimal(line["safety"] or zero) - Decimal(line["free"] or zero), zero
            ),
            "safety": Decimal(line["safety"] or zero),
            "short": Decimal(line["uncovered"] or zero),
        }
        for line in lines
    ]


def confirm_by_autopilot(
    db: Session, tenant: str, check_nos: list[str], *, now: datetime | None = None
) -> dict[str, str]:
    """Confirm proposed checks without a person when the company's Autopilot runs this step (owner decision 3 Dec):
    only usable stock is used (nothing on quality hold is needed to cover it); the store check itself never takes a
    production reservation or safety stock. Anything else stays with Operations, with the reason, as a task. Every
    decision is in `autopilot_log` (reason_text). Returns each check's outcome in words."""
    from p2p.agents import autopilot, autopilot_policy  # noqa: PLC0415 - Autopilot builds on the request services

    now = now or business_now()
    policy = autopilot_policy.policy_in_force(db, autopilot_policy.business_date(now))
    if (
        not policy.enabled
        or policy.trial_mode
        or policy.request_mode != "local"
        or "stock_check.confirm" in policy.person_actions
    ):
        return {}
    outcome: dict[str, str] = {}
    for no in check_nos:
        found = db.execute(text("select id, status from stock_check where no = :n"), {"n": no}).first()
        if found is None or found[1] != "proposed":
            continue
        head, lines = _load(db, int(found[0]))
        if not lines:
            db.rollback()
            continue
        facts = {
            "requires_erp": False,
            "rules": [{"ref": "stock_check", "version": head["rule_version"] or "1", "resolved": True}],
            "stock": _stock_facts(lines),
        }
        decision = autopilot.may_do(
            db, tenant, "stock_check.confirm", f"material_request:{head['mr_no']}",
            subject={"type": "stock_check", "ref": no, "version": 1, "location": lines[0]["location_code"]},
            facts=facts, now=now, attempt_key=f"check:{no}",
        )  # fmt: skip
        db.commit()
        if not decision.allowed:
            outcome[no] = decision.reason
            continue
        try:
            confirm(db, autopilot.ACTOR, int(found[0]), tenant=tenant, automatic=True)
            outcome[no] = decision.reason
        except StockCheckError as exc:  # moved or stale: it stays with the store
            db.rollback()
            outcome[no] = str(exc)
    return outcome


def pending(db: Session, *, mr_no: str | None = None, mine: str | None = None) -> list[dict[str, Any]]:
    """The proposals waiting for a storekeeper, with every figure the screen shows."""
    return _shown_checks(db, mr_no=mr_no)


def detail(db: Session, no: str) -> dict[str, Any] | None:
    checks = _shown_checks(db, no=no)
    if not checks:
        return None
    check = checks[0]
    if check["status"] in ("confirmed", "corrected"):
        stored = db.scalar(
            text("""
                select after from audit_event
                where entity = 'material_request' and entity_id = :mr_no
                and action = 'stock_check.confirm' and after->>'check' = :no
                order by id desc limit 1
                """),
            {"mr_no": check["mr_no"], "no": no},
        )
        if stored is not None:
            handoffs = drafts.draft_handoffs(db, stored.get("requests", []), business_today())
            check["result"] = {
                **stored,
                "status": check["status"],
                "mr_no": check["mr_no"],
                "draft_handoffs": _public_handoffs(handoffs),
            }
    return check


def _shown_checks(
    db: Session,
    *,
    mr_no: str | None = None,
    no: str | None = None,
) -> list[dict[str, Any]]:
    head_sql = (
        "select c.no, c.mr_no, c.as_of, c.trigger, c.created_at, c.rule_version, m.order_no, m.source_kind, "
        "d.name as department, loc.name as location_name, loc.city as location_city, "
        "i.name as product_name, i.base_uom as product_uom, "
        "p.qty::text as product_qty, coalesce(dec.after->>'status', c.status) as status, "
        "dec.reason, dec.at as decided_at, dec.after->>'planner' as planner, sent.after->>'replacement' as replacement "
        "from stock_check c join material_request m on m.no = c.mr_no "
        "left join department d on d.code = m.department_code left join location loc on loc.code = m.location_code "
        "left join item i on i.code = m.product_code left join production_order p on p.id = m.production_order_id "
        "left join audit_event dec on c.status = 'superseded' and dec.entity = 'stock_check' "
        "and dec.entity_id = c.no and dec.action in ('stock_check.send_back', 'stock_check.reject') "
        "left join audit_event sent on c.status = 'superseded' and sent.entity = 'stock_check' "
        "and sent.entity_id = c.no and sent.action in ('stock_check.resend', 'stock_check.supersede') "
    )
    params: dict[str, Any] = {}
    if no is None:
        head_sql += " where c.status = 'proposed'"
    else:
        head_sql += " where c.no = :no"
        params["no"] = no
    if mr_no:
        head_sql += " and c.mr_no = :m"
        params["m"] = mr_no
    head_sql += " order by c.as_of, m.created_at, c.no"
    rows = db.execute(text(head_sql), params).mappings()
    out = []
    for head in rows:
        lines = [
            dict(r)
            for r in db.execute(
                text(
                    f"select l.*, i.name as item_name, q.basis, {material.MINIMUM_LOT_SQL} as minimum_lot "  # noqa: S608 - fixed clause
                    "from stock_check_line l "
                    "join item i on i.code = l.item_code join material_request_line ml on ml.id = l.mr_line_id "
                    "join material_requirement q on q.id = ml.requirement_id where l.check_id = "
                    "(select id from stock_check where no = :n) order by l.need_by, l.id"
                ),
                {"n": head["no"]},
            ).mappings()
        ]
        for line in lines:
            line["minimum_lot"] = material.minimum_lot(line["minimum_lot"])
            for key in (
                "need_qty",
                "issued_qty",
                "reserved_qty",
                "usable",
                "quarantine",
                "blocked",
                "safety",
                "free",
                "timely",
                "late",
                "from_stock",
                "from_incoming",
                "uncovered",
                "counted_qty",
            ):
                if line.get(key) is not None:
                    line[key] = str(line[key])
        out.append(
            {
                **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in head.items()},
                "lines": lines,
                "short_lines": sum(1 for ln in lines if Decimal(ln["uncovered"]) > 0),
            }
        )
    return out
