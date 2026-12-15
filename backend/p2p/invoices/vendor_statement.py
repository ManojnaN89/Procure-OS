"""A supplier's statement of account, imported and matched against our books for that supplier.

The file is CSV or Excel in our template (`TEMPLATE`): date, type (invoice, credit note, debit note or payment), the
document number (their invoice or note number; for a payment our payment number or the bank reference), the amount and a
reference. Each line is matched against our invoices, credit and debit notes (by type and number) and our payments (by
reference, else by amount near the date) in the statement's period: matched, the amount differs, only on their side, or
only on ours, each with its reason (formulas/reconciliation.py). The import and its result are kept; the same file for
the same supplier is imported once (a second import shows the first result).
"""

import hashlib
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import reconciliation as rules
from p2p.formulas.matching import normalize_invoice_no
from p2p.formulas.money import format_inr
from p2p.invoices import statement_columns
from p2p.invoices.bank_statement import read_amount, read_date, signed_amount
from p2p.invoices.service import InvoiceError
from p2p.invoices.statement_columns import OPTION_PREFIX, VendorLayout
from p2p.platform import audit
from p2p.platform.sod import user

D = Decimal
TEMPLATE = "date,type,document_no,amount,reference\n"
MAX_LINES = 5000
COLUMNS = {
    "date": ("date", "doc date", "document date", "invoice_date", "invoice date", "txn date"),
    "type": ("type", "document type", "doc type"),
    "document_no": ("document_no", "document no", "doc no", "number", "supplier_invoice_no", "invoice no", "bill no"),
    "amount": ("amount", "value", "debit/credit"),
    "reference": ("reference", "narration", "remarks", "utr"),
}
TYPES = {
    "invoice": "invoice", "bill": "invoice", "tax invoice": "invoice", "sales": "invoice", "sale": "invoice",
    "sales invoice": "invoice", "sales return": "credit_note", "credit memo": "credit_note",
    "bank receipt": "payment", "cash receipt": "payment",
    "credit note": "credit_note", "credit_note": "credit_note", "credit": "credit_note", "cn": "credit_note",
    "debit note": "debit_note", "debit_note": "debit_note", "dn": "debit_note",
    "payment": "payment", "receipt": "payment", "payment received": "payment",
    "opening": "opening", "opening balance": "opening", "closing": "closing", "closing balance": "closing",
}  # fmt: skip
OUTCOMES = ("matched", "amount_differs", "only_theirs", "only_ours")
WINDOW_DAYS = 3  # a payment without a reference is matched on its amount within this many days of ours


_BALANCE_ROW = re.compile(r"\b(opening|closing)\s+balance\b", re.I)
_CREDIT_NOTE_WORDS = re.compile(r"\b(?:credit note|cn|return|rejection|debit note adjust)\b", re.I)
_SUMMARY = re.compile(r"\b(?:total|grand total|summary|carried forward|brought forward|end of|page \d+)\b", re.I)


def _kind_without_type(side: str | None, words: str, debit_is: str) -> str | None:
    """With no type column the side decides: in the supplier's own books a debit is their invoice and a credit is our
    payment (or a credit note when the words say so); a person can turn that round when confirming the columns."""
    if side is None:
        return None
    bill_side = "debit" if debit_is == "invoice" else "credit"
    if side == bill_side:
        return "invoice"
    return "credit_note" if _CREDIT_NOTE_WORDS.search(words) else "payment"


def parse_with_skipped(
    data: bytes, filename: str, db: Session | None = None, supplier: str | None = None
) -> tuple[list[rules.Theirs], list[dict[str, Any]], list[dict[str, Any]]]:
    """Their lines, the rows that could not be read (row and why), and the rows left out with the reason (the heading
    lines, totals, empty rows). Our template is read as it is; any other layout needs the supplier's columns confirmed."""
    rows = statement_columns.read_rows(data, filename)
    header, cols, mapping = VendorLayout.resolve(db, rows, supplier or "")
    return read_theirs(rows, header, cols, mapping)


