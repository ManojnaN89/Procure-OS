"""The bank statement: the bank's own lines settle payments, one payment at a time (2.1, Q18, OP-5).

A debit line is matched to a payment from a bank file by the payment number (or the reference sent in the file)
appearing in the line's narration or bank reference, and by the amount to the paisa. It settles that payment whatever
the rest of its run does; the run is `paid` when none of its payments waits and at least one settled. A credit line is
kept: one that names a payment of ours with the same amount is listed for a person as "may be the bank returning
<payment>" and never applied by itself. Anything else goes to a person: a line with no payment, an amount that differs,
a date that has not come, a payment already matched. Importing the same statement again changes nothing.
"""

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import reconciliation as rules
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.invoices import settlement, statement_columns
from p2p.invoices.service import InvoiceError
from p2p.invoices.statement_columns import BankLayout
from p2p.platform import audit, settings, tasks, users
from p2p.platform.sod import user

D = Decimal
DATE_COLUMNS = ("date", "value date", "txn date", "transaction date", "paid on", "posting date")
UTR_COLUMNS = ("utr", "utr no", "utr number", "bank reference", "bank ref", "txn id", "transaction id")
DEBIT_COLUMNS = ("debit", "debit amount", "withdrawal", "withdrawal amt")
CREDIT_COLUMNS = ("credit", "credit amount", "deposit", "deposit amount")
AMOUNT_COLUMNS = ("amount",)
MAX_LINES = 5000
_CREDIT_WORDS = re.compile(r"\b(?:RTN|RETURN|CREDIT|DEPOSIT|REFUND)\b", re.I)


@dataclass
class Line:
    row: int
    paid_on: date | None
    utr: str
    reference: str
    narration: str
    amount: D
    direction: str = "debit"

    @property
    def text(self) -> str:
        """Both bank columns: a payment may be named by either one."""
        return " ".join(part for part in (self.reference, self.narration) if part)


@dataclass
class Outcome:
    settled: list[dict[str, Any]] = field(default_factory=list)  # payments a line settled
    runs_paid: list[str] = field(default_factory=list)
    already_paid: list[dict[str, Any]] = field(default_factory=list)
    for_a_person: list[dict[str, Any]] = field(default_factory=list)
    returns: list[dict[str, Any]] = field(default_factory=list)  # credit lines that may be a return
    skipped: int = 0
    task_id: int | None = None


def _cell(row: list[str], i: int | None) -> str:
    return row[i].strip() if i is not None and i < len(row) else ""


def read_date(value: str) -> date | None:
    """A date as banks and suppliers write it (2026-11-05, 05-11-2026, 05/11/2026, 05/11/26, 05-Nov-2026, 05-Nov-26,
    05 Nov 2026, 05.11.2026, with or without a time). The day comes before the month."""
    value = value.strip()
    for fmt in (
        "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y",
        "%d/%m/%y", "%d-%m-%y", "%d-%b-%y", "%d %b %y", "%d.%m.%y",
        "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d-%b-%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M",
    ):  # fmt: skip
        try:
            return datetime.strptime(value, fmt).date()  # noqa: DTZ007 - a calendar date, no time
        except ValueError:
            continue
    return None


def read_amount(value: str) -> D | None:
    """An amount with or without commas, spaces, a rupee sign, INR or Rs."""
    cleaned = re.sub(r"[,\s₹]|INR|Rs\.?", "", value.strip(), flags=re.I)
    if not cleaned:
        return None
    try:
        out = D(cleaned)
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


_DRCR_SUFFIX = re.compile(r"^(.*?)\s*\b(DR|CR|DEBIT|CREDIT)\b\.?$", re.I)
_TRAILER = re.compile(r"statement summary|end of statement|grand total|generated on|computer generated|\*{3,}", re.I)
_SUMMARY_WORDS = re.compile(
    r"\b(?:opening balance|closing balance|total|statement summary|summary|brought forward|carried forward|"
    r"dr count|cr count|debit count|credit count|end of statement|computer generated|registered office|page \d+)\b",
    re.I,
)


