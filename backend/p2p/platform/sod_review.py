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
from p2p.platform import audit, notifications, permissions, reference, routing, settings, small_rules, worker
from p2p.platform.sod import user
from p2p.platform.sod_rules import EXCEPTION

PERMISSION = "sod.review"
MANAGER_PERMISSION = "sod.review_manager"  # the Manager's own exceptions, reviewed by the Admin (owner, 12 Dec)
SCOPES = {"reviewers": PERMISSION, "manager": MANAGER_PERMISSION}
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


WHAT = {
    "requester+receiver": "Received its own request",
    "request_approver+payer": "Approved a request, then signed its payment",
}
# the other pairs in words: what the person did first, then what they did second
FIRST = {
    "requester": "Raised the request", "request_approver": "Approved the request", "po_maker": "Made the order",
    "po_approver": "Approved the order", "receiver": "Received the goods", "service_confirmer": "Confirmed the service",
    "invoice_approver": "Approved the invoice", "advance_requester": "Asked for the advance",
    "bank_changer": "Changed the bank account",
}  # fmt: skip
SECOND = {"payer": "signed its payment", "receiver": "received it"}


def what_of(pair: str) -> str:
    """A segregation pair (`po_approver+payer`) in words for the review list."""
    if pair in WHAT:
        return WHAT[pair]
    first, _, second = pair.partition("+")
    if first in FIRST and second in SECOND:
        return f"{FIRST[first]}, then {SECOND[second]}"
    return pair.replace("_", " ").replace("+", " and ").capitalize()


def _reviewer_ids(db: Session) -> set[str]:
    """The logins that review the monthly list: what they allowed themselves is the Admin's to review."""
    return {
        str(r[0])
        for r in db.execute(
            text(
                "select distinct ur.user_id from user_role ur join role_permission rp on rp.role = ur.role "
                "where rp.action = :a"
            ),
            {"a": PERMISSION},
        )
    }


def _own(row_actor: str, reviewers: set[str], scope: str) -> bool:
    """Whether a row belongs on this list: the main one leaves out what a reviewer did, the Manager's own list has
    only that."""
    return (row_actor in reviewers) == (scope == "manager")


def _exceptions(db: Session, params: dict[str, Any], reviewers: set[str], scope: str) -> list[dict[str, Any]]:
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
            "what": what_of(str((r["after"] or {}).get("pair"))),
        }  # fmt: skip
        for r in db.execute(
            text(
                "select at, actor_type, actor_id, entity, entity_id, reason, rule_version, after from audit_event "
                "where action = :a and (at at time zone 'Asia/Kolkata') >= :start "
                "and (at at time zone 'Asia/Kolkata') < :end order by id"
            ),
            {**params, "a": EXCEPTION},
        ).mappings()
        if _own(str(r["actor_id"]), reviewers, scope)
    ]


def _small_decisions(db: Session, params: dict[str, Any], reviewers: set[str], scope: str) -> list[dict[str, Any]]:
    """Every use of a small-decision limit in the month, and (on the Manager's own list) the always-the-Manager's
    decisions the Manager took."""
    out = []
    for r in db.execute(
        text(
            "select at, action, actor_type, actor_id, entity_id, reason, rule_version, after from audit_event "
            "where action = any(:a) and (at at time zone 'Asia/Kolkata') >= :start "
            "and (at at time zone 'Asia/Kolkata') < :end order by id"
        ),
        {**params, "a": [small_rules.USED, small_rules.MANAGER_USED]},
    ).mappings():
        after = r["after"] or {}
        manager_row = r["action"] == small_rules.MANAGER_USED
        if manager_row and scope != "manager":
            continue
        if not manager_row and not _own(str(r["actor_id"]), reviewers, scope):
            continue
        auto = bool(after.get("automatic"))
        out.append(
            {
                "at": r["at"].isoformat(),
                "who": "Autopilot" if auto else _who(db, r["actor_type"], r["actor_id"]),
                "automatic": auto,
                "record": r["entity_id"],
                "decision": after.get("what")
                if manager_row
                else small_rules.LABELS.get(str(after.get("kind")), "Small decision"),
                "kind": "manager_decision" if manager_row else after.get("kind"),
                "amount": after.get("amount"),
                "extra": after.get("extra"),
                "reason": r["reason"],
                "rule": r["rule_version"],
                "words": after.get("words"),
            }
        )
    return out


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