def read_theirs(
    rows: list[list[str]], header: int, cols: dict[str, int], mapping: dict[str, str]
) -> tuple[list[rules.Theirs], list[dict[str, Any]], list[dict[str, Any]]]:
    """The lines of rows whose heading row and columns are known (see `parse_with_skipped`)."""
    if len(rows) - header - 1 > MAX_LINES:
        raise InvoiceError(f"a statement can have at most {MAX_LINES} lines")
    debit_is = mapping.get(f"{OPTION_PREFIX}debit_is", "invoice")
    split = "debit" in cols or "credit" in cols
    lines: list[rules.Theirs] = []
    bad: list[dict[str, Any]] = []
    skipped = [{"row": n, "why": "account information above the column headings"} for n in range(1, header + 1)]
    for i in range(header + 1, len(rows)):
        r, n = rows[i], i + 1

        def cell(k: str, r: list[str] = r) -> str:
            return r[cols[k]].strip() if k in cols and cols[k] < len(r) else ""

        side: str | None = None
        if split:
            d, c = read_amount(cell("debit")), read_amount(cell("credit"))
            amount, side = (d, "debit") if d else (c, "credit") if c else (None, None)
        else:
            amount, side = signed_amount(cell("amount"))
        on, number = read_date(cell("date")), cell("doc_no")
        words = f"{cell('description')} {cell('doc_type')} {number}"
        balance = _BALANCE_ROW.search(words)
        if on is None and not cell("date") and (not amount or balance or _SUMMARY.search(" ".join(r))):
            skipped.append({"row": n, "why": "a total, summary or balance line without a date"})
            continue
        type_text = cell("doc_type").lower().replace("-", " ")
        if balance and not type_text:
            kind: str | None = balance.group(1).lower()
        elif type_text:
            kind = TYPES.get(type_text)
        elif split:
            kind = _kind_without_type(side, words, debit_is)
        else:
            kind = "invoice"  # a blank type in our template is an invoice
        if balance and not number:
            number = balance.group(1).upper()
        why = (
            "the date cannot be read" if on is None
            else "the amount cannot be read" if amount is None or amount == 0
            else f"the type '{cell('doc_type')}' is not invoice, credit note, debit note, payment, opening or closing"
            if kind is None
            else "the document number is missing" if not number
            else None
        )  # fmt: skip
        if why or on is None or amount is None or kind is None:
            bad.append({"row": n, "why": why})
            continue
        lines.append(rules.Theirs(n, on, kind, number, abs(amount), cell("description")))
    return lines, bad, skipped


def parse(data: bytes, filename: str) -> tuple[list[rules.Theirs], list[dict[str, Any]]]:
    """Their lines in our template's columns, and the rows that could not be read (with the row and why)."""
    lines, bad, _ = parse_with_skipped(data, filename)
    return lines, bad


def _ours(db: Session, supplier: str, start: date, end: date, theirs: list[rules.Theirs]) -> list[rules.Ours]:
    """Our books for the supplier as they stood at the end of the period: documents dated in it and received by then,
    payments made in it, and any document of ours their lines name (one cancelled, or received later, is not on them).

    A document their lines name is ours however late it reached our books: the line is matched and flagged when its date
    falls outside the statement's period (R3.1, OP-24)."""
    keys = [normalize_invoice_no(t.doc_no) for t in theirs if t.doc_type != "payment"]

    def absent(status: str, received_on: date, named: bool) -> str | None:
        if status == "cancelled":
            return "was cancelled"
        if not named and received_on > end:
            return f"came on {received_on:%d %b %Y}, after the statement"
        return None

    out = [
        rules.Ours(r[0], r[1], r[2], r[3], D(r[4]), None, absent(r[5], r[6], bool(r[7])))
        for r in db.execute(
            text(
                "select no, type, supplier_invoice_no, invoice_date, total, status, received_on, dedupe_key = any(:k) "
                "as named from invoice where supplier_code = :s and ((invoice_date between :a and :b "
                "and status <> 'cancelled' and received_on <= :b) or dedupe_key = any(:k)) order by no"
            ),
            {"s": supplier, "a": start, "b": end, "k": keys},
        )
    ]
    paid_lines = [t for t in theirs if t.doc_type == "payment"]
    said = " ".join(f"{t.doc_no} {t.reference}" for t in paid_lines).upper()
    near = timedelta(days=WINDOW_DAYS)  # a payment of the same amount just outside the period can still be their line
    amounts = {t.amount for t in paid_lines}
    out += [
        rules.Ours(r[0], "payment", r[0], r[1], D(r[2]), r[3])
        for r in db.execute(
            text(
                "select no, paid_on, amount, utr from payment where supplier_code = :s and paid_on is not null "
                "and amount > 0 order by no"
            ),
            {"s": supplier},
        )
        # a payment is on the statement when it is dated in the period or their lines name it (however late we paid)
        if start <= r[1] <= end
        or r[0].upper() in said
        or (r[3] and str(r[3]).upper() in said)
        or (start - near <= r[1] <= end + near and D(r[2]) in amounts)
    ]
    return out


