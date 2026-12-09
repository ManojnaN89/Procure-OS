"""The Finance board (accounts payable and payments): new invoices, held invoices, what is due for payment this week
(small suppliers near their legal deadline turn it red) and the payment runs that need a person; a small table of what
falls due by week; the cases that need Finance now."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas import boards as rules
from p2p.formulas.invoice_holds import WAITING_WORDS
from p2p.formulas.kpis import working_days_between
from p2p.formulas.payment import PAYMENT_RUN_DAYS, bank_return_reason
from p2p.formulas.words import count, working_days_words
from p2p.invoices import reconciliation
from p2p.invoices.service import can_read as can_read_invoices
from p2p.platform import invoice_api, invoice_intake_api, payment_api, settings
from p2p.platform.boards.common import SUPPLIER, Env, Row, as_date, day, inr, kpi, money
from p2p.platform.reconciliation_api import BOOKS
from p2p.platform.rows import rows as _rows

PAY = "#/payments?view=to-pay"
RUNS = "#/payments?view=runs"
NEW = "#/invoices?tab=new"
HOLD = "#/invoices?tab=hold"
DUE_DAYS = 120  # how far ahead the table of what falls due looks


def due_rows(env: Env) -> list[dict[str, Any]]:
    """Approved invoices a run would pay within the next four months (overdue included), net of tax at source, credits
    and advances, from the payment screen's own reading."""
    data = payment_api.due(env.db, env.ctx, on=env.today.isoformat(), window=str(DUE_DAYS))
    return [r for r in data["due"] if r["kind"] == "invoice"]


def run_day_date(env: Env) -> date | None:
    """The next payment run day (today counts) when the company has set one; None when it has not."""
    named = settings.value(env.db, "payment_run_day", "")
    if named not in PAYMENT_RUN_DAYS:
        return None
    return env.today + timedelta(days=(PAYMENT_RUN_DAYS.index(named) - env.today.weekday()) % 7)


def pay_by_date(r: dict[str, Any], env: Env) -> date:
    return as_date(r["pay_by"]) or env.today


def pay_figure(env: Env, rows: list[dict[str, Any]], msme: list[dict[str, Any]]) -> dict[str, str]:
    """Due for payment: the invoices to pay by the company's run day (else by Sunday), overdue ones included. A small
    supplier whose deadline is within the warning days turns the card red and says so."""
    limit = run_day_date(env) or rules.week_end(env.today)
    week = [r for r in rows if pay_by_date(r, env) <= limit]
    overdue = [r for r in week if pay_by_date(r, env) < env.today]
    warn = int(settings.number(env.db, "msme_warn_days", "7"))
    if msme:
        sub = count(len(msme), "small supplier invoice") + f" due within {count(warn, 'day')}"
        tone = rules.RED
    elif overdue:
        sub, tone = f"{count(len(overdue), 'invoice')} overdue", rules.RED
    else:
        sub, tone = ("none overdue" if week else "nothing due"), ""
    return kpi("to-pay", "Due for payment", str(len(week)), f"This week · {sub}", tone, PAY)


