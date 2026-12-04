"""The Finance board (accounts payable, payments and the close): what to pay this week, small suppliers near the legal
deadline, blocked invoices and invoices to check."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas import boards as rules
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_inr
from p2p.formulas.payment import bank_return_reason
from p2p.formulas.words import count
from p2p.invoices import reconciliation
from p2p.invoices.service import can_read as can_read_invoices
from p2p.platform import invoice_api, invoice_intake_api, payment_api, settings
from p2p.platform.boards.common import SUPPLIER, Env, Row, as_date, day, inr, joined, kpi, money, rec
from p2p.platform.reconciliation_api import BOOKS
from p2p.platform.rows import rows as _rows

DUE = "#/payments/due"
MSME = "#/reconciliation/msme"
CASH_WEEKS = 4


def due_rows(env: Env) -> list[dict[str, Any]]:
    """Approved invoices a run would pay within the next four weeks (overdue included), net of tax at source, credits
    and advances, from the payment screen's own reading."""
    window = (rules.week_end(env.today) + timedelta(weeks=CASH_WEEKS - 1) - env.today).days
    data = payment_api.due(env.db, env.ctx, on=env.today.isoformat(), window=str(window))
    return [r for r in data["due"] if r["kind"] == "invoice"]


def pay_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    sunday = rules.week_end(env.today)
    week = [r for r in rows if (as_date(r["pay_by"]) or env.today) <= sunday]
    total = sum((money(r["net"]) or Decimal(0) for r in week), Decimal(0))
    overdue = [r for r in week if (as_date(r["pay_by"]) or env.today) < env.today]
    discounts = [r for r in week if (money(r["discount"]) or 0) > 0]
    tone = rules.RED if overdue else rules.AMBER if discounts else ""
    if overdue:
        sub = f"{count(len(overdue), 'invoice')} overdue"
    elif discounts:
        sub = f"none overdue · {inr(sum((money(r['discount']) or Decimal(0) for r in discounts), Decimal(0)))} discount this week"
    else:
        sub = "none overdue" if week else "nothing falls due by Sunday"
    shown = f"{len(week)} · {inr(total)}" if week else "0"
    return kpi("to-pay", "To pay this week", shown, sub, tone, week_due_href(env))


def week_due_href(env: Env) -> str:
    return f"{DUE}?on={env.today.isoformat()}&window={(rules.week_end(env.today) - env.today).days}&filter=pay_by"


def msme_rows(env: Env) -> list[dict[str, Any]]:
    warn = int(settings.number(env.db, "msme_warn_days", "7"))
    rows = reconciliation.msme_due(env.db, env.today, warn)
    for r in rows:
        r["tone"] = rules.msme_tone(env.today, r["deadline"], warn)
    return rows


def msme_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    total = sum((Decimal(r["total"]) for r in rows), Decimal(0))
    if rows:
        late = [r for r in rows if r["deadline"] <= env.today]
        first = min(r["deadline"] for r in rows)
        sub = f"{count(len(rows), 'invoice')} · " + (
            f"{len(late)} at or past the limit" if late else f"first limit {day(first, env.today)}"
        )
    else:
        sub = "no small supplier near the 45-day limit"
    return kpi("msme", "MSME near the deadline", inr(total) if rows else "0", sub,
               rules.worst(*(r["tone"] for r in rows)), MSME)  # fmt: skip


def blocked_rows(env: Env, invoices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for invoice in invoices:
        if invoice["status"] != "blocked":
            continue
        received = as_date(invoice["received_on"])
        age = working_days_between(received, env.today, env.calendar) if received else 0
        rows.append(
            {
                "no": invoice["id"],
                "supplier_invoice_no": invoice["number"],
                "supplier": invoice["supplier"],
                "total": money(invoice["total"]),
                "received_on": received,
                "block_reason": invoice["reason"],
                "payment_block": (invoice["block_why"] or {}).get("cause") or "Match needs review",
                "msme": invoice["msme"],
                "age": age,
                "tone": rules.RED if invoice["msme"] or age > rules.BLOCKED_RED_DAYS else rules.AMBER,
            }
        )
    return rows


def blocked_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    total = sum((r["total"] or Decimal(0) for r in rows), Decimal(0))
    if rows:
        oldest = max(r["age"] for r in rows)
        sub = f"oldest {count(oldest, 'working day')} · " + joined(sorted({str(r["payment_block"]) for r in rows}), 2)
    else:
        sub = "no invoice on hold"
    shown = f"{len(rows)} · {format_inr(total)}" if rows else "0"
    return kpi(
        "blocked", "Blocked invoices", shown, sub, rules.worst(*(r["tone"] for r in rows)), "#/invoices?tab=blocked"
    )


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
            "since": as_date(r["received_on"]),
            "kind": "draft",
            "next_step": "Check the details read from the document",
            "draft_id": r["id"],
        }
        for r in drafts
    ]