def signed_amount(value: str, marker: str = "") -> tuple[D | None, str | None]:
    """An amount cell with its direction when it says one: '99,800.00 Dr', '(1,180.00)', or a Dr/Cr marker column.
    Returns (the amount, 'debit' or 'credit' or None when the cell does not say)."""
    text_ = value.strip()
    direction: str | None = None
    found = _DRCR_SUFFIX.match(text_)
    if found:
        text_, direction = found.group(1), "debit" if found.group(2).upper() in ("DR", "DEBIT") else "credit"
    if text_.startswith("(") and text_.endswith(")"):
        text_, direction = text_[1:-1], "debit"
    if direction is None and marker.strip():
        word = marker.strip().upper().rstrip(".")
        direction = "debit" if word in ("DR", "D", "DEBIT") else "credit" if word in ("CR", "C", "CREDIT") else None
    return read_amount(text_), direction


def _line_amounts(cell: Any, cols: dict[str, int], reference: str, narration: str) -> tuple[D | None, D | None]:
    """(debit, credit) of one row: two columns, or one amount with a Dr/Cr word, a minus sign or the narration."""
    if "debit" in cols or "credit" in cols:
        return (
            read_amount(cell("debit")) if "debit" in cols else None,
            read_amount(cell("credit")) if "credit" in cols else None,
        )
    amount, said = signed_amount(cell("amount"), cell("drcr"))
    if amount is None:
        return None, None
    if said == "debit" or amount < 0:
        return abs(amount), None
    if said == "credit" or (amount > 0 and _CREDIT_WORDS.search(f"{reference} {narration}")):
        return None, amount
    return amount, None


def parse_rows(
    rows: list[list[str]], header_row: int, cols: dict[str, int]
) -> tuple[list[Line], list[dict[str, Any]], list[dict[str, Any]]]:
    """The statement's lines (debits and credits), the lines that could not be read (for a person), and the lines left
    out with the reason: the account information above the headings, totals and summaries, rows with no amount."""
    if len(rows) - header_row - 1 > MAX_LINES:
        raise InvoiceError(f"a statement can have at most {MAX_LINES} lines")
    lines: list[Line] = []
    bad: list[dict[str, Any]] = []
    skipped = [{"row": n, "why": "account information above the column headings"} for n in range(1, header_row + 1)]
    ended = False
    for i in range(header_row + 1, len(rows)):
        r, n = rows[i], i + 1
        ended = ended or bool(_TRAILER.search(" ".join(r)))
        if ended:  # a summary block after the lines: its numbers are not payments
            skipped.append({"row": n, "why": "after the end of the statement"})
            continue

        def cell(name: str, r: list[str] = r) -> str:
            return _cell(r, cols.get(name))

        reference, narration = cell("reference"), cell("narration")
        if not reference:  # the first text column is the reference, the next ones the narration
            reference, narration = narration, ""
        debit, credit = _line_amounts(cell, cols, reference, narration)
        on_text = cell("date") or cell("value_date")
        summary = _SUMMARY_WORDS.search(" ".join(c for c in r if c.strip()))
        no_date = read_date(on_text) is None and read_date(cell("value_date")) is None
        if summary and no_date:
            skipped.append({"row": n, "why": "a total or summary line"})
            continue
        if not on_text and not (debit or credit):
            skipped.append({"row": n, "why": "no date and no amount"})
            continue
        if debit and debit > 0 and (credit is None or credit <= 0):
            amount, direction = debit, "debit"
        elif credit and credit > 0 and (debit is None or debit <= 0):
            amount, direction = credit, "credit"
        else:
            skipped.append({"row": n, "why": "no amount"})
            continue
        paid_on = read_date(on_text) or read_date(cell("value_date"))
        lines.append(Line(n, paid_on, cell("utr"), reference, narration, amount, direction))
        if paid_on is None:
            bad.append({"row": n, "amount": str(amount), "why": f"the date '{on_text}' cannot be read"})
    return lines, bad, skipped


def source_rows(source: str | bytes, filename: str | None = None) -> list[list[str]]:
    """The rows of a statement given as CSV text, or as the bytes of a CSV or Excel file."""
    if isinstance(source, str):
        rows = [r for r in csv.reader(io.StringIO(source.lstrip("\ufeff"))) if any(c.strip() for c in r)]
    else:
        rows = statement_columns.read_rows(source, filename or "statement.csv")
    if not rows:
        raise InvoiceError("the statement is empty")
    return rows