def due_weeks(env: Env, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The small table under the cards: what falls due overdue, this week, next week and later (count and rupees)."""
    slots: dict[str, list[dict[str, Any]]] = {"overdue": [], "week": [], "next": [], "later": []}
    for r in rows:
        slots[rules.due_slot(pay_by_date(r, env), env.today)].append(r)
    names = {"overdue": "Overdue", "week": "This week", "next": "Next week", "later": "Later"}
    return {
        "key": "due-weeks", "kind": "table", "title": "Payments due by week", "sub": "",
        "empty": "" if rows else "Nothing approved is waiting to be paid.",
        "columns": ["", "Invoices", "Amount"],
        "rows": [
            {"label": names[key], "count": len(group), "tone": rules.RED if key == "overdue" and group else "",
             "amount": str(sum((money(r["net"]) or Decimal(0) for r in group), Decimal(0)))}
            for key, group in slots.items()
        ],
    }  # fmt: skip


def msme_rows(env: Env) -> list[dict[str, Any]]:
    warn = int(settings.number(env.db, "msme_warn_days", "7"))
    rows = reconciliation.msme_due(env.db, env.today, warn)
    for r in rows:
        r["tone"] = rules.msme_tone(env.today, r["deadline"], warn)
    return rows


def held_tone(msme: bool, age: int) -> str:
    """A held invoice is red for a small supplier or after a week, amber before."""
    return rules.RED if msme or age > rules.BLOCKED_RED_DAYS else rules.AMBER


def held_rows(env: Env, invoices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for invoice in invoices:
        if invoice["status"] != "blocked":
            continue
        received = as_date(invoice["received_on"])
        age = working_days_between(received, env.today, env.calendar) if received else 0
        why = invoice["block_why"] or {}
        waiting = bool(why.get("waiting"))
        rows.append(
            {
                "no": invoice["id"],
                "supplier_invoice_no": invoice["number"],
                "supplier": invoice["supplier"],
                "total": money(invoice["total"]),
                "received_on": received,
                "block_reason": invoice["reason"],
                "reason_words": why.get("words") or "Match needs review",
                "waiting_for": why.get("waiting_for") or "Finance",
                "waiting": waiting,
                "msme": invoice["msme"],
                "age": age,
                # goods not yet received are awaited, not a fault: neutral, however long (the clock of a small
                # supplier starts when the goods are accepted)
                "tone": "" if waiting else held_tone(invoice["msme"], age),
            }
        )
    return rows


def held_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    if rows:
        oldest = max(r["age"] for r in rows)
        sub = f"oldest {working_days_words(oldest)}"
        if waiting := sum(1 for r in rows if r.get("waiting")):
            sub += f" · {waiting} waiting for goods"
    else:
        sub = "no invoice on hold"
    return kpi("blocked", "Held invoices", str(len(rows)), sub, rules.worst(*(r["tone"] for r in rows)), HOLD)


def to_check(env: Env, invoices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use the same invoice and draft records shown in the invoice register."""
    drafts = invoice_intake_api.list_drafts(env.db, env.ctx) if env.can("invoice.view", "invoice.book") else []
    return [
        {
            "record": r["id"],
            "supplier": r["supplier"],
            "total": money(r["total"]),
            "since": as_date(r["received_on"]),
            "kind": "invoice",
            "next_step": r["next_action"],
        }
        for r in invoices
        if r["to_check"]
    ] + [
        {
            "record": "",
            "supplier": r["supplier"] or r["filename"],
            "total": money(r["total"]),
            "since": as_date(r["received_on"] or r["created_at"]),
            "kind": "draft",
            "next_step": "Check the details read from the document",
            "draft_id": r["id"],
        }
        for r in drafts
    ]


def check_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    oldest = max((working_days_between(r["since"], env.today, env.calendar) for r in rows if r["since"]), default=0)
    sub = f"oldest {working_days_words(oldest)}" if rows else "nothing new"
    return kpi("to-check", "New invoices", str(len(rows)), sub,
               rules.age_tone(oldest, rules.CHECK_AMBER_DAYS) if rows else "", NEW)  # fmt: skip


# a run with a payment the bank sent back is not "waiting": that payment is listed (and counted) on its own
OPEN_RUN = (
    "status in ('proposed', 'approved', 'file_generated') "
    "and not exists (select 1 from payment p where p.run_no = payment_run.no and p.status = 'failed')"
)


def run_counts(env: Env) -> dict[str, int]:
    """Payment runs waiting for approval and with a bank file to send, and payments the bank sent back."""
    sql = f"select status, count(*) as n from payment_run where {OPEN_RUN} group by status"  # noqa: S608 - fixed text
    by_status = {r["status"]: int(r["n"]) for r in _rows(env.db, sql)}
    failed = _rows(env.db, "select count(*) as n from payment where status = 'failed'")[0]["n"]
    return {"approval": by_status.get("proposed", 0),
            "file": by_status.get("approved", 0) + by_status.get("file_generated", 0), "failed": int(failed)}  # fmt: skip


def runs_figure(counts: dict[str, int]) -> dict[str, str]:
    parts = [
        f"{counts['approval']} waiting for approval" if counts["approval"] else "",
        f"{counts['file']} bank {'file' if counts['file'] == 1 else 'files'} to send" if counts["file"] else "",
        f"{counts['failed']} failed" if counts["failed"] else "",
    ]
    tone = rules.RED if counts["failed"] else rules.AMBER if counts["approval"] or counts["file"] else ""
    return kpi("runs", "Payment runs", str(sum(counts.values())), " · ".join(p for p in parts if p) or "nothing open",
               tone, RUNS)  # fmt: skip


def own_rows(
    env: Env, msme: list[dict[str, Any]], blocked: list[dict[str, Any]], checks: list[dict[str, Any]]
) -> list[Row]:
    out: list[Row] = []
    for r in _rows(
        env.db,
        f"select p.no, p.amount, p.failed_at, p.fail_reason, {SUPPLIER} as supplier from payment p "  # noqa: S608 - a fixed fragment
        "join supplier s on s.code = p.supplier_code where p.status = 'failed' order by p.failed_at",
    ):
        out.append(Row(
            title=f"Payment to {r['supplier']} failed", record=r["no"], href=f"#/payments/runs?payment={r['no']}",
            detail=bank_return_reason(r["fail_reason"] or ""), reason="Payment failed", tone=rules.RED, amount=r["amount"],
            action="Review", icon="credit-card", since=r["failed_at"].date() if r["failed_at"] else None,
        ))  # fmt: skip
    for r in _rows(
        env.db,
        f"select no, run_date, total, status from payment_run where {OPEN_RUN} order by run_date, no",  # noqa: S608 - fixed text
    ):
        waiting = r["status"] == "proposed"
        out.append(Row(
            title=f"Payment run {'waiting for approval' if waiting else 'with its bank file to send'}", record=r["no"],
            href=f"#/payments/{r['no']}", reason="Waiting for approval" if waiting else "Bank file",
            amount=r["total"], note=f"run date {day(r['run_date'], env.today)}", action="Open", icon="credit-card",
            since=r["run_date"],
        ))  # fmt: skip
    for r in msme:
        days = (env.today - r["accepted_on"]).days
        left = (r["deadline"] - env.today).days
        out.append(Row(
            title=f"{r['supplier']}: small supplier, day {days} of {r['limit_days']}", record=r["invoice"],
            href=f"#/invoices/{r['invoice']}",
            detail=" · ".join(x for x in (r["number"], "written agreement" if r["agreement"] else "no written agreement",
                                         f"accepted {day(r['accepted_on'], env.today)}") if x),
            reason=f"{count(left, 'day')} left" if left > 0 else "Limit reached", tone=r["tone"],
            amount=Decimal(r["total"]), note=f"pay by {day(r['deadline'], env.today)}", action="Open",
            icon="alert-triangle", since=r["accepted_on"],
        ))  # fmt: skip
    for r in blocked:
        out.append(Row(
            title=f"{r['supplier']}: {r['reason_words']}", record=r["no"],
            href=f"#/invoices/{r['no']}", detail=" · ".join(x for x in (r["supplier_invoice_no"], f"waiting for {r['waiting_for']}") if x),
            reason=WAITING_WORDS if r.get("waiting") else "On hold", tone=r["tone"], amount=r["total"],
            note=f"{'waiting' if r.get('waiting') else 'held'} {working_days_words(r['age'])}",
            action="Follow up", icon="receipt", since=r["received_on"],
        ))  # fmt: skip
    for r in checks:
        draft = r["kind"] == "draft"
        out.append(Row(
            title=f"New invoice from {r['supplier']}", record=r["record"],
            href=f"#/invoices?tab=new&draft={r['draft_id']}" if draft else f"#/invoices/{r['record']}",
            detail=r["next_step"], reason="New",
            amount=r["total"], action="Confirm", icon="receipt", since=r["since"],
        ))  # fmt: skip
    lines = _rows(env.db, "select count(*) as n, coalesce(sum(amount), 0) as total, min(value_date) as since "
                          "from bank_statement_line where status = 'open'")[0]  # fmt: skip
    if lines["n"] and env.can("payment.propose", "payment.record"):
        out.append(Row(
            title="Bank lines to confirm", href="#/reconciliation?view=bank", detail="from the bank statements imported",
            reason="Bank reconciliation", when=count(int(lines["n"]), "line"), note=inr(lines["total"]), action="Confirm",
            icon="building-bank", since=lines["since"],
        ))  # fmt: skip
    return out


def board(env: Env) -> dict[str, Any]:
    due = due_rows(env) if env.may_read("payments") else []
    books = env.can(*BOOKS)
    msme = msme_rows(env) if books else []
    may_read_invoices = can_read_invoices(env.db, env.uid)
    invoices = invoice_api.list_invoices(env.db, env.ctx) if may_read_invoices else []
    held = held_rows(env, invoices)
    checks = to_check(env, invoices) if may_read_invoices else []
    counts = run_counts(env) if env.may_read("payments") else {"approval": 0, "file": 0, "failed": 0}
    return {
        "headline": "",  # the owner asked for no sentence above the cards: they already say it
        "action": None,
        "kpis": [check_figure(env, checks), held_figure(env, held), pay_figure(env, due, msme), runs_figure(counts)],
        "rows": own_rows(env, msme, held, checks),
        "recommendations": [],
        "charts": [due_weeks(env, due)],
        "activity": False,  # automated actions are in the log, not on the Finance dashboard
    }


def menu_counts(env: Env) -> dict[str, int]:
    """The side-menu badges, from the dashboard's own cards so the two can never differ: Invoices is the new and the
    held invoices, Payments the invoices to pay and the runs that need a person."""
    figures = {k["key"]: int(k["value"]) for k in board(env)["kpis"]}
    return {
        "new": figures["to-check"],
        "hold": figures["blocked"],
        "invoices": figures["to-check"] + figures["blocked"],
        "to_pay": figures["to-pay"],
        "runs": figures["runs"],
        "payments": figures["to-pay"] + figures["runs"],
    }
