"""The store check as a proposal the storekeeper answers (D-4, brief 5.4).

A check reads the stock once and writes down what it saw: usable, quarantine, blocked, safety, free, the supply that comes
in time and the supply that comes late, what it would set aside and what would still be short. Nothing is reserved and no
purchase request is raised until a person confirms it. Confirming revalidates under the same per item-location locks: if
anything moved since the proposal (another request took stock, a receipt, a cancellation), the check is superseded and a
fresh one is proposed instead, so two confirmations can never set the same stock aside twice.

A correction may only lower the usable quantity, with a reason (the owner's decision O-6); a higher figure is a stock
count, never this screen.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import deputies
from p2p.formulas import material as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.platform import audit, notifications
from p2p.platform.sod import Actor
from p2p.requests import material, reservation, supply_dates

ZERO = Decimal(0)
RULE_VERSION = "stock check v1"


class StockCheckError(Exception):
    """The check cannot be proposed, confirmed or corrected as asked."""


class Stale(StockCheckError):
    """The stock changed since the proposal: it is superseded and a fresh one is ready."""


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


def _quality(db: Session, items: list[str]) -> dict[tuple[str, str, str], Decimal]:
    """Stock on hand per item, location and quality, from the movements (issues leave, a return comes back)."""
    if not items:
        return {}
    rows = db.execute(
        text(
            "select item_code, location_code, quality, sum(case when type in ('receipt', 'return', 'transfer_in') "
            "then qty when type in ('issue', 'transfer_out') then -qty else qty end) "
            "from stock_movement where item_code = any(:i) group by 1, 2, 3"
        ),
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


class _Undo(Exception):
    """Raised inside the savepoint that works the check out, to leave the database as it was."""


def _snapshot(db: Session, actor: Actor, rows: list[dict[str, Any]], as_of: date) -> list[Planned]:
    """What the check would do to these lines, worked out by the one allocation the reservation service uses and then
    undone (a savepoint): no stock is set aside and no request is cut by reading a check."""
    if not rows:
        return []
    gross = [r for r in rows if r.get("basis") != "net"]
    dated = supply_dates.cover_by_date(db, gross, as_of) if gross else {}
    quality = _quality(db, [r["item_code"] for r in rows])
    usable = _usable(db, [r["item_code"] for r in rows])
    safety = reservation.safety_stock(db, sorted({(r["item_code"], r["location_code"]) for r in rows}))
    copies = [dict(r) for r in rows]
    taken: dict[int, Decimal] = {}
    free: dict[tuple[str, str], Decimal] = {}
    try:
        with db.begin_nested():
            free = reservation.lock(db, copies)
            taken, _ = reservation.reserve(db, actor, copies, free, today=as_of)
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
        uncovered = rules.still_short(
            after["need_qty"], after["issued_qty"], after["reserved_qty"], after["requested_qty"]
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
            )
        )
    return planned


def _open_rows(
    db: Session, *, places: list[reservation.Place] | None, location: str | None, only_mr: str | None
) -> list[dict[str, Any]]:
    wanted = set(places) if places is not None else None
    rows = reservation.open_lines(db, location=location, items=sorted({i for i, _ in wanted}) if wanted else None)
    return [
        r
        for r in rows
        if (wanted is None or (r["item_code"], r["location_code"]) in wanted)
        and (only_mr is None or r["mr_no"] == only_mr)
    ]


def _store(db: Session, mr_no: str, planned: list[Planned], *, as_of: date, trigger: str, submit: bool | None) -> str:
    """Write one proposal for a material request, superseding the one it replaces. Returns its number."""
    db.execute(
        text("update stock_check set status = 'superseded' where mr_no = :m and status = 'proposed'"), {"m": mr_no}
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
    for p in planned:
        db.execute(
            text(
                "insert into stock_check_line (check_id, mr_line_id, item_code, location_code, uom, need_by, need_qty, "
                "issued_qty, reserved_qty, usable, quarantine, blocked, safety, free, timely, late, from_stock, "
                "uncovered) values (:c, :l, :i, :loc, :u, :n, :need, :iss, :res, :use, :q, :b, :s, :f, :t, :late, "
                ":from_stock, :uncovered)"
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
                "uncovered": p.uncovered,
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
) -> material.CheckResult:
    """Propose a check for every open material request line (or only those places, or one material request). Nothing is
    reserved and nothing is bought. Commits. Returns the proposals in the shape the screens already read."""
    as_of = today or business_today()
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    rows = _open_rows(db, places=places, location=location, only_mr=only_mr)
    result = material.CheckResult(as_of)
    if not rows:
        db.commit()
        return result
    planned = _snapshot(db, actor, rows, as_of)
    by_mr: dict[str, list[Planned]] = {}
    for p in planned:
        by_mr.setdefault(p.row["mr_no"], []).append(p)
    for mr_no, lines in by_mr.items():
        no = _store(db, mr_no, lines, as_of=as_of, trigger=trigger, submit=submit)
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
    db.commit()
    return result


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


def confirm(
    db: Session,
    actor: Actor,
    check_id: int,
    *,
    tenant: str | None = None,
    today: date | None = None,
    submit: bool | None = None,
) -> dict[str, Any]:
    """Confirm a proposal: revalidate it, set the stock aside, raise the draft purchase request for what is still short
    and tell its owner. A proposal whose figures moved is superseded and replaced; it is not confirmed."""
    as_of = today or business_today()
    head, lines = _load(db, check_id)
    if head["status"] != "proposed":
        raise StockCheckError(f"{head['no']} is {head['status']}, not waiting for a person")
    on_behalf = _store_may_answer(db, actor, head, tenant, as_of)
    mr_no = str(head["mr_no"])
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    rows = _open_rows(db, places=None, location=None, only_mr=mr_no)
    wanted_ids = {int(line["mr_line_id"]) for line in lines}
    rows = [r for r in rows if r["id"] in wanted_ids]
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
        if from_stock != Decimal(line["from_stock"]) or uncovered != Decimal(line["uncovered"]):
            moved.append(str(line["item_code"]))
    if moved:
        db.execute(text("update stock_check set status = 'superseded' where id = :i"), {"i": check_id})
        db.commit()
        fresh = propose(db, actor, tenant=tenant, today=as_of, trigger="event", only_mr=mr_no)
        raise Stale(
            f"the stock changed since {head['no']} was proposed ({', '.join(sorted(set(moved)))}): "
            f"{fresh.checks[0]['no'] if fresh.checks else 'a fresh check'} is ready to look at"
        )
    places = sorted({(r["item_code"], r["location_code"]) for r in rows})
    submit_setting = (
        submit
        if submit is not None
        else (bool(head["submit_after"]) if head["submit_after"] is not None else material.submit_setting(db))
    )
    result = material._reserve_and_buy(  # noqa: SLF001 - the one service that sets stock aside and buys
        db,
        actor,
        tenant=tenant,
        today=as_of,
        submit=submit_setting,
        places=places,
        only_mr=mr_no,
        caps=caps or None,
        # a check the system proposed does not buy again what a person rejected; a person who pressed the button may
        automatic=head["trigger"] != "manual",
    )
    taken = {ln.item_code: ln.reserved_now for ln in (result.requests[0].lines if result.requests else [])}
    requests_made = [checked.request.no for checked in result.requests if checked.request is not None]
    status = "corrected" if any(line["counted_qty"] is not None for line in lines) else "confirmed"
    db.execute(
        text("update stock_check set status = :st, confirmed_by = :by, confirmed_at = now() where id = :i"),
        {"st": status, "by": actor.identity, "i": check_id},
    )
    audit.record(
        db,
        actor,
        "stock_check.confirm",
        "material_request",
        mr_no,
        after={
            "check": head["no"],
            "set_aside": {k: str(v) for k, v in taken.items() if v},
            "requests": requests_made,
            **({"on_behalf_of": on_behalf} if on_behalf else {}),
        },
    )
    db.commit()
    if tenant and requests_made:
        for no in requests_made:
            owner = db.execute(text("select owner_code, total_value from request where no = :n"), {"n": no}).first()
            if owner and owner[0]:
                user_id = notifications.login_of(db, tenant, str(owner[0]))
                if user_id:
                    notifications.notify(
                        db,
                        tenant,
                        user_id,
                        "request",
                        f"{no} is ready to submit",
                        f"The store confirmed {mr_no}. {no} buys what the stock does not cover: {owner[1]}.",
                        link=f"#/requisitions/{no}",
                        email=False,
                    )
    return {
        "check": head["no"],
        "status": status,
        "requests": requests_made,
        "set_aside": {k: str(v) for k, v in taken.items() if v},
        **({"on_behalf_of": on_behalf} if on_behalf else {}),
    }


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
    """Correct a proposal line downwards, with a reason. The rest of the check is worked out again for that line only."""
    if not reason.strip():
        raise StockCheckError("a correction needs a reason")
    head, lines = _load(db, check_id)
    if head["status"] != "proposed":
        raise StockCheckError(f"{head['no']} is {head['status']}, not waiting for a person")
    on_behalf = _store_may_answer(db, actor, head, tenant, today or business_today())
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
    return {
        "check": head["no"],
        "line": mr_line_id,
        "usable": str(counted),
        "from_stock": str(after),
        "uncovered": str(uncovered),
        **({"on_behalf_of": on_behalf} if on_behalf else {}),
    }


def pending(db: Session, *, mr_no: str | None = None, mine: str | None = None) -> list[dict[str, Any]]:
    """The proposals waiting for a storekeeper, with every figure the screen shows."""
    head_sql = (
        "select c.no, c.mr_no, c.as_of, c.trigger, c.created_at, c.rule_version, m.order_no, m.source_kind, "
        "d.name as department, loc.name as location_name "
        "from stock_check c join material_request m on m.no = c.mr_no "
        "left join department d on d.code = m.department_code left join location loc on loc.code = m.location_code "
        "where c.status = 'proposed'"
    )
    params: dict[str, Any] = {}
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
                    "select l.*, i.name as item_name from stock_check_line l "
                    "join item i on i.code = l.item_code where l.check_id = "
                    "(select id from stock_check where no = :n) order by l.need_by, l.id"
                ),
                {"n": head["no"]},
            ).mappings()
        ]
        for line in lines:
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


def proposed_shortfall(db: Session, item_code: str) -> tuple[str, Decimal] | None:
    """The check waiting for a storekeeper on this item, with the shortfall it itself shows, or None. What a notice to
    a requester should quote: a check is only a proposal until a storekeeper confirms it (D-4)."""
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