def _live_on(db: Session) -> date | None:
    """The day the company went live; nothing before it is on our books (R3.1)."""
    try:
        from p2p.platform import tenants  # noqa: PLC0415 - the control database holds the state changes

        slug = db.info.get("slug") or tenants.slug_of(str(db.get_bind().engine.url.database or ""))
        with tenants.control_engine().connect() as c:
            return c.execute(
                text(
                    "select at::date from tenant_state_change s join tenant t on t.id = s.tenant_id "
                    "where t.slug = :s and s.to_state = 'live' order by s.at limit 1"
                ),
                {"s": slug},
            ).scalar()
    except Exception:  # noqa: BLE001 - the statement still imports without the go-live date
        return None


def _summary(db: Session, statement_id: int) -> dict[str, Any]:
    head = dict(db.execute(text("select * from vendor_statement where id = :i"), {"i": statement_id}).mappings().one())
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select id, row_no, doc_date, doc_type, doc_no, their_amount, our_ref, our_amount, difference, outcome, "
                "reason, flag, note, resolved_by, resolved_at from vendor_statement_line where statement_id = :i "
                "order by row_no nulls last, id"
            ),
            {"i": statement_id},
        ).mappings()
    ]
    differences = [ln for ln in lines if ln["outcome"] not in ("matched", "balance") and ln["row_no"] is not None]
    explained = [ln for ln in differences if ln["resolved_by"] is not None]
    return {
        **head,
        "results": lines,
        "differences": len(differences),
        "explained": len(explained),
        "explained_words": f"{len(explained)} of {len(differences)} differences explained",
    }


def import_statement(
    db: Session,
    supplier: str,
    data: bytes,
    filename: str,
    user_id: int,
    *,
    period_from: date | None = None,
    period_to: date | None = None,
) -> dict[str, Any]:
    """Read, match, keep and audit a supplier's statement; the period defaults to the dates on it."""
    if db.execute(text("select 1 from supplier where code = :s"), {"s": supplier}).first() is None:
        raise InvoiceError(f"supplier {supplier} does not exist")
    digest = hashlib.sha256(data).hexdigest()
    earlier = db.execute(
        text("select id from vendor_statement where supplier_code = :s and file_hash = :h"),
        {"s": supplier, "h": digest},
    ).scalar()
    if earlier:
        return {**_summary(db, int(earlier)), "already_imported": True, "unreadable": [], "skipped": []}
    theirs, bad, skipped = parse_with_skipped(data, filename, db, supplier)
    if not theirs:
        if bad:
            first = bad[0]
            raise InvoiceError(f"{filename}, line {first['row']}: {first['why']}.")
        raise InvoiceError("no line of the statement could be read")
    start = period_from or min(t.on for t in theirs if t.on)
    end = period_to or max(t.on for t in theirs if t.on)
    if end < start:
        raise InvoiceError("the period ends before it starts")
    balances = [
        rules.Result(
            t.row,
            t.on,
            t.doc_type,
            t.doc_no,
            t.amount,
            None,
            None,
            "balance",
            f"{t.doc_type} balance of {format_inr(t.amount)}, shown not compared",
        )
        for t in theirs
        if t.doc_type in ("opening", "closing")
    ]
    results = rules.match_statement([t for t in theirs if t.doc_type not in ("opening", "closing")],
                                    _ours(db, supplier, start, end, theirs), window_days=WINDOW_DAYS) + balances  # fmt: skip
    live = _live_on(db)
    flagged: list[tuple[rules.Result, str | None]] = []
    for r in results:
        found = r
        # only a line with nothing on our side is explained by the go-live date; a line we hold stays as matched
        if live is not None and r.on is not None and r.on < live and r.outcome == "only_theirs":
            found = rules.Result(
                r.row, r.on, r.doc_type, r.doc_no, r.their_amount, None, None, "only_theirs",
                f"before our records start ({live:%d %b %Y})",
            )  # fmt: skip
        flag = None
        if found.on is not None and not (start <= found.on <= end):
            flag = f"dated outside the statement's period ({start:%d %b %Y} to {end:%d %b %Y})"
        flagged.append((found, flag))
    counts = {o: sum(r.outcome == o for r, _ in flagged) for o in OUTCOMES}
    statement_id = db.execute(
        text(
            "insert into vendor_statement (supplier_code, period_from, period_to, file_name, file_hash, lines, matched, "
            "amount_differs, only_theirs, only_ours, imported_by) values (:s, :a, :b, :f, :h, :n, :m, :d, :t, :o, :u) "
            "returning id"
        ),
        {
            "s": supplier, "a": start, "b": end, "f": filename[:200], "h": digest, "n": len(theirs),
            "m": counts["matched"], "d": counts["amount_differs"], "t": counts["only_theirs"], "o": counts["only_ours"],
            "u": str(user_id),
        },
    ).scalar_one()  # fmt: skip
    for r, flag in flagged:
        db.execute(
            text(
                "insert into vendor_statement_line (statement_id, row_no, doc_date, doc_type, doc_no, their_amount, our_ref, "
                "our_amount, difference, outcome, reason, flag) values (:i, :r, :d, :t, :n, :ta, :o, :oa, :x, :c, :w, :f)"
            ),
            {
                "i": statement_id, "r": r.row, "d": r.on, "t": r.doc_type, "n": r.doc_no, "ta": r.their_amount,
                "o": r.our_ref, "oa": r.our_amount, "x": r.difference, "c": r.outcome, "w": r.reason, "f": flag,
            },
        )  # fmt: skip
    audit.record(
        db, user(user_id), "vendor_statement.import", "vendor_statement", str(statement_id),
        after={"supplier": supplier, "period": f"{start}..{end}", "lines": len(theirs), "unreadable": len(bad),
               "skipped": len(skipped), **counts},
    )  # fmt: skip
    db.commit()
    return {**_summary(db, int(statement_id)), "already_imported": False, "unreadable": bad, "skipped": skipped[:50]}


