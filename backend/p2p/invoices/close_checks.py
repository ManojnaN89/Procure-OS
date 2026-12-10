"""The month-end close checks (owner decision 11 Dec, close rule A): a month closes only when every check is done, or
Finance accepted it with a written reason. Nothing is skipped silently.

Each check reads what its own screen shows as of the month end, and is done only when nothing is left open:

- GST credit check: every registered GSTIN has a current GSTR-2B comparison for the month with no difference left.
- Close old orders: no short-close waits for a decision.
- Receipts posted: nothing a supplier shipped by the month end is still to be received, and no receipt of the month
  waits for its inspection.
- Price changes accepted or recovered: no invoice received by the month end is held for its price.
- Supplier statements matched: a statement covers the month and none of its lines is unmatched and unexplained.
- Tax at source worked out: no tax-at-source row of an invoice received by the month end waits for confirmation.
- Bank statement matched: the statement has lines in the month and none dated by its end is open.
- Invoices matched or held: no invoice received in the month is still unchecked.

Each check is with a person: the first holder of its role (no name when nobody holds it). The caller may act on a check
whose work their role allows; on anyone else's they may only remind, once a business day.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.matching import PRICE
from p2p.formulas.words import count
from p2p.platform import audit, notifications, permissions, tasks
from p2p.platform.sod import user

D = Decimal
TASK_KIND = "close_check"
FINANCE = ("Finance", "AP")


@dataclass(frozen=True)
class Check:
    key: str
    label: str
    roles: tuple[str, ...]  # who it is with: the first holder of these roles, in order
    work: str  # the permission that lets a person do the check's own work
    link: str


CHECKS = (
    Check("gst", "GST credit check", FINANCE, "gst.reconcile", "#/reconciliation/gstr2b"),
    Check("orders", "Close old orders and release commitments", ("Buyer",), "po.create",
          "#/budgets-period-close/order-closure"),
    Check("receipts", "Receipts posted", ("Operations", "Store"), "grn.create", "#/goods-receipt/receipts"),
    Check("prices", "Price changes accepted or recovered", ("Buyer",), "po.create",
          "#/budgets-period-close/price-variance"),
    Check("statements", "Supplier statements matched", FINANCE, "invoice.book", "#/reconciliation/supplier-statements"),
    Check("tds", "Tax at source worked out", FINANCE, "tds.confirm", "#/payments/tds"),
    Check("bank", "Bank statement matched", FINANCE, "payment.propose", "#/reconciliation/bank"),
    Check("invoices", "Invoices matched or held", FINANCE, "invoice.match", "#/invoices"),
)  # fmt: skip
BY_KEY = {c.key: c for c in CHECKS}


class CheckError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Found:
    done: bool
    open_count: int
    amount: Decimal | None
    words: str


def _one(db: Session, sql: str, **params: Any) -> Any:
    return db.execute(text(sql), params).one()


def _gst(db: Session, period: str, start: date, end: date) -> Found:
    registered = int(_one(db, "select count(*) from gst_registration")[0])
    missing = int(
        _one(
            db,
            "select count(*) from gst_registration g where not exists (select 1 from gstr2b_import i "
            "where i.gstin = g.gstin and i.period = :p and i.current)",
            p=period,
        )[0]
    )
    if not registered:
        return Found(False, 0, None, "No GST registration to check")
    imports = db.execute(text("select outcomes from gstr2b_import where period = :p and current"), {"p": period})
    differences = sum(sum(v for k, v in (o or {}).items() if k != "matched") for (o,) in imports)
    words = f"{count(missing, 'GSTIN')} without a comparison" if missing else ""
    words = words or (f"{count(int(differences), 'difference')} left" if differences else "")
    return Found(not missing and not differences, missing + int(differences), None, words)


def _orders(db: Session, period: str, start: date, end: date) -> Found:
    waiting = int(_one(db, "select count(*) from po_short_close where status = 'waiting'")[0])
    return Found(not waiting, waiting, None, f"{count(waiting, 'short-close')} waiting" if waiting else "")


def _receipts(db: Session, period: str, start: date, end: date) -> Found:
    shipped = int(
        _one(
            db,
            "with shipped as (select n.po_no, d.po_line_no, sum(d.qty) as q from dispatch_note n "
            "join dispatch_note_line d on d.note_id = n.id where n.shipped_on <= :e group by 1, 2), "
            "got as (select g.po_no, g.po_line_no, sum(g.qty_received) as q from gr_line g "
            "join goods_receipt h on h.no = g.gr_no where h.status = 'posted' group by 1, 2) "
            "select count(*) from shipped s join po_line pl on pl.po_no = s.po_no and pl.line_no = s.po_line_no "
            "left join got r on r.po_no = s.po_no and r.po_line_no = s.po_line_no "
            "where s.q > coalesce(r.q, 0) and pl.status not in ('cancelled', 'closed', 'short_closed')",
            e=end,
        )[0]
    )
    inspecting = int(
        _one(
            db,
            "select count(*) from goods_receipt where status = 'posted' and inspection_status = 'pending' "
            "and gate_entry_at::date <= :e",
            e=end,
        )[0]
    )
    parts = [f"{count(shipped, 'order line')} shipped, not received"] if shipped else []
    parts += [f"{count(inspecting, 'receipt')} waiting for inspection"] if inspecting else []
    return Found(not (shipped or inspecting), shipped + inspecting, None, "; ".join(parts))


def _prices(db: Session, period: str, start: date, end: date) -> Found:
    held, amount = _one(
        db,
        "select count(distinct i.no), coalesce(sum(m.variance_value), 0) from invoice i "
        "join match_result m on m.invoice_no = i.no where i.status = 'blocked' and i.received_on <= :e "
        "and m.result = 'blocked' and m.resolved_at is null and :price = any(coalesce(m.reasons, array[m.reason_codes]))",
        e=end,
        price=PRICE,
    )
    held = int(held)
    return Found(
        not held, held, D(amount) if held else None, f"{count(held, 'invoice')} held for price" if held else ""
    )


def _statements(db: Session, period: str, start: date, end: date) -> Found:
    covering, unmatched = _one(
        db,
        "select count(distinct v.id), count(l.id) filter (where l.outcome <> 'matched' and l.resolved_by is null) "
        "from vendor_statement v left join vendor_statement_line l on l.statement_id = v.id "
        "where v.period_from <= :e and v.period_to >= :s",
        s=start,
        e=end,
    )
    if not covering:
        return Found(False, 0, None, "No supplier statement covers the month")
    return Found(
        not unmatched, int(unmatched), None, f"{count(int(unmatched), 'line')} to explain" if unmatched else ""
    )


def _tds(db: Session, period: str, start: date, end: date) -> Found:
    waiting, amount = _one(
        db,
        "select count(*), coalesce(sum(t.amount), 0) from tds_entry t join invoice i on i.no = t.invoice_no "
        "where t.status = 'proposed' and i.received_on <= :e",
        e=end,
    )
    waiting = int(waiting)
    return Found(not waiting, waiting, D(amount) if waiting else None,
                 f"{count(waiting, 'row')} to confirm" if waiting else "")  # fmt: skip


def _bank(db: Session, period: str, start: date, end: date) -> Found:
    in_month, still_open, amount = _one(
        db,
        "select count(*) filter (where value_date between :s and :e), "
        "count(*) filter (where status = 'open' and value_date <= :e), "
        "coalesce(sum(amount) filter (where status = 'open' and value_date <= :e), 0) from bank_statement_line",
        s=start,
        e=end,
    )
    if not in_month:
        return Found(False, 0, None, "No bank statement lines in the month")
    still_open = int(still_open)
    return Found(not still_open, still_open, D(amount) if still_open else None,
                 f"{count(still_open, 'bank line')} open" if still_open else "")  # fmt: skip


def _invoices(db: Session, period: str, start: date, end: date) -> Found:
    unchecked = int(
        _one(
            db,
            "select count(*) from invoice where type = 'invoice' and status = 'received' "
            "and received_on between :s and :e",
            s=start,
            e=end,
        )[0]
    )
    return Found(not unchecked, unchecked, None, f"{count(unchecked, 'invoice')} not checked" if unchecked else "")


READERS = {
    "gst": _gst, "orders": _orders, "receipts": _receipts, "prices": _prices, "statements": _statements,
    "tds": _tds, "bank": _bank, "invoices": _invoices,
}  # fmt: skip


def holder(db: Session, roles: tuple[str, ...]) -> dict[str, Any] | None:
    """The person a check is with: the first holder of its roles, in order; None when nobody holds them."""
    for role in roles:
        row = db.execute(
            text("select user_id, display_name from user_profile where role = :r order by user_id limit 1"), {"r": role}
        ).first()
        if row:
            return {"user_id": int(row[0]), "name": str(row[1]), "role": role}
    return None


def _name(db: Session, user_id: str | None) -> str | None:
    if not user_id or not str(user_id).isdigit():
        return user_id
    found = db.execute(text("select display_name from user_profile where user_id = :u"), {"u": int(user_id)}).scalar()
    return str(found) if found else str(user_id)


def _accepted(db: Session, period: str) -> dict[str, dict[str, Any]]:
    return {
        str(r["check_key"]): dict(r)
        for r in db.execute(text("select * from period_close_check where period = :p"), {"p": period}).mappings()
    }


def _reminded(db: Session, period: str, on: date) -> set[str]:
    return {
        str(r[0])
        for r in db.execute(
            text("select check_key from period_close_reminder where period = :p and reminded_on = :d"),
            {"p": period, "d": on},
        )
    }


def read(
    db: Session, period: str, start: date, end: date, user_id: int | None = None, *, closed: bool = False
) -> list[dict[str, Any]]:
    """Every check of the month: done, accepted or open, who it is with, and what the caller may do on it."""
    accepted = _accepted(db, period)
    today = business_today()
    reminded = _reminded(db, period, today)
    out = []
    for check in CHECKS:
        found = READERS[check.key](db, period, start, end)
        took = accepted.get(check.key)
        status = "done" if found.done else "accepted" if took else "open"
        who = holder(db, check.roles)
        mine = user_id is not None and who is not None and who["user_id"] == user_id
        may_act = user_id is not None and (mine or permissions.can_anywhere(db, user_id, check.work))
        out.append(
            {
                "key": check.key, "label": check.label, "status": status, "done": found.done,
                "count": found.open_count, "amount": str(found.amount) if found.amount is not None else None,
                "words": found.words, "with": who, "link": check.link if may_act else None,
                "may_act": may_act,
                "can_remind": bool(not closed and status == "open" and who and not mine and user_id is not None),
                "reminded_today": check.key in reminded,
                "accepted": {"by": took["accepted_by"], "by_name": _name(db, took["accepted_by"]),
                             "at": took["accepted_at"].isoformat(), "reason": took["reason"],
                             "open_count": took["open_count"],
                             "open_amount": str(took["open_amount"]) if took["open_amount"] is not None else None}
                if took else None,
            }
        )  # fmt: skip
    return out


def frozen(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A closed month's checks as kept at its close, without what the closer could do on them (nobody acts on a
    closed month)."""
    return [{**c, "link": None, "may_act": False, "can_remind": False, "reminded_today": False} for c in checks]


