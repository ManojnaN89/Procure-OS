"""The Manager's monthly segregation review (owner, 12 Dec): the compensating control of a small team.

One list per month (India time): every use of an allowed pair of duties (`sod.exception` audit rows: a requester who
received their own goods, a signer who held a duty on an item another signer paid independently), every payment run one
person signed alone, every payment to a supplier created or with a bank change within `sod_review_new_supplier_days`
days before the run, and the bank lines still unmatched. Reading it changes nothing. "Reviewed" is one row and one audit
row, the evidence an auditor asks for. On the first working day of a month the people who review are told.
"""

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.words import count
from p2p.platform import audit, notifications, permissions, reference, routing, settings, worker
from p2p.platform.sod import user
from p2p.platform.sod_rules import EXCEPTION

PERMISSION = "sod.review"
MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
DAYS_SETTING = "sod_review_new_supplier_days"
JOB = "sod_review_notice"
AT = time(8)


class ReviewError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def bounds(month: str) -> tuple[date, date]:
    """The first day of the month and the first day of the next."""
    found = MONTH.match(month or "")
    if not found:
        raise ReviewError("the month is written YYYY-MM, e.g. 2026-12")
    first = date(int(found[1]), int(found[2]), 1)
    nxt = date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return first, nxt


def _who(db: Session, actor_type: str, actor_id: str) -> str:
    if actor_type == "user" and actor_id.isdigit():
        return name_of(db, org_code_of(db, int(actor_id)) or actor_id)
    return f"{actor_type}:{actor_id}"


def _exceptions(db: Session, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "at": r["at"].isoformat(),
            "who": _who(db, r["actor_type"], r["actor_id"]),
            "entity": r["entity"],
            "record": r["entity_id"],
            "reason": r["reason"],
            "rule": r["rule_version"],
            "pair": (r["after"] or {}).get("pair"),
            "items": (r["after"] or {}).get("items"),
        }  # fmt: skip
        for r in db.execute(
            text(
                "select at, actor_type, actor_id, entity, entity_id, reason, rule_version, after from audit_event "
                "where action = :a and (at at time zone 'Asia/Kolkata') >= :start "
                "and (at at time zone 'Asia/Kolkata') < :end order by id"
            ),
            {**params, "a": EXCEPTION},
        ).mappings()
    ]


def _signed_alone(db: Session, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "run": r["no"],
            "run_date": r["run_date"].isoformat(),
            "total": str(r["total"]),
            "signer": name_of(db, r["signer"]),
            "status": r["status"],
        }  # fmt: skip
        for r in db.execute(
            text(
                "select r.no, r.run_date, r.total, r.status, min(a.approved_by) as signer from payment_run r "
                "join payment_run_approval a on a.run_no = r.no where r.approved_at is not null "
                "and r.status <> 'cancelled' and (r.approved_at at time zone 'Asia/Kolkata') >= :start "
                "and (r.approved_at at time zone 'Asia/Kolkata') < :end "
                "group by r.no, r.run_date, r.total, r.status having count(distinct a.approved_by) = 1 order by r.no"
            ),
            params,
        ).mappings()
    ]