def parse(csv_text: str) -> tuple[list[Line], list[dict[str, Any]], int]:
    """A statement in our own template's headings: its lines, the lines to read by a person, and how many were left out."""
    rows = source_rows(csv_text)
    proposal = BankLayout.propose(rows)
    if proposal.header_row is None or proposal.problems:
        raise InvoiceError("the statement cannot be read: " + "; ".join(proposal.problems or ["no headings found"]))
    cols = BankLayout.columns_of(rows, proposal.header_row, proposal.mapping)
    lines, bad, skipped = parse_rows(rows, proposal.header_row, cols)
    return lines, bad, len(skipped)


def default_account(db: Session) -> str:
    """The company bank account a statement belongs to when none is named: the one runs pay from."""
    return str(
        db.execute(
            text(
                "select code from company_bank_account where purpose is null or purpose = 'payments' order by code limit 1"
            )
        ).scalar()
        or ""
    )


def _payments(db: Session) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select p.no, p.reference, p.amount, p.run_no, p.status, p.utr, p.paid_on, r.run_date "
                "from payment p join payment_run r on r.no = p.run_no "
                "where p.status in ('in_file', 'recorded', 'settled') order by p.no"
            )
        ).mappings()
    ]


def _key(line: Line, seen: dict[str, int]) -> str:
    """The same bank line, in this statement or an overlapping one, has the same key (identical lines are counted)."""
    base = f"{line.direction}|{line.paid_on}|{line.utr.upper()}|{line.text.upper()}|{line.amount}"
    seen[base] = seen.get(base, 0) + 1
    return hashlib.sha256(f"{base}|{seen[base]}".encode()).hexdigest()


def _keep(
    db: Session,
    key: str,
    line: Line,
    status: str,
    user_id: int,
    *,
    payment: str | None = None,
    why: str | None = None,
) -> int:
    """Keep the line; a line kept before changes only while nobody has settled it. Returns its id."""
    db.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, utr, narration, amount, status, payment_no, "
            "why, imported_by, direction) values (:k, :r, :d, :u, :n, :a, :s, :p, :w, :by, :dir) "
            "on conflict (line_key) do update set status = excluded.status, payment_no = excluded.payment_no, "
            "why = excluded.why, row_no = excluded.row_no where bank_statement_line.status in ('open', 'waiting')"
        ),
        {
            "k": key, "r": line.row, "d": line.paid_on, "u": line.utr or None, "n": line.text[:500] or None,
            "a": line.amount, "s": status, "p": payment, "w": why, "by": str(user_id), "dir": line.direction,
        },
    )  # fmt: skip
    return int(db.execute(text("select id from bank_statement_line where line_key = :k"), {"k": key}).scalar_one())


def _linked(db: Session) -> dict[str, str]:
    """Payments a kept debit line already stands for, and that line's key."""
    return {
        str(r[0]): str(r[1])
        for r in db.execute(
            text(
                "select payment_no, line_key from bank_statement_line where payment_no is not null "
                "and direction = 'debit' and status in ('waiting', 'confirmed', 'matched')"
            )
        )
    }