def check_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    oldest = max((working_days_between(r["since"], env.today, env.calendar) for r in rows if r["since"]), default=0)
    drafts = sum(1 for r in rows if r["kind"] == "draft")
    if rows:
        sub = (f"{drafts} read from email or upload · " if drafts else "") + (
            "oldest today" if oldest == 0 else f"oldest {count(oldest, 'working day')}"
        )
    else:
        sub = "nothing new to check"
    return kpi("to-check", "Invoices to check", str(len(rows)), sub,
               rules.age_tone(oldest, rules.CHECK_AMBER_DAYS) if rows else "", "#/invoices?tab=to_check")  # fmt: skip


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
            detail=bank_return_reason(r["fail_reason"] or ""), reason="Bank refused", tone=rules.RED, amount=r["amount"],
            action="Review", icon="credit-card", since=r["failed_at"].date() if r["failed_at"] else None,
        ))  # fmt: skip
    for r in msme:
        days = (env.today - r["accepted_on"]).days
        left = (r["deadline"] - env.today).days
        out.append(Row(
            title=f"{r['supplier']}: MSME, day {days} of {r['limit_days']}", record=r["invoice"],
            href=f"#/invoices/{r['invoice']}",
            detail=" · ".join(x for x in (r["number"], "written agreement" if r["agreement"] else "no written agreement",
                                         f"accepted {day(r['accepted_on'], env.today)}") if x),
            reason=f"MSME · {count(left, 'day')} left" if left > 0 else "MSME · limit reached", tone=r["tone"],
            amount=Decimal(r["total"]), note=f"pay by {day(r['deadline'], env.today)}", action="Add to run",
            icon="alert-triangle", since=r["accepted_on"],
        ))  # fmt: skip
    for r in blocked:
        out.append(Row(
            title=f"{r['supplier']}: {r['payment_block']}", record=r["no"],
            href=f"#/invoices/{r['no']}", detail=" · ".join(x for x in (r["supplier_invoice_no"], r["block_reason"]) if x),
            reason="Blocked", tone=r["tone"], amount=r["total"], note=f"blocked {count(r['age'], 'working day')}",
            action="Review", icon="receipt", since=r["received_on"],
        ))  # fmt: skip
    for r in checks:
        draft = r["kind"] == "draft"
        out.append(Row(
            title=f"Check {'the invoice read' if draft else 'the invoice'} from {r['supplier']}", record=r["record"],
            href=f"#/invoices?tab=drafts&draft={r['draft_id']}" if draft else f"#/invoices/{r['record']}",
            detail=r["next_step"], reason="To check",
            amount=r["total"], action="Check", icon="receipt", since=r["since"],
        ))  # fmt: skip
    lines = _rows(env.db, "select count(*) as n, coalesce(sum(amount), 0) as total, min(value_date) as since "
                          "from bank_statement_line where status = 'open'")[0]  # fmt: skip
    if lines["n"] and env.can("payment.propose", "payment.record"):
        out.append(Row(
            title="Bank lines to confirm", href="#/reconciliation/bank", detail="from the bank statements imported",
            reason="Bank", when=count(int(lines["n"]), "line"), note=inr(lines["total"]), action="Confirm",
            icon="building-bank", since=lines["since"],
        ))  # fmt: skip
    return out