def _new_suppliers_paid(db: Session, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Payments of the month's approved runs to a supplier created, or whose bank account was verified, within N days
    before the run (a new account is the usual way money goes to the wrong place)."""
    rows = db.execute(
        text(
            "with created as (select entity_id as supplier, min(at) as at from audit_event where entity = 'supplier' "
            "and action in ('supplier.create', 'supplier.prospect_add') group by entity_id), "
            "banked as (select supplier_code as supplier, max(verified_at) as at from supplier_bank_account "
            "where verified_at is not null group by supplier_code) "
            "select p.no, p.run_no, r.run_date, p.supplier_code, coalesce(s.trade_name, s.legal_name) as name, p.amount, "
            "(c.at at time zone 'Asia/Kolkata')::date as created_on, (b.at at time zone 'Asia/Kolkata')::date as bank_on "
            "from payment p join payment_run r on r.no = p.run_no join supplier s on s.code = p.supplier_code "
            "left join created c on c.supplier = p.supplier_code left join banked b on b.supplier = p.supplier_code "
            "where r.approved_at is not null and r.status <> 'cancelled' "
            "and (r.approved_at at time zone 'Asia/Kolkata') >= :start "
            "and (r.approved_at at time zone 'Asia/Kolkata') < :end "
            "and p.status not in ('cancelled', 'failed') and p.amount > 0 "
            "and ((c.at is not null and r.run_date - (c.at at time zone 'Asia/Kolkata')::date <= :days) "
            "or (b.at is not null and r.run_date - (b.at at time zone 'Asia/Kolkata')::date <= :days)) "
            "order by p.no"
        ),
        params,
    ).mappings()
    out = []
    for r in rows:
        why = []
        if r["created_on"] and (r["run_date"] - r["created_on"]).days <= params["days"]:
            why.append(f"created on {r['created_on']:%d %b %Y}")
        if r["bank_on"] and (r["run_date"] - r["bank_on"]).days <= params["days"]:
            why.append(f"bank account verified on {r['bank_on']:%d %b %Y}")
        out.append(
            {
                "payment": r["no"],
                "run": r["run_no"],
                "supplier": r["supplier_code"],
                "name": r["name"],
                "amount": str(r["amount"]),
                "why": "; ".join(why),
            }  # fmt: skip
        )
    return out


def _unmatched_bank_lines(db: Session, first: date, nxt: date) -> list[dict[str, Any]]:
    return [
        {
            "line": r["id"],
            "value_date": r["value_date"].isoformat() if r["value_date"] else None,
            "utr": r["utr"],
            "narration": r["narration"],
            "amount": str(r["amount"]),
            "direction": r["direction"],
        }  # fmt: skip
        for r in db.execute(
            text(
                "select id, value_date, utr, narration, amount, direction from bank_statement_line "
                "where status = 'open' and value_date >= :start and value_date < :end order by value_date, id"
            ),
            {"start": first, "end": nxt},
        ).mappings()
    ]


def _reviewed(db: Session, month: str) -> dict[str, Any] | None:
    row = db.execute(
        text("select reviewed_by, reviewed_at, note from sod_review where month = :m"), {"m": month}
    ).mappings().first()  # fmt: skip
    if row is None:
        return None
    return {"by": row["reviewed_by"], "by_name": name_of(db, row["reviewed_by"]), "at": row["reviewed_at"].isoformat(),
            "note": row["note"]}  # fmt: skip


def review(db: Session, month: str) -> dict[str, Any]:
    """The month's list (read only)."""
    first, nxt = bounds(month)
    days = int(settings.value(db, DAYS_SETTING, "30"))
    params: dict[str, Any] = {"start": first, "end": nxt, "days": days}
    out: dict[str, Any] = {
        "month": month,
        "from": first.isoformat(),
        "to": (nxt - timedelta(days=1)).isoformat(),
        "new_supplier_days": days,
        "exceptions": _exceptions(db, params),
        "runs_signed_alone": _signed_alone(db, params),
        "new_suppliers_paid": _new_suppliers_paid(db, params),
        "unmatched_bank_lines": _unmatched_bank_lines(db, first, nxt),
        "reviewed": _reviewed(db, month),
    }
    out["counts"] = {key: len(out[key]) for key in ("exceptions", "runs_signed_alone", "new_suppliers_paid",
                                                     "unmatched_bank_lines")}  # fmt: skip
    out["can_mark"] = out["reviewed"] is None and nxt <= business_today()
    return out


def mark_reviewed(db: Session, month: str, user_id: int, note: str | None = None) -> dict[str, Any]:
    """The reviewer marks a finished month reviewed: one row and one audit row with what the list held."""
    first, nxt = bounds(month)
    if nxt > business_today():
        raise ReviewError(f"{first:%b %Y} can be marked reviewed once the month is over")
    listed = review(db, month)
    if listed["reviewed"] is not None:
        raise ReviewError(f"{first:%b %Y} was already marked reviewed", 409)
    who = org_code_of(db, user_id) or user(user_id).identity
    clean = (note or "").strip()[:1000] or None
    made = db.execute(
        text(
            "insert into sod_review (month, reviewed_by, note, counts) values (:m, :b, :n, cast(:c as jsonb)) "
            "on conflict do nothing returning month"
        ),
        {"m": month, "b": who, "n": clean, "c": json.dumps(listed["counts"])},
    ).first()
    if made is None:  # marked by someone else a moment ago
        raise ReviewError(f"{first:%b %Y} was already marked reviewed", 409)
    audit.record(db, user(user_id), "sod_review.reviewed", "sod_review", month, after=listed["counts"], reason=clean)
    db.commit()
    return review(db, month)


# ---- the notice on the first working day ------------------------------------------------------------------------


def _previous(today: date) -> str:
    last = today.replace(day=1) - timedelta(days=1)
    return f"{last:%Y-%m}"


def first_working_day(db: Session, today: date) -> bool:
    calendar = reference.company_calendar(db)
    first = today.replace(day=1)
    return today == (first if calendar.is_working_day(first) else calendar.next_working_day(first))


def notify_due(db: Session, tenant: str, today: date) -> list[int]:
    """On the first working day of a month, tell everyone who reviews that last month's list is ready (once)."""
    if not first_working_day(db, today):
        return []
    month = _previous(today)
    if db.execute(
        text("select 1 from audit_event where action = 'sod_review.notified' and entity_id = :m limit 1"), {"m": month}
    ).first():
        return []
    from p2p.agents.capabilities import active_people  # noqa: PLC0415 - active logins in the control database

    listed = review(db, month)
    words = ", ".join(
        f"{count(n, label)}"
        for n, label in (
            (listed["counts"]["exceptions"], "exception"),
            (listed["counts"]["runs_signed_alone"], "run signed alone"),
            (listed["counts"]["new_suppliers_paid"], "payment to a new or changed supplier"),
            (listed["counts"]["unmatched_bank_lines"], "unmatched bank line"),
        )
    )
    told = [uid for uid in active_people(tenant) if permissions.can_anywhere(db, uid, PERMISSION)]
    for uid in told:
        notifications.notify(
            db, tenant, uid, "sod_review", f"Segregation review for {bounds(month)[0]:%b %Y}", words,
            link=f"#/sod-review/{month}", commit=False,
        )  # fmt: skip
    audit.record(db, audit.SYSTEM, "sod_review.notified", "sod_review", month, after={"told": told, **listed["counts"]})
    db.commit()
    return told


def schedule(tenant: str, now: datetime | None = None) -> int | None:
    local = (now or datetime.now(UTC)).astimezone(IST)
    first = datetime.combine(local.date() + timedelta(days=1), AT, tzinfo=IST)
    return worker.enqueue_unique(tenant, JOB, {}, first.astimezone(UTC))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    local = ctx.now.astimezone(IST)
    worker.enqueue_unique(
        ctx.tenant, JOB, {}, datetime.combine(local.date() + timedelta(days=1), AT, tzinfo=IST).astimezone(UTC),
        exclude_id=ctx.id,
    )  # fmt: skip
    with Session(routing.engine_for(ctx.tenant)) as db:
        notify_due(db, ctx.tenant, business_today())