def left_words(checks: list[dict[str, Any]]) -> list[str]:
    """The checks neither done nor accepted, each with who it is with, in words."""
    return [
        f"{c['label']} (with {c['with']['name']})" if c["with"] else f"{c['label']} (nobody holds the role)"
        for c in checks
        if c["status"] == "open"
    ]


def refuse_if_open(period: str, checks: list[dict[str, Any]]) -> None:
    left = left_words(checks)
    if left:
        raise CheckError(
            f"{period} cannot be closed yet: {count(len(left), 'check')} neither done nor accepted: " + "; ".join(left),
            409,
        )


def _known(key: str) -> Check:
    check = BY_KEY.get(key)
    if check is None:
        raise CheckError(f"there is no close check '{key}'", 404)
    return check


def accept(
    db: Session, period: str, key: str, user_id: int, reason: str | None, start: date, end: date
) -> dict[str, Any]:
    """Finance accepts an open check with a written reason; who, when and what was open are kept. The caller has
    checked the month is ended and not closed."""
    check = _known(key)
    why = (reason or "").strip()
    if not why:
        raise CheckError("a reason is needed to accept a close check")
    found = READERS[key](db, period, start, end)
    if found.done:
        raise CheckError(f"{check.label} is done; there is nothing to accept", 409)
    made = db.execute(
        text(
            "insert into period_close_check (period, check_key, reason, accepted_by, open_count, open_amount) "
            "values (:p, :k, :r, :b, :c, :a) on conflict do nothing returning accepted_at"
        ),
        {"p": period, "k": key, "r": why, "b": str(user_id), "c": found.open_count, "a": found.amount},
    ).scalar()
    if made is None:
        db.rollback()
        raise CheckError(f"{check.label} is already accepted for {period}", 409)
    audit.record(
        db, user(user_id), "period.check_accept", "period_close_check", f"{period}:{key}",
        after={"check": key, "open": found.open_count, "amount": str(found.amount) if found.amount else None,
               "words": found.words},
        reason=why,
    )  # fmt: skip
    db.commit()
    return {"period": period, "check": key, "status": "accepted", "reason": why, "accepted_by": str(user_id),
            "accepted_at": made.isoformat()}  # fmt: skip