def recommendations(env: Env, due: list[dict[str, Any]], msme: list[dict[str, Any]],
                    blocked: list[dict[str, Any]]) -> list[dict[str, str]]:  # fmt: skip
    out = []
    sunday = rules.week_end(env.today)
    week = [r for r in due if (as_date(r["pay_by"]) or env.today) <= sunday]
    if week:
        total = sum((money(r["net"]) or Decimal(0) for r in week), Decimal(0))
        small = [r for r in msme if r["deadline"] <= sunday + timedelta(days=7)]
        why = f"{count(len(week), 'invoice')} {'falls' if len(week) == 1 else 'fall'} due by Sunday {day(sunday, env.today)}"
        why += (
            f"; {count(len(small), 'MSME invoice')} {'reaches' if len(small) == 1 else 'reach'} the legal limit by {day(max(r['deadline'] for r in small), env.today)}."
            if small
            else "."
        )
        out.append(rec("Payment plan", f"{inr(total)} this week", why, "Propose the run", week_due_href(env)))
    by_supplier: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in blocked:
        by_supplier[(r["supplier"], str(r["payment_block"]))].append(r)
    for (supplier, block), group in sorted(by_supplier.items(), key=lambda kv: -len(kv[1])):
        if len(group) >= 2:
            out.append(rec("Blocks by supplier", f"{count(len(group), 'invoice')} from {supplier}",
                           f"All blocked for {block.replace('_', ' ')}: {joined([g['no'] for g in group])}. One request "
                           "to the supplier can clear them.", "Open blocked invoices", "#/invoices?tab=blocked"))  # fmt: skip
            break
    last_month = (env.today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if env.can("payment.view") and not _rows(env.db, "select 1 from period_close where period = :p", p=last_month):
        open_lines = _rows(env.db, "select count(*) as n from bank_statement_line where status = 'open'")[0]["n"]
        month = (env.today.replace(day=1) - timedelta(days=1)).strftime("%B")
        out.append(rec("Month close", f"{month} is not closed",
                       (f"Next: confirm {count(int(open_lines), 'bank line')}, then received not invoiced." if open_lines
                        else "Next: check received not invoiced, then close the month."),
                       f"Open {month} close", f"#/budgets-period-close/period-close/{last_month}"))  # fmt: skip
    return out[:4]


def cash_chart(env: Env, due: list[dict[str, Any]]) -> dict[str, Any]:
    weeks = rules.weeks_from(env.today, CASH_WEEKS)
    slots: dict[str, dict[str, Decimal]] = {"overdue": {"msme": Decimal(0), "other": Decimal(0)}}
    slots.update({w.isoformat(): {"msme": Decimal(0), "other": Decimal(0)} for w in weeks})
    counts: dict[str, int] = defaultdict(int)
    for r in due:
        pay_by = as_date(r["pay_by"]) or env.today
        key = "overdue" if pay_by < env.today else rules.week_start(pay_by).isoformat()
        if key in slots:
            slots[key]["msme" if r["msme"] else "other"] += money(r["net"]) or Decimal(0)
            counts[key] += 1
    bars = [
        {"week": key, "label": inr(v["msme"] + v["other"]), "caption": count(counts[key], "invoice") if counts[key] else "",
         "values": {"msme": str(v["msme"]), "other": str(v["other"])}}
        for key, v in slots.items() if v["msme"] or v["other"]
    ]  # fmt: skip
    return {
        "key": "cash", "kind": "weeks", "title": "Cash out by week", "sub": f"by pay-by date, next {CASH_WEEKS} weeks",
        "unit": "Rs", "weeks": ["overdue", *[w.isoformat() for w in weeks]],
        "series": [
            {"key": "msme", "label": "MSME suppliers", "color": "#0F6F6B"},
            {"key": "other", "label": "others", "color": "#9CC9C5"},
        ],
        "bars": bars, "empty": "" if bars else "Nothing approved falls due in the next 4 weeks.",
    }  # fmt: skip


def headline(env: Env, figures: list[dict[str, str]], msme: list[dict[str, Any]]) -> str:
    parts = []
    pay = figures[0]
    if pay["value"] != "0":
        n, _, amount = pay["value"].partition(" · ")
        parts.append(f"{count(int(n), 'invoice')} {'is' if n == '1' else 'are'} due this week, {amount}.")
    else:
        parts.append("Nothing falls due this week.")
    if msme:
        dates = sorted({r["deadline"] for r in msme})[:2]
        parts.append(f"{count(len(msme), 'MSME invoice')} {'reaches' if len(msme) == 1 else 'reach'} the legal limit on "
                     f"{' and '.join(day(d, env.today) for d in dates)}.")  # fmt: skip
    if figures[2]["value"] != "0":
        blocked = int(figures[2]["value"].split(" · ")[0])
        parts.append(f"{count(blocked, 'invoice')} {'is' if blocked == 1 else 'are'} blocked.")
    return " ".join(parts)


def board(env: Env) -> dict[str, Any]:
    due = due_rows(env) if env.may_read("payments") else []
    books = env.can(*BOOKS)
    msme = msme_rows(env) if books else []
    may_read_invoices = can_read_invoices(env.db, env.uid)
    invoices = invoice_api.list_invoices(env.db, env.ctx) if may_read_invoices else []
    blocked = blocked_rows(env, invoices)
    checks = to_check(env, invoices) if may_read_invoices else []
    figures = [pay_figure(env, due), msme_figure(env, msme), blocked_figure(env, blocked), check_figure(env, checks)]
    return {
        "headline": headline(env, figures, msme),
        "action": {"label": "Propose payment run", "href": DUE},
        "kpis": figures,
        "rows": own_rows(env, msme, blocked, checks),
        "recommendations": recommendations(env, due, msme, blocked),
        "charts": [cash_chart(env, due)],
    }