def import_statement(
    db: Session,
    source: str | bytes,
    user_id: int,
    *,
    today: date,
    tenant: str | None = None,
    filename: str | None = None,
    account: str | None = None,
) -> dict[str, Any]:
    """Match the statement's lines to payments, settle each payment on its own line, and keep every line.

    `source` is CSV text or the bytes of a CSV or Excel file. A file in our template's headings is read as it is; any
    other layout needs the columns confirmed once for the company bank account (`NeedsMapping` carries the proposal)."""
    rows = source_rows(source, filename)
    account = account or default_account(db)
    header_row, cols, _ = BankLayout.resolve(db, rows, account)
    lines, unreadable, skipped_rows = parse_rows(rows, header_row, cols)
    out = Outcome(skipped=len(skipped_rows), for_a_person=list(unreadable))
    why_unreadable = {b["row"]: b["why"] for b in unreadable}
    pool = _payments(db)
    linked = _linked(db)
    seen: dict[str, int] = {}
    for line in lines:
        key = _key(line, seen)
        if line.row in why_unreadable:
            _keep(db, key, line, "open", user_id, why=why_unreadable[line.row])
            continue
        shown = {
            "row": line.row,
            "date": line.paid_on.isoformat() if line.paid_on else None,
            "amount": str(line.amount),
            "reference": (line.reference or line.narration or line.utr)[:80],
            "direction": line.direction,
        }
        haystack = f"{line.text} {line.utr}".upper()
        named = [
            p
            for p in pool
            if p["no"].upper() in haystack or (p["reference"] and str(p["reference"]).upper() in haystack)
        ]
        same = [p for p in named if D(p["amount"]) == line.amount]
        if line.direction == "credit":
            possible = same[0] if same else (named[0] if named else None)
            if possible is not None:
                credit_why = f"may be the bank returning {possible['no']}"
                out.returns.append({**shown, "payment": possible["no"], "why": credit_why})
            else:
                credit_why = "a credit that names no payment of ours"
                out.for_a_person.append({**shown, "why": credit_why})
            _keep(db, key, line, "open", user_id, why=credit_why)
            continue
        why: str | None = None
        if not named:
            why = "no payment has this reference"
        elif not same:
            why = "the amount differs: payment " + ", ".join(
                f"{p['no']} is {format_inr(p['amount'])}" for p in named[:3]
            )
        elif len({p["no"] for p in same}) > 1:
            why = "more than one payment fits: " + ", ".join(p["no"] for p in same[:4])
        else:
            p = same[0]
            if p["status"] == "settled":
                out.already_paid.append({**shown, "payment": p["no"]})
                _keep(db, key, line, "matched", user_id, payment=p["no"])
            elif p["no"] in linked and linked[p["no"]] != key:
                why = f"payment {p['no']} is already matched by an earlier line"
            elif line.paid_on is not None and line.paid_on > today:
                why = "the bank date has not come yet"
            elif p["utr"] and line.utr and str(p["utr"]).upper() != line.utr.upper():
                why = "UTR differs from the one recorded"
            else:
                line_id = _keep(db, key, line, "waiting", user_id, payment=p["no"])
                try:
                    done = settlement.settle_by_line(db, p["no"], line_id, user_id, tenant=tenant, how="line")
                except InvoiceError as exc:
                    why = str(exc)
                else:
                    out.settled.append({**shown, "payment": p["no"], "run": p["run_no"], "utr": line.utr or None})
                    if done:
                        out.runs_paid.append(str(p["run_no"]))
                    continue
        if why:
            out.for_a_person.append({**shown, "why": why})
            _keep(db, key, line, "open", user_id, why=why)
    out.runs_paid = sorted(set(out.runs_paid))
    raw = source if isinstance(source, bytes) else source.encode()
    open_items = len(out.for_a_person)
    if open_items and tenant:
        out.task_id = tasks.create_task(
            db,
            tenant,
            kind="bank_statement_lines",
            title=f"Bank statement: {count(open_items, 'line')} {'needs' if open_items == 1 else 'need'} a person",
            assignee=users.first_with_role(db, "Finance", "AP"),
            sla_hours=24,
            payload={"for_a_person": out.for_a_person[:50], "returns": out.returns[:50]},
            actor=user(user_id),
        )
    audit.record(
        db, user(user_id), "payment_run.statement", "payment_run", hashlib.sha256(raw).hexdigest()[:12],
        after={"lines": len(lines), "account": account, "skipped": len(skipped_rows), "settled": len(out.settled), "runs_paid": out.runs_paid,
               "already_paid": len(out.already_paid), "for_a_person": len(out.for_a_person),
               "returns": len(out.returns)},
    )  # fmt: skip
    db.commit()
    return {
        "lines": len(lines),
        "skipped": out.skipped,
        "skipped_rows": skipped_rows[:50],
        "account": account,
        "settled": out.settled,
        "matched": out.settled,  # kept for callers written before block 12
        "runs_paid": out.runs_paid,
        "already_paid": out.already_paid,
        "for_a_person": out.for_a_person,
        "returns": out.returns,
        "waiting": [],
        "task_id": out.task_id,
    }


# ---- lines no payment fitted: a person matches them --------------------------------------------