def remind(
    db: Session, tenant: str, period: str, key: str, user_id: int, start: date, end: date, month: str
) -> dict[str, Any]:
    """Remind the person an open check is with: a task in their to-do list (or, when one is open, a new notice on it).
    Once a business day per check. Returns who was reminded."""
    check = _known(key)
    found = READERS[key](db, period, start, end)
    if found.done:
        raise CheckError(f"{check.label} is done; there is nobody to remind", 409)
    if key in _accepted(db, period):
        raise CheckError(f"{check.label} is accepted; there is nobody to remind", 409)
    who = holder(db, check.roles)
    if who is None:
        raise CheckError(f"nobody holds the {' or '.join(check.roles)} role to remind", 409)
    if who["user_id"] == user_id:
        raise CheckError(f"{check.label} is with you", 409)
    today = business_today()
    row = db.execute(
        text(
            "insert into period_close_reminder (period, check_key, reminded_on, reminded_user, reminded_by) "
            "values (:p, :k, :d, :u, :b) on conflict do nothing returning id"
        ),
        {"p": period, "k": key, "d": today, "u": who["user_id"], "b": str(user_id)},
    ).scalar()
    if row is None:
        db.rollback()
        raise CheckError(f"{who['name']} was already reminded about {check.label} today", 409)
    title = f"{month} close: {check.label}" + (f" ({found.words})" if found.words else "")
    case_key = f"{TASK_KIND}:{period}:{key}"
    open_task = db.execute(
        text("select id from task where case_key = :k and status in ('open', 'overdue')"), {"k": case_key}
    ).scalar()
    audit.record(
        db, user(user_id), "period.check_remind", "period_close_check", f"{period}:{key}",
        after={"check": key, "reminded": who["user_id"], "task": open_task},
    )  # fmt: skip
    if open_task:
        db.execute(text("update period_close_reminder set task_id = :t where id = :i"), {"t": open_task, "i": row})
        notifications.notify(db, tenant, who["user_id"], "task", f"Reminder: {title}", task_id=int(open_task),
                             link=check.link)  # fmt: skip
        task_id = int(open_task)
    else:
        task_id = tasks.create_task(
            db, tenant, kind=TASK_KIND, title=title, assignee=who["user_id"], sla_hours=8, case_key=case_key,
            payload={"period": period, "check": key}, actor=user(user_id),
        )  # fmt: skip
        db.execute(text("update period_close_reminder set task_id = :t where id = :i"), {"t": task_id, "i": row})
        db.commit()
    return {"period": period, "check": key, "reminded": who, "task_id": task_id, "on": today.isoformat()}


def finish(db: Session, period: str, user_id: int) -> None:
    """The month is closed: its open reminder tasks are done (in the caller's transaction)."""
    tasks.close(db, TASK_KIND, {"period": period}, user(user_id), "The month is closed")