def statements(db: Session, supplier: str | None = None) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select v.*, coalesce(s.trade_name, s.legal_name) as supplier from vendor_statement v "
                "join supplier s on s.code = v.supplier_code where cast(:s as text) is null or v.supplier_code = :s "
                "order by v.imported_at desc, v.id desc limit 100"
            ),
            {"s": supplier},
        ).mappings()
    ]


def statement(db: Session, statement_id: int) -> dict[str, Any] | None:
    found = db.execute(text("select 1 from vendor_statement where id = :i"), {"i": statement_id}).first()
    return _summary(db, statement_id) if found else None


def resolve(db: Session, statement_id: int, line_id: int, note: str | None, user_id: int) -> dict[str, Any]:
    """AP marks a difference explained with a note; a matched line or one already explained is refused (R3.2)."""
    why = (note or "").strip()
    if not why:
        raise InvoiceError("a note is needed to explain a difference")
    line = (
        db.execute(
            text(
                "select id, outcome, resolved_by from vendor_statement_line where id = :i and statement_id = :s for update"
            ),
            {"i": line_id, "s": statement_id},
        )
        .mappings()
        .first()
    )
    if line is None:
        raise InvoiceError(f"line {line_id} is not on statement {statement_id}")
    if line["outcome"] == "matched":
        raise InvoiceError("a matched line needs no explanation")
    if line["resolved_by"] is not None:
        raise InvoiceError("this line is already explained")
    db.execute(
        text("update vendor_statement_line set note = :n, resolved_by = :u, resolved_at = now() where id = :i"),
        {"n": why, "u": str(user_id), "i": line_id},
    )
    audit.record(
        db, user(user_id), "vendor_statement.resolve", "vendor_statement_line", str(line_id),
        before={"outcome": line["outcome"]}, after={"note": why}, reason=why,
    )  # fmt: skip
    db.commit()
    row = dict(
        db.execute(
            text("select id, outcome, note, resolved_by, resolved_at from vendor_statement_line where id = :i"),
            {"i": line_id},
        )
        .mappings()
        .one()
    )
    return {"line": row["id"], "outcome": row["outcome"], "note": row["note"],
            "resolved_by": row["resolved_by"], "resolved_at": row["resolved_at"]}  # fmt: skip