def _unsettled(db: Session) -> list[rules.Candidate]:
    """Payments the bank may have paid that no bank line stands for yet."""
    return [
        rules.Candidate(r[0], r[1], D(r[2]), r[3])
        for r in db.execute(
            text(
                "select p.no, p.reference, p.amount, r.run_date from payment p join payment_run r on r.no = p.run_no "
                "where p.status in ('in_file', 'recorded') and p.amount > 0 "
                "and not exists (select 1 from bank_statement_line b where b.payment_no = p.no "
                "and b.direction = 'debit' and b.status in ('waiting', 'confirmed', 'matched')) order by p.no"
            )
        )
    ]


CHOICES = ("match", "bank_charge", "not_ours")


def open_lines(db: Session) -> list[dict[str, Any]]:
    """Bank lines nobody has matched yet, each with the payments it could be (same amount; named ones first) and the
    choices a person has: match it to a payment, a bank charge (withdrawals only) or not ours."""
    candidates = _unsettled(db)
    out = []
    for r in db.execute(
        text(
            "select id, row_no, value_date, utr, narration, amount, why, imported_at, direction "
            "from bank_statement_line where status = 'open' order by value_date nulls last, id"
        )
    ).mappings():
        said = f"{r['narration'] or ''} {r['utr'] or ''}"
        debit = r["direction"] == "debit"
        amount = D(r["amount"])
        out.append({
            **dict(r),
            "withdrawal": r["amount"] if debit else None,
            "deposit": None if debit else r["amount"],
            # what a person may say the line is: a payment and a bank charge are withdrawals only
            "choices": list(CHOICES if debit else ("not_ours",)),
            "suggestions": rules.suggest(amount, said, r["value_date"], candidates),
            # payments of another amount: Finance may accept the difference with a reason
            "other_amounts": [
                {"payment": c.no, "amount": c.amount, "difference": amount - c.amount}
                for c in (rules.near(amount, said, candidates) if debit else [])
            ],
        })  # fmt: skip
    return out


def matched_lines(db: Session, limit: int = 500) -> list[dict[str, Any]]:
    """Bank lines a payment stands for (matched by the import or confirmed by a person), newest first, with the
    payment and, for a confirmed line, who confirmed it."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select id, row_no, value_date, utr, narration, amount, status, payment_no, direction, why, confirmed_by, "
                "confirmed_at from bank_statement_line where status in ('matched', 'waiting', 'confirmed') "
                "order by value_date desc nulls last, id desc limit :n"
            ),
            {"n": limit},
        ).mappings()
    ]


def confirm(
    db: Session, line_id: int, payment_no: str, user_id: int, *, today: date, tenant: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A person says an open debit line is a payment. When the amounts differ, Finance accepts the difference, whatever
    its size, with a reason (owner, 16 Dec): the payment is settled in full and the difference is booked to the bank
    charges account. The person who approved the run cannot confirm it unless the company has one signer. Its run is paid
    when nothing else waits."""
    line = (
        db.execute(text("select * from bank_statement_line where id = :i for update"), {"i": line_id})
        .mappings()
        .first()
    )
    if line is None:
        raise InvoiceError(f"bank line {line_id} does not exist")
    if line["status"] != "open":
        raise InvoiceError(f"bank line {line_id} is already {line['status']}")
    if line["direction"] != "debit":
        raise InvoiceError("only a debit line is a payment; a credit may be a return")
    if line["value_date"] is None or line["value_date"] > today:
        raise InvoiceError("the line's date cannot be read or has not come yet")
    pay = db.execute(text("select amount from payment where no = :n"), {"n": payment_no}).first()
    if pay is None:
        raise InvoiceError(f"payment {payment_no} does not exist")
    if payment_no not in {c.no for c in _unsettled(db)}:
        raise InvoiceError(f"payment {payment_no} is not waiting for the bank (paid, matched already, or no bank file)")
    gap = D(line["amount"]) - D(pay[0])
    difference: settlement.Difference | None = None
    if gap:
        why = (reason or "").strip()
        if not why:
            raise InvoiceError(
                f"the amounts differ: the line is {format_inr(line['amount'])}, payment {payment_no} is "
                f"{format_inr(pay[0])}. Give a reason to accept the difference"
            )
        account = bank_charges_account(db)
        if account is None:
            raise InvoiceError("set the bank charges account first (company setting bank_charges_gl)")
        difference = settlement.Difference(why, account["code"])
    audit.record(
        db, user(user_id), "bank_statement.confirm", "bank_statement_line", str(line_id),
        before={"status": "open", "why": line["why"]},
        after={"status": "confirmed", "payment": payment_no, "amount": line["amount"]}
        | ({"payment_amount": pay[0], "difference": gap, "gl_code": difference.gl_code} if difference else {}),
        reason=difference.reason if difference else None,
    )  # fmt: skip
    settlement.settle_by_line(
        db, payment_no, line_id, user_id, tenant=tenant, how="confirmed line", difference=difference
    )
    done = db.execute(
        text("select r.status from payment p join payment_run r on r.no = p.run_no where p.no = :n"),
        {"n": payment_no},
    ).scalar()
    return {"line": line_id, "payment": payment_no, "run_paid": done == "paid"}