def _reviewed(db: Session, month: str, scope: str) -> dict[str, Any] | None:
    row = db.execute(
        text("select reviewed_by, reviewed_at, note from sod_review where month = :m and scope = :s"),
        {"m": month, "s": scope},
    ).mappings().first()  # fmt: skip
    if row is None:
        return None
    return {"by": row["reviewed_by"], "by_name": name_of(db, row["reviewed_by"]), "at": row["reviewed_at"].isoformat(),
            "note": row["note"]}  # fmt: skip


SECTIONS = ("exceptions", "small_decisions", "runs_signed_alone", "new_suppliers_paid", "unmatched_bank_lines")


def review(db: Session, month: str, scope: str = "reviewers") -> dict[str, Any]:
    """The month's list (read only). The `manager` scope is the Manager's own exceptions, for the Admin."""
    first, nxt = bounds(month)
    days = int(settings.value(db, DAYS_SETTING, "30"))
    params: dict[str, Any] = {"start": first, "end": nxt, "days": days}
    reviewers = _reviewer_ids(db)
    main = scope == "reviewers"
    out: dict[str, Any] = {
        "month": month,
        "scope": scope,
        "from": first.isoformat(),
        "to": (nxt - timedelta(days=1)).isoformat(),
        "new_supplier_days": days,
        "exceptions": _exceptions(db, params, reviewers, scope),
        "small_decisions": _small_decisions(db, params, reviewers, scope),
        "runs_signed_alone": _signed_alone(db, params) if main else [],
        "new_suppliers_paid": _new_suppliers_paid(db, params) if main else [],
        "unmatched_bank_lines": _unmatched_bank_lines(db, first, nxt) if main else [],
        "reviewed": _reviewed(db, month, scope),
    }
    out["counts"] = {key: len(out[key]) for key in SECTIONS}
    out["can_mark"] = out["reviewed"] is None and nxt <= business_today()
    return out


def default_month(db: Session, scope: str, today: date) -> str:
    """The month the page opens on: the last month that is over when its list has anything on it, else this month so
    far (mid-month in a young company the closed month is empty)."""
    last = _previous(today)
    if any(review(db, last, scope)["counts"].values()):
        return last
    return f"{today:%Y-%m}"


def mark_reviewed(
    db: Session, month: str, user_id: int, note: str | None = None, scope: str = "reviewers"
) -> dict[str, Any]:
    """The reviewer marks a finished month reviewed: one row and one audit row with what the list held."""
    first, nxt = bounds(month)
    if nxt > business_today():
        raise ReviewError(f"{first:%b %Y} can be marked reviewed once the month is over")
    listed = review(db, month, scope)
    if listed["reviewed"] is not None:
        raise ReviewError(f"{first:%b %Y} was already marked reviewed", 409)
    who = org_code_of(db, user_id) or user(user_id).identity
    clean = (note or "").strip()[:1000] or None
    made = db.execute(
        text(
            "insert into sod_review (month, scope, reviewed_by, note, counts) values (:m, :s, :b, :n, cast(:c as jsonb)) "
            "on conflict do nothing returning month"
        ),
        {"m": month, "s": scope, "b": who, "n": clean, "c": json.dumps(listed["counts"])},
    ).first()
    if made is None:  # marked by someone else a moment ago
        raise ReviewError(f"{first:%b %Y} was already marked reviewed", 409)
    audit.record(db, user(user_id), "sod_review.reviewed", "sod_review", month, after={**listed["counts"], "scope": scope},
                 reason=clean)  # fmt: skip
    db.commit()
    return review(db, month, scope)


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
            (listed["counts"]["small_decisions"], "small decision"),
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