def _open_line(db: Session, line_id: int) -> dict[str, Any]:
    """The bank line, locked, refused unless nobody has decided on it yet."""
    line = (
        db.execute(text("select * from bank_statement_line where id = :i for update"), {"i": line_id})
        .mappings()
        .first()
    )
    if line is None:
        raise InvoiceError(f"bank line {line_id} does not exist")
    if line["status"] != "open":
        raise InvoiceError(f"bank line {line_id} is already {line['status']}")
    return dict(line)


def _settle_outside(
    db: Session, line_id: int, user_id: int, status: str, why: str, *, gl_code: str | None = None
) -> dict[str, Any]:
    """Record an open line as no payment of ours (not ours, or a bank charge to `gl_code`); its task completes when no
    line is left open."""
    db.execute(
        text(
            "update bank_statement_line set status = :s, why = :w, gl_code = :g, confirmed_by = :u, "
            "confirmed_at = now() where id = :i"
        ),
        {"s": status, "w": why, "g": gl_code, "u": str(user_id), "i": line_id},
    )
    after: dict[str, Any] = {"status": status, "reason": why}
    if gl_code:
        after["gl_code"] = gl_code
    audit.record(
        db, user(user_id), f"bank_statement.{status}", "bank_statement_line", str(line_id),
        before={"status": "open"}, after=after,
    )  # fmt: skip
    db.commit()
    left = int(db.execute(text("select count(*) from bank_statement_line where status = 'open'")).scalar_one())
    if left == 0:
        for (task_id,) in db.execute(
            text("select id from task where kind = 'bank_statement_lines' and status in ('open', 'overdue')")
        ).all():
            tasks.complete_task(db, int(task_id), user_id)
    return {"line": line_id, "status": status, "open_left": left, **({"gl_code": gl_code} if gl_code else {})}


def not_ours(
    db: Session, line_id: int, reason: str | None, user_id: int, *, tenant: str | None = None
) -> dict[str, Any]:
    """A person says an open bank line is no payment of ours, with a reason."""
    why = (reason or "").strip()
    if not why:
        raise InvoiceError("a reason is needed to mark a bank line as not ours")
    _open_line(db, line_id)
    return _settle_outside(db, line_id, user_id, "not_ours", why)


def bank_charges_account(db: Session) -> dict[str, str] | None:
    """The GL account bank charges are booked to (the setting `bank_charges_gl`), when it names an account."""
    code = settings.value(db, "bank_charges_gl", "").strip()
    if not code:
        return None
    name = db.execute(text("select name from gl_account where code = :c"), {"c": code}).scalar()
    return {"code": code, "name": str(name)} if name is not None else None


def bank_charge(
    db: Session, line_id: int, reason: str | None, user_id: int, *, tenant: str | None = None
) -> dict[str, Any]:
    """A person says an open withdrawal is a bank charge: it is booked to the bank charges account, which the line
    keeps (the accounting export reads it from the line, so a later change of the setting rewrites nothing)."""
    line = _open_line(db, line_id)
    if line["direction"] != "debit":
        raise InvoiceError("only a withdrawal can be a bank charge; a deposit may be a return")
    account = bank_charges_account(db)
    if account is None:
        raise InvoiceError("set the bank charges account first (company setting bank_charges_gl)")
    why = (reason or "").strip() or "Bank charge"
    return _settle_outside(db, line_id, user_id, "bank_charge", why, gl_code=account["code"])
